using System.Collections.Concurrent;
using System.Collections.Immutable;
using System.Reflection;
using System.Runtime.CompilerServices;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Map;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Events;
using MegaCrit.Sts2.Core.Nodes.Screens.Map;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.Timeline.Epochs;
using Sts2Mod.Core.Observation;
using Sts2Mod.Execution;

namespace Sts2Mod.Observation;

/// <summary>
/// Builds deterministic <see cref="PublicMap"/> views directly from native <see cref="RunState"/> and <see cref="ActMap"/>.
/// </summary>
internal static class MapObserver
{
    private const BindingFlags PrivateInstance = BindingFlags.Instance | BindingFlags.NonPublic;

    private static readonly PropertyInfo? ActWeakEncountersProperty =
        typeof(ActModel).GetProperty("NumberOfWeakEncounters", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);

    private static readonly FieldInfo? RelicGrabBagDequesField =
        typeof(RelicGrabBag).GetField("_deques", PrivateInstance);

    private static readonly FieldInfo? RelicGrabBagFallbackField =
        typeof(RelicGrabBag).GetField("_mpFallbackDequeue", PrivateInstance);

    private static readonly FieldInfo? RelicGrabBagRefreshAllowedField =
        typeof(RelicGrabBag).GetField("_refreshAllowed", PrivateInstance);

    private static readonly FieldInfo? RelicGrabBagOriginalRelicsField =
        typeof(RelicGrabBag).GetField("_originalRelics", PrivateInstance);

    private static readonly MethodInfo? BaseModifyNextEventMethod =
        typeof(AbstractModel).GetMethod(nameof(AbstractModel.ModifyNextEvent), BindingFlags.Instance | BindingFlags.Public);

    private static readonly MethodInfo? HookModifyNextEventMethod =
        typeof(Hook).GetMethod(nameof(Hook.ModifyNextEvent), BindingFlags.Static | BindingFlags.Public);

    private static readonly ConcurrentDictionary<Type, bool> OverridesModifyNextEventCache = new();

    private static readonly ConditionalWeakTable<RunState, CachedUnknownEventPool> UnknownEventPoolCache = new();

    private sealed record CachedUnknownEventPool(
        UnknownEventPoolKey Key,
        UnknownEventPool? Pool,
        ImmutableArray<EventModel> EligibleModels,
        ImmutableArray<EventModel> UnvisitedModels,
        ImmutableArray<EventModel> AllCandidateModels,
        ImmutableArray<NamedDefinition> SortedEligible);

    private readonly record struct UnknownEventPoolKey(
        int ActIndex,
        ModelId? ActId,
        int ActFloor,
        int TotalFloor,
        int VisitedMapCoordsCount,
        int VisitedEventsCount,
        int EpochMask,
        string Language,
        string ActTitle,
        int PlayerStateHash,
        ulong PlayerStateHashAlt);

    public static string NodePosition(MapCoord coord) => $"map:{coord.row}:{coord.col}";

    public static string? CurrentNodePosition(RunState run) =>
        run.CurrentMapCoord is { } coord ? NodePosition(coord) : null;

    public static PublicMap? Observe(RunState run, bool includeUnknownEventPool = true)
    {
        var map = run.Map;
        if (map is null or NullActMap)
            return null;

        var bosses = ImmutableArray.CreateBuilder<NamedDefinition>();
        bosses.Add(new NamedDefinition(
            run.Act.BossEncounter.Title.GetFormattedText(),
            run.Act.BossEncounter.Id.ToString()));
        if (map.SecondBossMapPoint is not null && run.Act.SecondBossEncounter is { } secondBoss)
        {
            bosses.Add(new NamedDefinition(
                secondBoss.Title.GetFormattedText(),
                secondBoss.Id.ToString()));
        }

        var allPoints = CollectAllPoints(map);
        var immediateNextPoints = ResolveImmediateNextPoints(run, map, allPoints);
        var immediateCoords = immediateNextPoints
            .Select(point => point.coord)
            .ToHashSet();

        var nodes = allPoints
            .OrderBy(point => point.coord.row)
            .ThenBy(point => point.coord.col)
            .Select(point =>
            {
                var children = point.Children
                    .OrderBy(child => child.coord.row)
                    .ThenBy(child => child.coord.col)
                    .Select(child => NodePosition(child.coord))
                    .Distinct(StringComparer.Ordinal)
                    .ToImmutableArray();

                return new PublicMapNode(
                    NodePosition(point.coord),
                    point.PointType.ToString().ToLowerInvariant(),
                    children)
                {
                    Odds = point.PointType == MapPointType.Unknown
                        ? CaptureUnknownRoomOdds(run, point, immediateCoords.Contains(point.coord))
                        : null,
                };
            })
            .ToImmutableArray();

        var elitePool = run.Act.AllEliteEncounters
            .Select(elite => new NamedDefinition(
                elite.Title.GetFormattedText(),
                elite.Id.ToString()))
            .ToImmutableArray();

        var (elitesFoughtThisAct, normalCombatsThisAct, weakEncountersInAct) = ReadActEncounterProgress(run);
        var legalDestinations = ObserveLegalDestinations(run, immediateNextPoints);
        var legalPointSet = legalDestinations is { IsEmpty: false }
            ? legalDestinations.Value.ToHashSet(StringComparer.Ordinal)
            : null;
        var legalPoints = legalPointSet is not null
            ? immediateNextPoints.Where(point => legalPointSet.Contains(NodePosition(point.coord))).ToList()
            : [];
        var unknownEventPool = includeUnknownEventPool && legalPoints.Count > 0 && HasReachableUnknownPoint(legalPoints)
            ? ObserveUnknownEventPoolCached(run)
            : null;

        return new PublicMap(bosses.ToImmutable(), nodes)
        {
            LegalDestinations = legalDestinations,
            ElitePool = elitePool.IsEmpty ? null : elitePool,
            UnknownEventPool = unknownEventPool,
            ElitesFoughtThisAct = elitesFoughtThisAct,
            NormalCombatsThisAct = normalCombatsThisAct,
            WeakEncountersInAct = weakEncountersInAct,
        };
    }

    public static IReadOnlyList<MapPoint> GetTravelablePointsFrom(IRunState run, MapPoint currentPoint)
    {
        var points = MapTravel.GetTravelablePointsFrom(run, currentPoint).ToList();
        if (Hook.ShouldAllowFreeTravel(run)
            && currentPoint.coord.row == run.Map.GetRowCount() - 1
            && !points.Contains(run.Map.BossMapPoint))
        {
            points.Add(run.Map.BossMapPoint);
        }
        return points;
    }

    private static List<MapPoint> CollectAllPoints(ActMap map)
    {
        var seen = new HashSet<MapCoord>();
        var points = new List<MapPoint>();

        void Add(MapPoint? point)
        {
            if (point is not null && seen.Add(point.coord))
                points.Add(point);
        }

        Add(map.StartingMapPoint);
        foreach (var point in map.GetAllMapPoints())
            Add(point);
        Add(map.BossMapPoint);
        Add(map.SecondBossMapPoint);
        return points;
    }

    private static IReadOnlyList<MapPoint> ResolveImmediateNextPoints(RunState run, ActMap map, IReadOnlyList<MapPoint> allPoints)
    {
        if (run.VisitedMapCoords.Count == 0)
            return map.StartingMapPoint is { } start ? [start] : [];

        var last = run.VisitedMapCoords[^1];
        if (map.SecondBossMapPoint is { } secondBoss && map.BossMapPoint is { } boss && last == boss.coord)
            return [secondBoss];
        if (last.row == map.GetRowCount() - 1 && map.BossMapPoint is { } bossPoint)
            return [bossPoint];
        if (run.CurrentMapPoint is { } current && current.coord == last)
            return GetTravelablePointsFrom(run, current);

        var match = allPoints.FirstOrDefault(point => point.coord == last);
        return match is not null ? GetTravelablePointsFrom(run, match) : [];
    }

    private static ImmutableArray<string>? ObserveLegalDestinations(RunState run, IReadOnlyList<MapPoint> reachable)
    {
        if (NMapScreen.Instance is not { IsOpen: true, IsTravelEnabled: true }
            || RestSiteInputProbe.IsMapTravelBlocked(run))
            return null;

        return reachable
            .OrderBy(point => point.coord.row)
            .ThenBy(point => point.coord.col)
            .Select(point => NodePosition(point.coord))
            .Distinct(StringComparer.Ordinal)
            .ToImmutableArray();
    }

    internal static (ImmutableArray<string> ElitesFoughtThisAct, int NormalCombatsThisAct, int? WeakEncountersInAct) ReadActEncounterProgress(RunState run)
    {
        var elitesFought = ImmutableArray.CreateBuilder<string>();
        var normalCombats = 0;
        if (run.CurrentActIndex >= 0 && run.CurrentActIndex < run.MapPointHistory.Count)
        {
            foreach (var entry in run.MapPointHistory[run.CurrentActIndex])
            {
                var baseRoom = entry.Rooms.FirstOrDefault();
                if (baseRoom is null)
                    continue;
                if (baseRoom.RoomType == RoomType.Elite && baseRoom.ModelId is { } eliteId)
                    elitesFought.Add(eliteId.ToString());
                else if (baseRoom.RoomType == RoomType.Monster)
                    normalCombats++;
            }
        }

        int? weakEncountersInAct = null;
        if (run.GameMode == GameMode.Blitz)
        {
            weakEncountersInAct = 1;
        }
        else if (ActWeakEncountersProperty?.GetValue(run.Act) is int weakCount && weakCount >= 0)
        {
            weakEncountersInAct = weakCount;
        }

        return (elitesFought.ToImmutable(), normalCombats, weakEncountersInAct);
    }

    internal static MapOdds CaptureUnknownRoomOdds(RunState run, MapPoint point, bool isImmediateDestination)
    {
        // Mirror UnknownMapPointOdds.Roll first-run tutorial overrides (first 2 '?' force Event, 3rd forces Monster) without touching RNG.
        if (isImmediateDestination && run.UnlockState is { NumberOfRuns: 0 })
        {
            var visitedUnknown = run.MapPointHistory
                .SelectMany(act => act)
                .Count(entry => entry.MapPointType == MapPointType.Unknown);
            if (visitedUnknown < 2)
                return new MapOdds(0m, 0m, 1m, 0m, 0m);
            if (visitedUnknown == 2)
                return new MapOdds(1m, 0m, 0m, 0m, 0m);
        }

        var previousEntry = isImmediateDestination ? run.CurrentMapPointHistoryEntry : null;
        var nextPoints = point.Children;
        var blacklist = RunManager.BuildRoomTypeBlacklist(previousEntry, nextPoints);
        var baseTypes = new HashSet<RoomType>
        {
            RoomType.Monster,
            RoomType.Elite,
            RoomType.Treasure,
            RoomType.Shop,
            RoomType.Event,
        };
        baseTypes.ExceptWith(blacklist);
        var modified = Hook.ModifyUnknownMapPointRoomTypes(run, baseTypes);
        var allowed = modified
            .Select(type => type.ToString().ToLowerInvariant())
            .ToImmutableArray();

        var odds = run.Odds.UnknownMapPoint;
        return UnknownRoomOddsMath.Compute(
            (decimal)odds.MonsterOdds,
            (decimal)odds.EliteOdds,
            (decimal)odds.TreasureOdds,
            (decimal)odds.ShopOdds,
            allowed).ToMapOdds();
    }

    /// <summary>
    /// Computes the eligible unvisited unknown-room event pool using public act/shared pools while
    /// preserving native gameplay state and RNG (never inspecting hidden shuffle queues or calling
    /// mutating native availability checks such as <see cref="LuminousChoir.IsAllowed"/>).
    /// </summary>
    internal static UnknownEventPool? ObserveUnknownEventPoolCached(RunState run)
    {
        if (run.Act is null)
            return null;

        // If private RelicGrabBag._deques reflection is unavailable, or if any act/event in the pool
        // is third-party or Harmony-patched on IsAllowed (so its eligibility may depend on external state),
        // bypass caching and compute the live event pool directly.
        if ((RelicGrabBagDequesField is null
                && run.Players is { } players
                && players.Any(p => p?.RelicGrabBag is not null))
            || HasDynamicOrExternalEventAllowance(run))
        {
            return CaptureUnknownEventPool(run);
        }

        var key = ComputeUnknownEventPoolKey(run);
        var hasDynamicOverrideListener = HasModifyNextEventListener(run);
        if (UnknownEventPoolCache.TryGetValue(run, out var cached) && cached.Key == key)
        {
            // Fast path: when no listener overrides ModifyNextEvent (99%+ of runs), return the exact cached pool.
            if (!hasDynamicOverrideListener && cached.Pool?.ForcedOverride is null)
                return cached.Pool;

            // Dynamic listener present: reuse cached eligibility lists, but always recompute ForcedOverride
            // freshly so internal listener state toggles never go stale in cache.
            var freshOverride = hasDynamicOverrideListener
                ? DetectForcedNextEvent(run, cached.EligibleModels, cached.UnvisitedModels, cached.AllCandidateModels)
                : null;
            if (cached.SortedEligible.IsEmpty && freshOverride is null)
            {
                if (cached.Pool is not null)
                    UnknownEventPoolCache.AddOrUpdate(run, cached with { Pool = null });
                return null;
            }
            if (cached.Pool is not null && Equals(cached.Pool.ForcedOverride, freshOverride))
                return cached.Pool;
            var updated = new UnknownEventPool(cached.SortedEligible)
            {
                ForcedOverride = freshOverride,
            };
            UnknownEventPoolCache.AddOrUpdate(run, cached with { Pool = updated });
            return updated;
        }

        var (pool, eligibleModels, unvisitedModels, allCandidateModels, sortedEligible) = CaptureUnknownEventPoolDetailed(run);
        UnknownEventPoolCache.AddOrUpdate(run, new CachedUnknownEventPool(
            key,
            pool,
            eligibleModels,
            unvisitedModels,
            allCandidateModels,
            sortedEligible));
        return pool;
    }

    private static readonly ConcurrentDictionary<Type, MethodBase[]> ModelAllowanceMethodsCache = new();

    private static bool HasDynamicOrExternalEventAllowance(RunState run)
    {
        if (run.Act is not { } act)
            return false;
        var coreAssembly = typeof(RunState).Assembly;
        if (act.GetType().Assembly != coreAssembly)
            return true;

        var allowanceMethods = new HashSet<MethodBase>();
        foreach (var candidate in act.AllEvents.Concat(ModelDb.AllSharedEvents))
        {
            if (candidate is null)
                continue;
            var eventType = candidate.GetType();
            if (eventType.Assembly != coreAssembly)
                return true;
            foreach (var m in GetModelAllowanceMethods(eventType))
                allowanceMethods.Add(m);
        }

        // LuminousChoir.IsAllowed depends on relic eligibility inside each player's RelicGrabBag
        // (_deques, _mpFallbackDequeue, _originalRelics); bypass cache if any relic is third-party
        // or Harmony-patched on IsAllowed/IsAllowedInternal.
        if (run.Players is { } players)
        {
            foreach (var player in players)
            {
                if (player?.RelicGrabBag is not { } grabBag)
                    continue;
                if (InspectGrabBagForDynamicRelics(grabBag, coreAssembly, allowanceMethods))
                    return true;
            }
        }

        foreach (var method in allowanceMethods)
        {
            var patchInfo = HarmonyLib.Harmony.GetPatchInfo(method);
            if (patchInfo is not null
                && (patchInfo.Prefixes.Count > 0
                    || patchInfo.Postfixes.Count > 0
                    || patchInfo.Transpilers.Count > 0
                    || patchInfo.Finalizers.Count > 0))
            {
                return true;
            }
        }

        return false;
    }

    private static MethodBase[] GetModelAllowanceMethods(Type modelType) =>
        ModelAllowanceMethodsCache.GetOrAdd(
            modelType,
            static t =>
            {
                var found = new List<MethodBase>();
                for (var cur = t; cur is not null && cur != typeof(object); cur = cur.BaseType)
                {
                    foreach (var m in cur.GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly))
                    {
                        if (m.Name is nameof(EventModel.IsAllowed) or "IsAllowedInternal")
                            found.Add(m);
                    }
                }
                return [.. found];
            });

    private static bool InspectGrabBagForDynamicRelics(
        RelicGrabBag grabBag,
        Assembly coreAssembly,
        HashSet<MethodBase> allowanceMethods)
    {
        bool CheckRelic(RelicModel? relic)
        {
            if (relic is null)
                return false;
            var relicType = relic.GetType();
            if (relicType.Assembly != coreAssembly)
                return true;
            foreach (var m in GetModelAllowanceMethods(relicType))
                allowanceMethods.Add(m);
            return false;
        }

        try
        {
            if (RelicGrabBagDequesField?.GetValue(grabBag) is System.Collections.IDictionary deques)
            {
                foreach (System.Collections.DictionaryEntry entry in deques)
                {
                    if (entry.Value is IEnumerable<RelicModel> list)
                    {
                        foreach (var relic in list)
                        {
                            if (CheckRelic(relic))
                                return true;
                        }
                    }
                }
            }

            if (RelicGrabBagFallbackField?.GetValue(grabBag) is IEnumerable<RelicModel> fallback)
            {
                foreach (var relic in fallback)
                {
                    if (CheckRelic(relic))
                        return true;
                }
            }

            if (RelicGrabBagOriginalRelicsField?.GetValue(grabBag) is IEnumerable<RelicModel> originals)
            {
                foreach (var relic in originals)
                {
                    if (CheckRelic(relic))
                        return true;
                }
            }

            return false;
        }
        catch
        {
            return true;
        }
    }

    internal static UnknownEventPool? CaptureUnknownEventPool(RunState run)
        => CaptureUnknownEventPoolDetailed(run).Pool;

    private static (
        UnknownEventPool? Pool,
        ImmutableArray<EventModel> EligibleModels,
        ImmutableArray<EventModel> UnvisitedModels,
        ImmutableArray<EventModel> AllCandidateModels,
        ImmutableArray<NamedDefinition> SortedEligible) CaptureUnknownEventPoolDetailed(RunState run)
    {
        if (run.Act is null)
            return (null, [], [], [], []);

        var lockedIds = CollectLockedEpochEventIds(run);
        var visited = run.VisitedEventIds;
        var allCandidates = new List<EventModel>();
        var unvisitedCandidates = new List<EventModel>();
        var seen = new HashSet<ModelId>();

        foreach (var candidate in run.Act.AllEvents.Concat(ModelDb.AllSharedEvents))
        {
            if (candidate is null || !seen.Add(candidate.Id) || lockedIds.Contains(candidate.Id))
                continue;
            allCandidates.Add(candidate);
            if (visited is { Count: > 0 } && visited.Contains(candidate.Id))
                continue;
            unvisitedCandidates.Add(candidate);
        }

        // Only evaluate IsAllowed on unvisited candidates to avoid unnecessary live callbacks.
        var eligible = new List<EventModel>();
        foreach (var candidate in unvisitedCandidates)
        {
            if (IsEventAllowedPreservingState(candidate, run))
                eligible.Add(candidate);
        }

        // Native RoomSet.EnsureNextEventIsValid does not run a second visited-ignoring scan on exhaustion;
        // once every eligible event is visited (or none currently qualify), omit the ordinary pool
        // while retaining ForcedOverride if active.
        var sortedEligible = eligible
            .OrderBy(candidate => candidate.Id.ToString(), StringComparer.Ordinal)
            .Select(FormatEventDefinition)
            .ToImmutableArray();

        var forcedOverride = DetectForcedNextEvent(run, eligible, unvisitedCandidates, allCandidates);
        var pool = sortedEligible.IsEmpty && forcedOverride is null
            ? null
            : new UnknownEventPool(sortedEligible)
            {
                ForcedOverride = forcedOverride,
            };

        return (
            pool,
            eligible.ToImmutableArray(),
            unvisitedCandidates.ToImmutableArray(),
            allCandidates.ToImmutableArray(),
            sortedEligible);
    }

    private static UnknownEventPoolKey ComputeUnknownEventPoolKey(RunState run)
    {
        var act = run.Act;
        var actTitle = string.Empty;
        try
        {
            actTitle = act?.Title.GetFormattedText() ?? string.Empty;
        }
        catch
        {
            actTitle = act?.Id?.ToString() ?? string.Empty;
        }

        var epochMask = 0;
        if (run.UnlockState is { } unlockState)
        {
            try
            {
                if (unlockState.IsEpochRevealed<Event1Epoch>()) epochMask |= 1;
                if (unlockState.IsEpochRevealed<Event2Epoch>()) epochMask |= 2;
                if (unlockState.IsEpochRevealed<Event3Epoch>()) epochMask |= 4;
            }
            catch
            {
                epochMask = -1;
            }
        }

        var hash = new HashCode();
        ulong fnv = 14695981039346656037UL;
        void MixInt(int value)
        {
            hash.Add(value);
            fnv ^= (ulong)(uint)value;
            fnv *= 1099511628211UL;
        }
        void MixString(string? value)
        {
            var text = value ?? string.Empty;
            hash.Add(text, StringComparer.Ordinal);
            foreach (var ch in text)
            {
                fnv ^= ch;
                fnv *= 1099511628211UL;
            }
            fnv ^= 0xFFUL;
            fnv *= 1099511628211UL;
        }

        var visited = run.VisitedEventIds;
        if (visited is { Count: > 0 })
        {
            foreach (var id in visited.OrderBy(id => id.ToString(), StringComparer.Ordinal))
                MixString(id.ToString());
        }

        // LuminousChoir eligibility checks its dynamic gold threshold (DynamicVars.Gold.BaseValue);
        // include it in the key so runtime modifications to the threshold never serve stale cache entries.
        if (act is not null)
        {
            foreach (var ev in act.AllEvents.Concat(ModelDb.AllSharedEvents))
            {
                if (ev is LuminousChoir choir)
                {
                    try
                    {
                        MixString(choir.DynamicVars.Gold.BaseValue.ToString(System.Globalization.CultureInfo.InvariantCulture));
                    }
                    catch
                    {
                        MixInt(-1);
                    }
                }
            }
        }

        if (run.Players is { } players)
        {
            foreach (var player in players)
            {
                if (player is null)
                    continue;
                MixInt(player.Gold);
                MixInt(player.Creature?.CurrentHp ?? -1);
                MixInt(player.Creature?.MaxHp ?? -1);
                MixInt(player.PotionSlots?.Count ?? 0);

                var cards = player.Deck?.Cards;
                MixInt(cards?.Count ?? 0);
                if (cards is not null)
                {
                    foreach (var card in cards)
                    {
                        if (card is null)
                            continue;
                        MixString(card.Id.ToString());
                        MixInt(card.CurrentUpgradeLevel);
                        MixString(card.Enchantment?.Id.ToString());
                    }
                }

                var relics = player.Relics;
                MixInt(relics?.Count ?? 0);
                if (relics is not null)
                {
                    foreach (var relic in relics)
                    {
                        if (relic is null)
                            continue;
                        MixString(relic.Id.ToString());
                        MixInt((int)relic.Status);
                        MixInt(relic.DisplayAmount);
                    }
                }

                var potionCount = 0;
                if (player.Potions is { } potions)
                {
                    foreach (var potion in potions)
                    {
                        if (potion is null)
                            continue;
                        potionCount++;
                        MixString(potion.Id.ToString());
                    }
                }
                MixInt(potionCount);

                MixRelicGrabBag(player.RelicGrabBag, MixInt, MixString);
            }
        }

        var actFloor = 0;
        var totalFloor = 0;
        try
        {
            actFloor = run.ActFloor;
            totalFloor = run.TotalFloor;
        }
        catch
        {
            // Keep key computation resilient on partially initialized offline test RunStates.
        }

        var language = string.Empty;
        try
        {
            language = MegaCrit.Sts2.Core.Localization.LocManager.Instance?.Language ?? string.Empty;
        }
        catch
        {
            language = string.Empty;
        }

        return new UnknownEventPoolKey(
            run.CurrentActIndex,
            act?.Id,
            actFloor,
            totalFloor,
            run.VisitedMapCoords?.Count ?? 0,
            visited?.Count ?? 0,
            epochMask,
            language,
            actTitle,
            hash.ToHashCode(),
            fnv);
    }

    private static void MixRelicGrabBag(RelicGrabBag? grabBag, Action<int> mixInt, Action<string?> mixString)
    {
        if (grabBag is null)
        {
            mixInt(-1);
            return;
        }

        try
        {
            if (RelicGrabBagDequesField?.GetValue(grabBag) is System.Collections.IDictionary deques)
            {
                mixInt(deques.Count);
                var entries = new List<(int Key, IEnumerable<RelicModel> List)>();
                foreach (System.Collections.DictionaryEntry entry in deques)
                {
                    if (entry.Value is IEnumerable<RelicModel> list)
                        entries.Add((Convert.ToInt32(entry.Key), list));
                }
                entries.Sort((a, b) => a.Key.CompareTo(b.Key));
                foreach (var (rarityKey, list) in entries)
                {
                    mixInt(rarityKey);
                    var count = 0;
                    foreach (var relic in list)
                    {
                        if (relic is null)
                            continue;
                        count++;
                        mixString(relic.Id?.ToString());
                    }
                    mixInt(count);
                }
            }

            if (RelicGrabBagFallbackField?.GetValue(grabBag) is IEnumerable<RelicModel> fallback)
            {
                var count = 0;
                foreach (var relic in fallback)
                {
                    if (relic is null)
                        continue;
                    count++;
                    mixString(relic.Id?.ToString());
                }
                mixInt(count);
            }

            mixInt(RelicGrabBagRefreshAllowedField?.GetValue(grabBag) is true ? 1 : 0);

            if (RelicGrabBagOriginalRelicsField?.GetValue(grabBag) is IEnumerable<RelicModel> originals)
            {
                var count = 0;
                foreach (var relic in originals)
                {
                    if (relic is null)
                        continue;
                    count++;
                    mixString(relic.Id?.ToString());
                }
                mixInt(count);
            }
        }
        catch
        {
            mixInt(-2);
        }
    }

    private static bool HasReachableUnknownPoint(IReadOnlyList<MapPoint> immediateNextPoints)
    {
        var visited = new HashSet<MapCoord>();
        var pending = new Stack<MapPoint>();
        foreach (var point in immediateNextPoints)
        {
            if (visited.Add(point.coord))
                pending.Push(point);
        }

        while (pending.Count > 0)
        {
            var current = pending.Pop();
            if (current.PointType == MapPointType.Unknown)
                return true;
            foreach (var child in current.Children)
            {
                if (visited.Add(child.coord))
                    pending.Push(child);
            }
        }

        return false;
    }

    private static HashSet<ModelId> CollectLockedEpochEventIds(RunState run)
    {
        var locked = new HashSet<ModelId>();
        var unlockState = run.UnlockState;
        if (unlockState is null)
            return locked;

        if (!unlockState.IsEpochRevealed<Event1Epoch>())
        {
            foreach (var ev in Event1Epoch.Events)
                locked.Add(ev.Id);
        }

        if (!unlockState.IsEpochRevealed<Event2Epoch>())
        {
            foreach (var ev in Event2Epoch.Events)
                locked.Add(ev.Id);
        }

        if (!unlockState.IsEpochRevealed<Event3Epoch>())
        {
            foreach (var ev in Event3Epoch.Events)
                locked.Add(ev.Id);
        }

        return locked;
    }

    private static bool IsEventAllowedPreservingState(EventModel candidate, RunState run)
    {
        // LuminousChoir.IsAllowed calls RelicGrabBag.HasAvailableRelics, which mutates _deques in place;
        // check gold and a read-only grab-bag snapshot instead (lazy _dynamicVars caches remain harmless).
        if (candidate is LuminousChoir luminousChoir)
            return IsLuminousChoirAllowedPreservingState(luminousChoir, run);

        try
        {
            return candidate.IsAllowed(run);
        }
        catch
        {
            return false;
        }
    }

    private static bool IsLuminousChoirAllowedPreservingState(LuminousChoir luminousChoir, RunState run)
    {
        try
        {
            var requiredGold = luminousChoir.DynamicVars.Gold.BaseValue;
            foreach (var player in run.Players)
            {
                if ((decimal)player.Gold < requiredGold)
                    return false;
                if (!HasAvailableRelicsReadOnly(player.RelicGrabBag, run))
                    return false;
            }
            return true;
        }
        catch
        {
            return false;
        }
    }

    internal static bool HasAvailableRelicsReadOnly(RelicGrabBag? grabBag, IRunState run)
    {
        if (grabBag is null)
            return false;

        try
        {
            var snapshot = grabBag.ToSerializable();
            foreach (var idList in snapshot.RelicIdLists.Values)
            {
                foreach (var relicId in idList)
                {
                    if (ModelDb.GetByIdOrNull<RelicModel>(relicId) is { } relic && IsRelicAllowedSafely(relic, run))
                        return true;
                }
            }

            if (RelicGrabBagFallbackField?.GetValue(grabBag) is IEnumerable<RelicModel> fallback)
            {
                foreach (var relic in fallback)
                {
                    if (IsRelicAllowedSafely(relic, run))
                        return true;
                }
            }

            if (RelicGrabBagRefreshAllowedField?.GetValue(grabBag) is true
                && RelicGrabBagOriginalRelicsField?.GetValue(grabBag) is IEnumerable<RelicModel> originals)
            {
                foreach (var relic in originals)
                {
                    if (IsRelicAllowedSafely(relic, run))
                        return true;
                }
            }

            return false;
        }
        catch
        {
            return false;
        }
    }

    private static bool IsRelicAllowedSafely(RelicModel relic, IRunState run)
    {
        try
        {
            return relic.IsAllowed(run);
        }
        catch
        {
            return false;
        }
    }

    private static readonly Type[] ModifyNextEventParamTypes = [typeof(EventModel)];

    private static readonly ConcurrentDictionary<MethodBase, bool> ReadOnlyModifyNextEventCache = new();

    private static bool HasActiveHarmonyPatch(MethodBase? method)
    {
        if (method is null)
            return false;
        var patchInfo = HarmonyLib.Harmony.GetPatchInfo(method);
        return patchInfo is not null
            && (patchInfo.Prefixes.Count > 0
                || patchInfo.Postfixes.Count > 0
                || patchInfo.Transpilers.Count > 0
                || patchInfo.Finalizers.Count > 0);
    }

    private static bool IsProvenReadOnlyModifyNextEventMethod(MethodBase method) =>
        ReadOnlyModifyNextEventCache.GetOrAdd(method, static m =>
        {
            var exec = NativeRuleBody.ResolveExecutionMethod(m);
            if (exec is null)
                return false;
            var instructions = HarmonyLib.PatchProcessor.GetOriginalInstructions(exec);
            if (instructions is null || instructions.Count == 0)
                return false;

            foreach (var inst in instructions)
            {
                var op = inst.opcode;
                if (op == System.Reflection.Emit.OpCodes.Stfld
                    || op == System.Reflection.Emit.OpCodes.Stsfld
                    || op == System.Reflection.Emit.OpCodes.Stelem
                    || op == System.Reflection.Emit.OpCodes.Stelem_Ref
                    || op == System.Reflection.Emit.OpCodes.Stelem_I
                    || op == System.Reflection.Emit.OpCodes.Stelem_I1
                    || op == System.Reflection.Emit.OpCodes.Stelem_I2
                    || op == System.Reflection.Emit.OpCodes.Stelem_I4
                    || op == System.Reflection.Emit.OpCodes.Stelem_I8
                    || op == System.Reflection.Emit.OpCodes.Stelem_R4
                    || op == System.Reflection.Emit.OpCodes.Stelem_R8
                    || op == System.Reflection.Emit.OpCodes.Stind_I
                    || op == System.Reflection.Emit.OpCodes.Stind_I1
                    || op == System.Reflection.Emit.OpCodes.Stind_I2
                    || op == System.Reflection.Emit.OpCodes.Stind_I4
                    || op == System.Reflection.Emit.OpCodes.Stind_I8
                    || op == System.Reflection.Emit.OpCodes.Stind_R4
                    || op == System.Reflection.Emit.OpCodes.Stind_R8
                    || op == System.Reflection.Emit.OpCodes.Cpobj)
                {
                    return false;
                }

                // Allow `stind.ref` ONLY on ref parameter `__result` of a Harmony prefix/postfix (`ldarg.__result; ...; stind.ref`).
                if (op == System.Reflection.Emit.OpCodes.Stind_Ref)
                {
                    if (!m.IsStatic || !m.GetParameters().Any(p => p.Name == "__result" && p.ParameterType.IsByRef))
                        return false;
                }

                if ((op == System.Reflection.Emit.OpCodes.Call
                        || op == System.Reflection.Emit.OpCodes.Callvirt
                        || op == System.Reflection.Emit.OpCodes.Newobj)
                    && inst.operand is MethodBase called)
                {
                    var dt = called.DeclaringType;
                    if (dt is null || dt.Name == "Rng")
                        return false;
                    if (dt == typeof(ModelDb))
                        continue;
                    if (dt == typeof(string) || dt == typeof(ModelId) || dt == typeof(HashSet<string>))
                    {
                        if (dt == typeof(HashSet<string>) && called.Name != nameof(HashSet<string>.Contains))
                            return false;
                        continue;
                    }
                    if (called is MethodInfo mi && mi.IsSpecialName && mi.Name.StartsWith("get_", StringComparison.Ordinal)
                        && mi.GetParameters().Length == 0
                        && mi.ReturnType.Name != "Rng")
                    {
                        continue;
                    }
                    return false;
                }
            }

            return true;
        });

    private static bool AreHarmonyPatchesReadOnly(MethodBase? method)
    {
        if (method is null)
            return true;
        var patchInfo = HarmonyLib.Harmony.GetPatchInfo(method);
        if (patchInfo is null)
            return true;
        if (patchInfo.Transpilers.Count > 0 || patchInfo.Finalizers.Count > 0)
            return false;
        foreach (var patch in patchInfo.Prefixes.Concat(patchInfo.Postfixes))
        {
            if (!IsProvenReadOnlyModifyNextEventMethod(patch.PatchMethod))
                return false;
        }
        return true;
    }

    private static bool TryCheckModifyNextEventListeners(RunState run, out bool hasActiveListener, out bool allReadOnly)
    {
        hasActiveListener = false;
        allReadOnly = true;
        try
        {
            if (HasActiveHarmonyPatch(HookModifyNextEventMethod))
            {
                hasActiveListener = true;
                if (!AreHarmonyPatchesReadOnly(HookModifyNextEventMethod))
                    allReadOnly = false;
            }
            if (HasActiveHarmonyPatch(BaseModifyNextEventMethod))
            {
                hasActiveListener = true;
                if (!AreHarmonyPatchesReadOnly(BaseModifyNextEventMethod))
                    allReadOnly = false;
            }

            foreach (var listener in run.IterateHookListeners(null))
            {
                if (listener is null)
                    continue;
                var listenerType = listener.GetType();
                var overrides = OverridesModifyNextEventCache.GetOrAdd(listenerType, static type =>
                {
                    var method = type.GetMethod(
                        nameof(AbstractModel.ModifyNextEvent),
                        BindingFlags.Instance | BindingFlags.Public,
                        binder: null,
                        types: ModifyNextEventParamTypes,
                        modifiers: null);
                    return method is not null
                        && (BaseModifyNextEventMethod is null || method.GetBaseDefinition() == BaseModifyNextEventMethod)
                        && method.DeclaringType != typeof(AbstractModel);
                });
                if (!overrides)
                    continue;
                hasActiveListener = true;
                var overrideMethod = listenerType.GetMethod(
                    nameof(AbstractModel.ModifyNextEvent),
                    BindingFlags.Instance | BindingFlags.Public,
                    binder: null,
                    types: ModifyNextEventParamTypes,
                    modifiers: null);
                if (overrideMethod is null
                    || !IsProvenReadOnlyModifyNextEventMethod(overrideMethod)
                    || !AreHarmonyPatchesReadOnly(overrideMethod))
                {
                    allReadOnly = false;
                }
            }
            return true;
        }
        catch
        {
            // Keep observation resilient if hook listener iteration fails.
            hasActiveListener = false;
            allReadOnly = false;
            return false;
        }
    }

    private static bool HasModifyNextEventListener(RunState run)
        => TryCheckModifyNextEventListeners(run, out var hasActive, out _) && hasActive;

    // Only invoke Hook.ModifyNextEvent when an owned listener actually overrides it AND every active
    // override/Harmony patch is proven read-only (never mutating fields or advancing RNG), and probe the
    // full eligible pool (or full unvisited/act/shared fallback pools when fewer than 2 remain eligible)
    // so selective hooks replacing only a subset of events cannot spoof a constant override.
    private static NamedDefinition? DetectForcedNextEvent(
        RunState run,
        IReadOnlyList<EventModel> eligible,
        IReadOnlyList<EventModel> unvisitedCandidates,
        IReadOnlyList<EventModel> allCandidates)
    {
        if (!TryCheckModifyNextEventListeners(run, out var hasActive, out var allReadOnly) || !hasActive || !allReadOnly)
            return null;

        try
        {
            var probes = new List<EventModel>();
            var probeIds = new HashSet<ModelId>();

            void AddProbe(EventModel? ev)
            {
                if (ev is not null && probeIds.Add(ev.Id))
                    probes.Add(ev);
            }

            if (eligible.Count >= 2)
            {
                foreach (var ev in eligible)
                    AddProbe(ev);
            }
            else
            {
                // When fewer than 2 events remain eligible, collect the full fallback universe in one pass
                // so a selective hook targeting only 2 unvisited/ineligible events cannot spoof a constant override.
                foreach (var ev in eligible)
                    AddProbe(ev);
                foreach (var ev in unvisitedCandidates)
                    AddProbe(ev);
                foreach (var ev in allCandidates)
                    AddProbe(ev);
                foreach (var ev in ModelDb.AllSharedEvents)
                    AddProbe(ev);
            }

            if (probes.Count < 2)
                return null;

            EventModel? constantReplacement = null;
            var replacedAny = false;
            foreach (var probe in probes)
            {
                var result = Hook.ModifyNextEvent(run, probe);
                if (result is null)
                    return null;
                if (constantReplacement is null)
                    constantReplacement = result;
                else if (result.Id != constantReplacement.Id)
                    return null;
                if (result.Id != probe.Id)
                    replacedAny = true;
            }

            if (constantReplacement is not null && replacedAny)
                return FormatEventDefinition(constantReplacement);
        }
        catch
        {
            // Keep observation resilient if any third-party hook fails during read-only probing.
        }

        return null;
    }

    private static NamedDefinition FormatEventDefinition(EventModel ev)
    {
        var id = ev.Id.ToString();
        try
        {
            var title = ev.Title.GetFormattedText();
            return new NamedDefinition(string.IsNullOrWhiteSpace(title) ? id : title, id);
        }
        catch
        {
            return new NamedDefinition(id, id);
        }
    }
}
