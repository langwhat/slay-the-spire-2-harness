using System.Collections.Immutable;
using System.Reflection;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Map;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Nodes.Screens.Map;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;
using Sts2Mod.Core.Observation;
using Sts2Mod.Execution;

namespace Sts2Mod.Observation;

/// <summary>
/// Builds deterministic <see cref="PublicMap"/> views directly from native <see cref="RunState"/> and <see cref="ActMap"/>.
/// </summary>
internal static class MapObserver
{
    private static readonly PropertyInfo? ActWeakEncountersProperty =
        typeof(ActModel).GetProperty("NumberOfWeakEncounters", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);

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

        return new PublicMap(bosses.ToImmutable(), nodes)
        {
            LegalDestinations = ObserveLegalDestinations(run, immediateNextPoints),
            ElitePool = elitePool.IsEmpty ? null : elitePool,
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
}
