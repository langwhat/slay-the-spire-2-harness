using System.Collections.Immutable;
using System.Reflection;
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

    private static readonly FieldInfo? RelicGrabBagFallbackField =
        typeof(RelicGrabBag).GetField("_mpFallbackDequeue", PrivateInstance);

    private static readonly FieldInfo? RelicGrabBagRefreshAllowedField =
        typeof(RelicGrabBag).GetField("_refreshAllowed", PrivateInstance);

    private static readonly FieldInfo? RelicGrabBagOriginalRelicsField =
        typeof(RelicGrabBag).GetField("_originalRelics", PrivateInstance);

    public static string NodePosition(MapCoord coord) => $"map:{coord.row}:{coord.col}";

    public static string? CurrentNodePosition(RunState run) =>
        run.CurrentMapCoord is { } coord ? NodePosition(coord) : null;

    public static PublicMap? Observe(RunState run)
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
        var unknownEventPool = legalPoints.Count > 0 && HasReachableUnknownPoint(legalPoints)
            ? CaptureUnknownEventPool(run)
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
    internal static UnknownEventPool? CaptureUnknownEventPool(RunState run)
    {
        if (run.Act is null)
            return null;

        var lockedIds = CollectLockedEpochEventIds(run);
        var uniqueCandidates = new List<EventModel>();
        var seen = new HashSet<ModelId>();

        foreach (var candidate in run.Act.AllEvents.Concat(ModelDb.AllSharedEvents))
        {
            if (candidate is null || !seen.Add(candidate.Id) || lockedIds.Contains(candidate.Id))
                continue;
            uniqueCandidates.Add(candidate);
        }

        var allowed = new List<EventModel>();
        foreach (var candidate in uniqueCandidates)
        {
            if (IsEventAllowedPreservingState(candidate, run))
                allowed.Add(candidate);
        }

        var visited = run.VisitedEventIds;
        var eligible = visited is { Count: > 0 }
            ? allowed.Where(candidate => !visited.Contains(candidate.Id)).ToList()
            : allowed;

        // Native RoomSet.EnsureNextEventIsValid does not run a second visited-ignoring scan on exhaustion;
        // once every eligible event is visited, omit the ordinary pool (retaining ForcedOverride if active).
        var sortedEligible = eligible
            .OrderBy(candidate => candidate.Id.ToString(), StringComparer.Ordinal)
            .Select(FormatEventDefinition)
            .ToImmutableArray();

        var forcedOverride = DetectForcedNextEvent(run, uniqueCandidates);
        if (sortedEligible.IsEmpty && forcedOverride is null)
            return null;

        return new UnknownEventPool(sortedEligible)
        {
            ForcedOverride = forcedOverride,
        };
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

    // Dual-probe native Hook.ModifyNextEvent with two distinct events to characterize constant native overrides (e.g., LanternKey).
    private static NamedDefinition? DetectForcedNextEvent(RunState run, IReadOnlyList<EventModel> candidates)
    {
        try
        {
            EventModel? probeA = null;
            EventModel? probeB = null;
            foreach (var ev in candidates.Concat(ModelDb.AllSharedEvents))
            {
                if (ev is null)
                    continue;
                if (probeA is null)
                {
                    probeA = ev;
                }
                else if (ev.Id != probeA.Id)
                {
                    probeB = ev;
                    break;
                }
            }

            if (probeA is null || probeB is null)
                return null;

            var resultA = Hook.ModifyNextEvent(run, probeA);
            var resultB = Hook.ModifyNextEvent(run, probeB);
            if (resultA is not null
                && resultB is not null
                && resultA.Id == resultB.Id
                && (resultA.Id != probeA.Id || resultB.Id != probeB.Id))
            {
                return FormatEventDefinition(resultA);
            }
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
