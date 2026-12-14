"""Project the native act map and accepted route into connected stretches."""

from dataclasses import dataclass
from enum import StrEnum

from pydantic import MISSING

from sts2_harness.client import models as native
from sts2_harness.results import SemanticValue
from sts2_harness.route_plan import Edge, PlanRejection, PlanStatus, PlanUpdate, RoutePlan


class StretchView(SemanticValue):
    id: str
    floors: str
    rooms: str
    next: tuple[str, ...]


class MapPosition(SemanticValue):
    node: str
    stretch: str
    room: int


class ReachableSummary(SemanticValue):
    next_rooms: tuple[str, ...]
    counts: dict[str, int]


class BranchSummary(SemanticValue):
    monsters: tuple[int, int]
    elites: tuple[int, int]
    rests: tuple[int, int]
    shops: tuple[int, int]
    rest_before_first_elite: bool | None
    next_rest: int | None
    pre_boss_rest_only: bool | None


class MapView(SemanticValue):
    boss: tuple[native.NamedDefinition, ...]
    elite_pool: tuple[native.NamedDefinition, ...] | MISSING = MISSING
    normal_combats_this_act: int | MISSING = MISSING
    weak_combats_left: int | MISSING = MISSING
    at: MapPosition | None
    next: tuple[str, ...] | None
    branch_summaries: dict[str, BranchSummary] | MISSING = MISSING
    stretches: tuple[StretchView, ...]
    unknown_odds: native.MapOdds | dict[str, dict[str, native.MapOdds | None]] | None
    unknown_event_pool: native.UnknownEventPool | MISSING = MISSING
    plan: tuple[str, ...] | None


class MapRoom(StrEnum):
    MONSTER = "monster"
    ELITE = "elite"
    REST = "restsite"
    SHOP = "shop"
    TREASURE = "treasure"
    UNKNOWN = "unknown"
    BOSS = "boss"
    ANCIENT = "ancient"


class MapUnavailable(ValueError):
    """The supplied native map cannot support a trustworthy stretch projection."""


_ROOM_CODES = {
    MapRoom.MONSTER: "M",
    MapRoom.ELITE: "E",
    MapRoom.REST: "R",
    MapRoom.SHOP: "$",
    MapRoom.TREASURE: "T",
    MapRoom.UNKNOWN: "?",
    MapRoom.BOSS: "B",
    MapRoom.ANCIENT: "A",
}


def room_code(room: MapRoom) -> str:
    return _ROOM_CODES[room]


def _coordinates(position: str) -> tuple[int, int]:
    row, col = position.removeprefix("map:").split(":")
    return int(row), int(col)


@dataclass(frozen=True, slots=True)
class Stretch:
    id: str
    nodes: tuple[native.MapNode, ...]
    next: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StretchMap:
    stretches: tuple[Stretch, ...]
    by_node: dict[str, Stretch]


def split_stretches(public_map: native.PublicMap) -> StretchMap:
    nodes = {node.position: node for node in public_map.nodes}
    if len(nodes) != len(public_map.nodes):
        raise MapUnavailable("The native map contains duplicate positions.")
    try:
        for node in public_map.nodes:
            _coordinates(node.position)
            MapRoom(node.room_type)
    except ValueError as error:
        raise MapUnavailable("The native map has an unknown position or room type.") from error
    incoming: dict[str, list[str]] = {position: [] for position in nodes}
    for node in public_map.nodes:
        for child in node.children:
            if child not in incoming:
                raise MapUnavailable("The native map has a missing destination.")
            incoming[child].append(node.position)
    if public_map.legal_destinations is not None and any(
        destination not in nodes for destination in public_map.legal_destinations
    ):
        raise MapUnavailable("The native map has an unknown legal destination.")
    counts = {position: len(parents) for position, parents in incoming.items()}
    pending = [position for position, count in counts.items() if count == 0]
    visited = 0
    while pending:
        position = pending.pop()
        visited += 1
        for child in nodes[position].children:
            counts[child] -= 1
            if counts[child] == 0:
                pending.append(child)
    if visited != len(nodes):
        raise MapUnavailable("The native map contains a cycle.")
    starts = sorted(
        (
            node.position
            for node in public_map.nodes
            if len(incoming[node.position]) != 1
            or len(nodes[incoming[node.position][0]].children) != 1
        ),
        key=_coordinates,
    )
    chains: list[tuple[native.MapNode, ...]] = []
    assigned: set[str] = set()
    for start in starts:
        chain = [nodes[start]]
        assigned.add(start)
        while len(chain[-1].children) == 1:
            child = chain[-1].children[0]
            if len(incoming[child]) != 1:
                break
            if child in assigned:
                raise MapUnavailable("The native map contains a cycle.")
            chain.append(nodes[child])
            assigned.add(child)
        chains.append(tuple(chain))
    if assigned != nodes.keys():
        raise MapUnavailable("The native map contains a cycle.")
    ids = {node.position: f"s{index}" for index, chain in enumerate(chains, 1) for node in chain}
    stretches = tuple(
        Stretch(
            id=f"s{index}",
            nodes=chain,
            next=tuple(ids[child] for child in chain[-1].children if child in ids),
        )
        for index, chain in enumerate(chains, 1)
    )
    return StretchMap(
        stretches=stretches,
        by_node={node.position: stretch for stretch in stretches for node in stretch.nodes},
    )


def _entry(graph: StretchMap, position: str | None, destination: str) -> str:
    stretch = graph.by_node.get(destination)
    if stretch is None:
        return destination
    if destination == stretch.nodes[0].position:
        return stretch.id
    current = graph.by_node.get(position) if position is not None else None
    if current == stretch and any(
        node.position == position and destination in node.children for node in stretch.nodes
    ):
        return stretch.id
    return destination


def _route_nodes(plan: RoutePlan | None, position: str | None) -> tuple[str, ...] | None:
    if plan is None or plan.position != position:
        return None
    outgoing: dict[str | None, list[str]] = {}
    for edge in plan.edges:
        outgoing.setdefault(edge.source, []).append(edge.destination)
    route: list[str] = []
    current = position
    while current in outgoing:
        destinations = outgoing[current]
        if len(destinations) != 1 or destinations[0] in route:
            return None
        current = destinations[0]
        route.append(current)
    return tuple(route) if route else None


def replace_stretches(
    previous: RoutePlan | None,
    public_map: native.PublicMap,
    position: str | None,
    reason: str,
    stretches: tuple[str, ...],
) -> PlanUpdate:
    if not stretches:
        return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.EMPTY)
    if public_map.legal_destinations is None:
        return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.DESTINATIONS_UNKNOWN)
    graph = split_stretches(public_map)
    if position is not None and position not in graph.by_node:
        return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.UNKNOWN_POSITION)
    legal = [
        destination
        for destination in public_map.legal_destinations
        if _entry(graph, position, destination) == stretches[0]
    ]
    if not legal:
        return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.TRAVEL_NOT_AVAILABLE)
    if len(legal) != 1:
        return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.AMBIGUOUS_NEXT)
    first = graph.by_node.get(legal[0])
    if first is None:
        return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.UNKNOWN_NODE)
    by_id = {stretch.id: stretch for stretch in graph.stretches}
    selected = [first]
    for identity in stretches[1:]:
        stretch = by_id.get(identity)
        if stretch is None:
            return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.UNKNOWN_NODE)
        if identity not in selected[-1].next:
            return PlanUpdate(PlanStatus.REJECTED, previous, PlanRejection.DISCONNECTED)
        selected.append(stretch)
    first_index = next(i for i, node in enumerate(first.nodes) if node.position == legal[0])
    nodes = [node.position for node in first.nodes[first_index:]]
    for stretch in selected[1:]:
        nodes.extend(node.position for node in stretch.nodes)
    sources = (position, *nodes[:-1])
    edges = tuple(
        Edge(source, destination) for source, destination in zip(sources, nodes, strict=True)
    )
    return PlanUpdate(PlanStatus.ACCEPTED, RoutePlan(position, reason, edges))


def restore_stretches(
    public_map: native.PublicMap, position: str | None, stretches: tuple[str, ...]
) -> PlanUpdate:
    if not stretches:
        return PlanUpdate(PlanStatus.REJECTED, None, PlanRejection.EMPTY)
    graph = split_stretches(public_map)
    selected = next((item for item in graph.stretches if item.id == stretches[0]), None)
    if selected is None:
        destination = stretches[0]
    elif position is not None and graph.by_node.get(position) == selected:
        index = next(i for i, node in enumerate(selected.nodes) if node.position == position) + 1
        if index >= len(selected.nodes):
            return PlanUpdate(PlanStatus.REJECTED, None, PlanRejection.DISCONNECTED)
        destination = selected.nodes[index].position
    else:
        destination = selected.nodes[0].position
    # The recorded accepted plan can remain active while current travel is blocked.
    restored_map = public_map.model_copy(update={"legal_destinations": (destination,)})
    return replace_stretches(None, restored_map, position, "", stretches)


def planned_stretches(
    graph: StretchMap, position: str | None, plan: RoutePlan | None
) -> tuple[str, ...] | None:
    route = _route_nodes(plan, position)
    if route is None:
        return None
    result: list[str] = []
    expected: list[str] = []
    previous: Stretch | None = None
    for index, node in enumerate(route):
        stretch = graph.by_node.get(node)
        if stretch is None:
            return None
        if stretch != previous:
            result.append(_entry(graph, position, node) if index == 0 else stretch.id)
            start = next(i for i, item in enumerate(stretch.nodes) if item.position == node)
            if index and start != 0:
                return None
            if previous is not None and stretch.id not in previous.next:
                return None
            expected.extend(item.position for item in stretch.nodes[start:])
        previous = stretch
    return tuple(result) if tuple(expected) == route else None


def planned_route(
    public_map: native.PublicMap, progress: native.Progress, plan: RoutePlan | None
) -> tuple[str, ...] | MISSING:
    route = _route_nodes(plan, progress.position)
    if route is None:
        return MISSING
    graph = split_stretches(public_map)
    groups: list[str] = []
    previous: Stretch | None = None
    for node in route:
        stretch = graph.by_node.get(node)
        if stretch is None:
            return MISSING
        room = next(item.room_type for item in stretch.nodes if item.position == node)
        code = _ROOM_CODES[MapRoom(room)]
        if stretch != previous:
            groups.append(code)
        else:
            groups[-1] += code
        previous = stretch
    return tuple(groups)


@dataclass(frozen=True, slots=True)
class _BranchDp:
    monsters: tuple[int, int]
    elites: tuple[int, int]
    rests: tuple[int, int]
    shops: tuple[int, int]
    rest_before_first_elite: bool
    next_rest: int | None
    has_non_pre_boss_rest: bool


def _branch_summaries(
    graph: StretchMap,
    public_map: native.PublicMap,
    position: str | None,
    next_entries: tuple[str, ...] | None,
    projected_plan: tuple[str, ...] | None,
) -> dict[str, BranchSummary] | MISSING:
    if (
        public_map.legal_destinations is None
        or not next_entries
        or (len(next_entries) < 2 and projected_plan is not None)
    ):
        return MISSING
    nodes = {node.position: node for node in public_map.nodes}
    in_degree: dict[str, int] = {pos: 0 for pos in nodes}
    for node in public_map.nodes:
        for child in node.children:
            in_degree[child] += 1
    pending = [pos for pos, degree in in_degree.items() if degree == 0]
    order: list[str] = []
    while pending:
        pos = pending.pop()
        order.append(pos)
        for child in nodes[pos].children:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                pending.append(child)
    stats: dict[str, _BranchDp] = {}
    for pos in reversed(order):
        room = MapRoom(nodes[pos].room_type)
        monster = 1 if room is MapRoom.MONSTER else 0
        elite = 1 if room is MapRoom.ELITE else 0
        rest = 1 if room is MapRoom.REST else 0
        shop = 1 if room is MapRoom.SHOP else 0
        children = nodes[pos].children
        if not children:
            stats[pos] = _BranchDp(
                monsters=(monster, monster),
                elites=(elite, elite),
                rests=(rest, rest),
                shops=(shop, shop),
                rest_before_first_elite=False,
                next_rest=1 if room is MapRoom.REST else None,
                has_non_pre_boss_rest=room is MapRoom.REST,
            )
            continue
        child_stats = [stats[child] for child in children]
        monsters = (
            monster + min(item.monsters[0] for item in child_stats),
            monster + max(item.monsters[1] for item in child_stats),
        )
        elites = (
            elite + min(item.elites[0] for item in child_stats),
            elite + max(item.elites[1] for item in child_stats),
        )
        rests = (
            rest + min(item.rests[0] for item in child_stats),
            rest + max(item.rests[1] for item in child_stats),
        )
        shops = (
            shop + min(item.shops[0] for item in child_stats),
            shop + max(item.shops[1] for item in child_stats),
        )
        if room is MapRoom.ELITE:
            rest_before = False
        elif room is MapRoom.REST:
            rest_before = any(item.elites[1] > 0 for item in child_stats)
        else:
            rest_before = any(item.rest_before_first_elite for item in child_stats)
        if room is MapRoom.REST:
            next_rest: int | None = 1
        else:
            child_rests = [item.next_rest for item in child_stats if item.next_rest is not None]
            next_rest = (min(child_rests) + 1) if child_rests else None
        is_pre_boss_rest = room is MapRoom.REST and all(
            MapRoom(nodes[child].room_type) is MapRoom.BOSS for child in children
        )
        has_non_pre_boss_rest = (room is MapRoom.REST and not is_pre_boss_rest) or any(
            item.has_non_pre_boss_rest for item in child_stats
        )
        stats[pos] = _BranchDp(
            monsters=monsters,
            elites=elites,
            rests=rests,
            shops=shops,
            rest_before_first_elite=rest_before,
            next_rest=next_rest,
            has_non_pre_boss_rest=has_non_pre_boss_rest,
        )
    merged: dict[str, _BranchDp] = {}
    for destination in public_map.legal_destinations:
        entry = _entry(graph, position, destination)
        node_stat = stats[destination]
        existing = merged.get(entry)
        if existing is None:
            merged[entry] = node_stat
        else:
            merged_next_rests = [
                value for value in (existing.next_rest, node_stat.next_rest) if value is not None
            ]
            merged[entry] = _BranchDp(
                monsters=(
                    min(existing.monsters[0], node_stat.monsters[0]),
                    max(existing.monsters[1], node_stat.monsters[1]),
                ),
                elites=(
                    min(existing.elites[0], node_stat.elites[0]),
                    max(existing.elites[1], node_stat.elites[1]),
                ),
                rests=(
                    min(existing.rests[0], node_stat.rests[0]),
                    max(existing.rests[1], node_stat.rests[1]),
                ),
                shops=(
                    min(existing.shops[0], node_stat.shops[0]),
                    max(existing.shops[1], node_stat.shops[1]),
                ),
                rest_before_first_elite=(
                    existing.rest_before_first_elite or node_stat.rest_before_first_elite
                ),
                next_rest=min(merged_next_rests) if merged_next_rests else None,
                has_non_pre_boss_rest=(
                    existing.has_non_pre_boss_rest or node_stat.has_non_pre_boss_rest
                ),
            )
    return {
        entry: BranchSummary(
            monsters=item.monsters,
            elites=item.elites,
            rests=item.rests,
            shops=item.shops,
            rest_before_first_elite=None if item.elites[1] == 0 else item.rest_before_first_elite,
            next_rest=item.next_rest,
            pre_boss_rest_only=None if item.rests[1] == 0 else (not item.has_non_pre_boss_rest),
        )
        for entry, item in merged.items()
    }


def _has_reachable_unknown_from_legal(
    nodes: dict[str, native.MapNode],
    legal_destinations: tuple[str, ...] | None,
) -> bool:
    if not legal_destinations:
        return False
    seen: set[str] = set()
    pending = list(legal_destinations)
    while pending:
        pos = pending.pop()
        if pos in seen or pos not in nodes:
            continue
        seen.add(pos)
        if nodes[pos].room_type == MapRoom.UNKNOWN:
            return True
        pending.extend(nodes[pos].children)
    return False


def has_reachable_unknown_from_legal(public_map: native.PublicMap) -> bool:
    nodes = {node.position: node for node in public_map.nodes}
    return _has_reachable_unknown_from_legal(nodes, public_map.legal_destinations)


def project_map(
    public_map: native.PublicMap,
    progress: native.Progress,
    plan: RoutePlan | None,
    *,
    allow_unknown_event_pool: bool = False,
) -> MapView:
    graph = split_stretches(public_map)
    nodes = {node.position: node for node in public_map.nodes}
    position = progress.position
    current = graph.by_node.get(position) if position is not None else None
    if position is not None and current is None:
        raise MapUnavailable("The current position is absent from the native map.")
    at = (
        MapPosition(
            node=position,
            stretch=current.id,
            room=next(
                index for index, node in enumerate(current.nodes, 1) if node.position == position
            ),
        )
        if position is not None and current is not None
        else None
    )
    children = {child for node in public_map.nodes for child in node.children}
    roots = (
        list(nodes[position].children)
        if position is not None and position in nodes
        else [node.position for node in public_map.nodes if node.position not in children]
        if position is None
        else []
    )
    if public_map.legal_destinations is not None:
        roots.extend(public_map.legal_destinations)
    reached: set[str] = set()
    pending = roots
    while pending:
        node = pending.pop()
        if node in reached or node not in nodes:
            continue
        reached.add(node)
        pending.extend(nodes[node].children)
    visible = tuple(
        stretch
        for stretch in graph.stretches
        if any(node.position in reached for node in stretch.nodes)
    )
    odds: dict[str, dict[str, native.MapOdds | None]] = {}
    for stretch in visible:
        values = {
            str(index): node.odds if isinstance(node.odds, native.MapOdds) else None
            for index, node in enumerate(stretch.nodes, 1)
            if node.room_type == MapRoom.UNKNOWN and node.position in reached
        }
        if values:
            odds[stretch.id] = values
    all_odds = [value for values in odds.values() for value in values.values()]
    summary = (
        all_odds[0]
        if all_odds and all(value == all_odds[0] for value in all_odds)
        else odds or None
    )
    next_entries = (
        tuple(_entry(graph, position, node) for node in public_map.legal_destinations)
        if public_map.legal_destinations is not None
        else None
    )
    projected_plan = planned_stretches(graph, position, plan)
    normal_combats_this_act: int | MISSING = (
        public_map.normal_combats_this_act
        if public_map.normal_combats_this_act is not None
        else MISSING
    )
    weak_combats_left: int | MISSING = (
        max(0, public_map.weak_encounters_in_act - public_map.normal_combats_this_act)
        if (
            public_map.normal_combats_this_act is not None
            and public_map.weak_encounters_in_act is not None
        )
        else MISSING
    )
    return MapView(
        boss=public_map.bosses,
        elite_pool=public_map.elite_pool,
        normal_combats_this_act=normal_combats_this_act,
        weak_combats_left=weak_combats_left,
        at=at,
        next=next_entries,
        branch_summaries=_branch_summaries(
            graph, public_map, position, next_entries, projected_plan
        ),
        stretches=tuple(
            StretchView(
                id=stretch.id,
                floors=(
                    str(_coordinates(stretch.nodes[0].position)[0])
                    if len(stretch.nodes) == 1
                    else f"{_coordinates(stretch.nodes[0].position)[0]}-"
                    f"{_coordinates(stretch.nodes[-1].position)[0]}"
                ),
                rooms="".join(_ROOM_CODES[MapRoom(node.room_type)] for node in stretch.nodes),
                next=stretch.next,
            )
            for stretch in visible
        ),
        unknown_odds=summary,
        unknown_event_pool=(
            public_map.unknown_event_pool
            if (
                allow_unknown_event_pool
                and public_map.unknown_event_pool is not MISSING
                and _has_reachable_unknown_from_legal(nodes, public_map.legal_destinations)
            )
            else MISSING
        ),
        plan=projected_plan,
    )


def is_post_boss(progress: native.Progress, public_map: native.PublicMap | MISSING) -> bool:
    if isinstance(progress.bosses_left, int):
        return progress.bosses_left == 0
    return (
        progress.room_type == MapRoom.BOSS
        and public_map is not MISSING
        and not public_map.legal_destinations
        and any(
            node.position == progress.position and not node.children for node in public_map.nodes
        )
    )


def upcoming_act_bosses(
    public_map: native.PublicMap | MISSING, progress: native.Progress
) -> tuple[native.NamedDefinition, ...]:
    if public_map is MISSING or not public_map.bosses:
        return ()
    remaining = progress.bosses_left
    if isinstance(remaining, int):
        if remaining == 0:
            return ()
        if remaining <= len(public_map.bosses):
            return public_map.bosses[-remaining:]
        return public_map.bosses
    if is_post_boss(progress, public_map):
        return ()
    return public_map.bosses


def upcoming_act_elites(
    public_map: native.PublicMap | MISSING,
    progress: native.Progress,
    plan: RoutePlan | None = None,
) -> tuple[native.NamedDefinition, ...]:
    if (
        public_map is MISSING
        or public_map.elite_pool is MISSING
        or not public_map.elite_pool
        or progress.room_type == MapRoom.BOSS
        or is_post_boss(progress, public_map)
    ):
        return ()
    nodes = {node.position: node for node in public_map.nodes}
    position = progress.position
    route = _route_nodes(plan, position)
    if route is not None and all(pos in nodes for pos in route):
        if any(nodes[pos].room_type == MapRoom.ELITE for pos in route):
            return public_map.elite_pool
        # A partial plan may stop before the Boss; check rooms reachable after its tail.
        roots = list(nodes[route[-1]].children)
    else:
        children = {child for node in public_map.nodes for child in node.children}
        roots = (
            list(nodes[position].children)
            if position is not None and position in nodes
            else [node.position for node in public_map.nodes if node.position not in children]
            if position is None
            else []
        )
        if public_map.legal_destinations is not None:
            roots.extend(public_map.legal_destinations)
    reached: set[str] = set()
    pending = roots
    while pending:
        pos = pending.pop()
        if pos in reached or pos not in nodes:
            continue
        reached.add(pos)
        if nodes[pos].room_type == MapRoom.ELITE:
            return public_map.elite_pool
        pending.extend(nodes[pos].children)
    return ()


def reachable_room_summary(
    public_map: native.PublicMap | MISSING, progress: native.Progress
) -> ReachableSummary | MISSING:
    if public_map is MISSING or not public_map.nodes or is_post_boss(progress, public_map):
        return MISSING
    nodes = {node.position: node for node in public_map.nodes}
    position = progress.position
    if progress.room_type == MapRoom.BOSS and (position is None or position not in nodes):
        return MISSING
    children = {child for node in public_map.nodes for child in node.children}
    roots = (
        list(nodes[position].children)
        if position is not None and position in nodes
        else [node.position for node in public_map.nodes if node.position not in children]
        if position is None
        else []
    )
    if public_map.legal_destinations is not None:
        roots = list(dict.fromkeys((*roots, *public_map.legal_destinations)))
    immediate = list(public_map.legal_destinations) if public_map.legal_destinations else roots
    reached: set[str] = set()
    pending = list(roots)
    while pending:
        pos = pending.pop()
        if pos in reached or pos not in nodes:
            continue
        reached.add(pos)
        pending.extend(nodes[pos].children)
    if not reached:
        return MISSING
    try:
        next_rooms = tuple(
            dict.fromkeys(
                _ROOM_CODES[MapRoom(nodes[pos].room_type)] for pos in immediate if pos in nodes
            )
        )
        raw_counts: dict[str, int] = {}
        for pos in reached:
            code = _ROOM_CODES[MapRoom(nodes[pos].room_type)]
            raw_counts[code] = raw_counts.get(code, 0) + 1
    except ValueError as error:
        raise MapUnavailable("The native map has an unknown room type.") from error
    counts = {code: raw_counts[code] for code in _ROOM_CODES.values() if code in raw_counts}
    return ReachableSummary(next_rooms=next_rooms, counts=counts)
