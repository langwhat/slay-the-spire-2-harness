import json

import pytest
from pydantic import MISSING
from test_mod_client import COMBAT

from sts2_harness.client.models import CombatState, DecisionOwner, Observation, Progress, PublicMap
from sts2_harness.context import CombatActInput, Context
from sts2_harness.context.map_projection import (
    ReachableSummary,
    is_post_boss,
    planned_route,
    project_map,
    reachable_room_summary,
    upcoming_act_bosses,
    upcoming_act_elites,
)
from sts2_harness.route_plan import Edge, RoutePlan


def test_map_uses_one_odds_value_when_all_reachable_unknown_rooms_match() -> None:
    raw_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"首领","definition_id":"ENCOUNTER.BOSS"}],'
        '"elite_pool":[{"name":"精英","definition_id":"ENCOUNTER.ELITE"}],"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"unknown","children":["map:2:0"],'
        '"odds":{"monster":0.6,"event":0.4}},'
        '{"position":"map:2:0","room_type":"unknown","children":[],'
        '"odds":{"monster":0.6,"event":0.4}}],"legal_destinations":["map:1:0"]}'
    )
    progress = Progress(acts=3, act=1, floor=0, position="map:0:0", room_type="ancient")

    view = json.loads(project_map(raw_map, progress, None).to_json())

    assert view["boss"] == [{"name": "首领", "definition_id": "ENCOUNTER.BOSS"}]
    assert view["elite_pool"] == [{"name": "精英", "definition_id": "ENCOUNTER.ELITE"}]
    assert view["next"] == ["s1"]
    assert view["stretches"] == [{"id": "s1", "floors": "0-2", "rooms": "A??", "next": []}]
    assert view["unknown_odds"] == {"monster": 0.6, "event": 0.4}


def test_unknown_and_known_empty_destinations_stay_distinct() -> None:
    progress = Progress(acts=3, act=1, floor=None, position=None, room_type=None)
    unknown = PublicMap.model_validate_json('{"bosses":[],"nodes":[],"legal_destinations":null}')
    empty = PublicMap.model_validate_json('{"bosses":[],"nodes":[],"legal_destinations":[]}')

    assert json.loads(project_map(unknown, progress, None).to_json()) == {
        "boss": [],
        "at": None,
        "next": None,
        "stretches": [],
        "unknown_odds": None,
        "plan": None,
    }
    assert json.loads(project_map(empty, progress, None).to_json())["next"] == []


def test_partial_and_complete_routes_keep_known_room_order() -> None:
    rooms = (
        "ancient",
        "monster",
        "elite",
        "unknown",
        "restsite",
        "shop",
        "treasure",
        "monster",
        "boss",
    )
    raw_map = PublicMap.model_validate_json(
        json.dumps(
            {
                "bosses": [],
                "nodes": [
                    {
                        "position": f"map:{i}:0",
                        "room_type": room,
                        "children": [f"map:{i + 1}:0"] if i < 8 else [],
                    }
                    for i, room in enumerate(rooms)
                ],
                "legal_destinations": ["map:2:0"],
            }
        )
    )
    progress = Progress(acts=3, act=1, floor=1, position="map:1:0", room_type="monster")
    full = RoutePlan(
        "map:1:0", "rest", tuple(Edge(f"map:{i}:0", f"map:{i + 1}:0") for i in range(1, 8))
    )
    partial = RoutePlan("map:1:0", "rest", full.edges[:3])

    assert planned_route(raw_map, progress, full) == ("E?R$TMB",)
    assert planned_route(raw_map, progress, partial) == ("E?R",)
    assert json.loads(project_map(raw_map, progress, full).to_json())["plan"] == ["s1"]
    assert json.loads(project_map(raw_map, progress, partial).to_json())["plan"] is None


def test_combat_progress_receives_remaining_stretch_rooms_and_native_boss_count() -> None:
    observation = Observation.model_validate_json(COMBAT)
    assert isinstance(observation.state, CombatState)
    progress = observation.state.progress.model_copy(
        update={"position": "map:0:0", "bosses_left": 2}
    )
    public_map = PublicMap.model_validate_json(
        '{"bosses":[],"nodes":['
        '{"position":"map:0:0","room_type":"monster","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"restsite","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    observation = observation.model_copy(
        update={
            "map": public_map,
            "state": observation.state.model_copy(update={"progress": progress}),
        }
    )
    context = Context(DecisionOwner.COMBAT)
    context.set_route_plan(
        RoutePlan("map:0:0", "rest", (Edge("map:0:0", "map:1:0"), Edge("map:1:0", "map:2:0")))
    )
    context.append_task(CombatActInput(), observation)
    rendered = json.loads(context.model_input()[-1].text)["observation"]["progress"]
    assert rendered["route"] == ["RB"] and rendered["bosses_left"] == 2
    assert planned_route(public_map, progress, None) is MISSING


@pytest.mark.parametrize(
    ("act", "room", "bosses_left", "published", "expected_indices"),
    [
        # Act 1 single boss: monster, elite, and active boss all show the Act 1 Boss.
        (1, "monster", 1, 1, (0,)),
        (1, "elite", 1, 1, (0,)),
        (1, "boss", 1, 1, (0,)),
        # Act 2 single boss: monster, elite, and active boss all show the Act 2 Boss.
        (2, "monster", 1, 1, (0,)),
        (2, "elite", 1, 1, (0,)),
        (2, "boss", 1, 1, (0,)),
        # Act 3 double boss: monster, elite, Boss 1 of 2, and Boss 2 of 2.
        (3, "monster", 2, 2, (0, 1)),
        (3, "elite", 2, 2, (0, 1)),
        (3, "boss", 2, 2, (0, 1)),
        (3, "boss", 1, 2, (1,)),
        # Partial publication (len(bosses) < bosses_left) preserves known Bosses safely.
        (3, "boss", 2, 1, (0,)),
        (3, "monster", 2, 0, ()),
        # Post-Boss (bosses_left == 0) omits progress.boss.
        (1, "boss", 0, 1, ()),
        (3, "boss", 0, 2, ()),
        # Legacy recordings without bosses_left fall back to the terminal Boss-node heuristic.
        (1, "monster", None, 1, (0,)),
        (1, "boss", None, 1, ()),
    ],
)
def test_combat_progress_boss_unified_across_acts_rooms_and_edge_cases(
    act: int,
    room: str,
    bosses_left: int | None,
    published: int,
    expected_indices: tuple[int, ...],
) -> None:
    payload = json.loads(COMBAT)
    bosses = [
        {"name": "女王", "definition_id": "ENCOUNTER.QUEEN_BOSS"},
        {"name": "实验体", "definition_id": "ENCOUNTER.TEST_SUBJECT_BOSS"},
    ]
    payload["map"] = {
        "bosses": bosses[:published],
        "nodes": [{"position": "map:4:0", "room_type": room, "children": []}],
        "legal_destinations": [],
    }
    payload["state"]["progress"].update(act=act, position="map:4:0", room_type=room)
    if bosses_left is None:
        payload["state"]["progress"].pop("bosses_left", None)
    else:
        payload["state"]["progress"]["bosses_left"] = bosses_left
    context = Context(DecisionOwner.COMBAT, minimal=True)
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(payload)))
    progress = json.loads(context.model_input()[-1].text)["observation"]["progress"]

    expected = [bosses[index] for index in expected_indices] or None
    assert progress.get("boss") == expected


def test_combat_progress_boss_omitted_when_map_is_missing() -> None:
    payload = json.loads(COMBAT)
    payload.pop("map", None)
    payload["state"]["progress"].update(act=3, position="map:4:0", room_type="boss", bosses_left=2)
    context = Context(DecisionOwner.COMBAT, minimal=True)
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(payload)))
    progress = json.loads(context.model_input()[-1].text)["observation"]["progress"]

    assert "boss" not in progress


def test_is_post_boss_and_upcoming_helpers_handle_active_boss_and_legacy_fallbacks() -> None:
    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"},'
        '{"name":"实验体","definition_id":"ENCOUNTER.TEST_SUBJECT_BOSS"}],'
        '"elite_pool":[{"name":"精英","definition_id":"ENCOUNTER.ELITE"}],'
        '"nodes":['
        '{"position":"map:0:0","room_type":"monster","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"elite","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":[]}'
    )

    # Active Boss 1 of 2 on terminal Boss node: not post-boss, both bosses upcoming,
    # and no elites or reachable rooms ahead.
    boss_one = Progress(
        acts=3, act=3, floor=48, position="map:2:0", room_type="boss", bosses_left=2
    )
    assert is_post_boss(boss_one, public_map) is False
    assert [boss.definition_id for boss in upcoming_act_bosses(public_map, boss_one)] == [
        "ENCOUNTER.QUEEN_BOSS",
        "ENCOUNTER.TEST_SUBJECT_BOSS",
    ]
    assert upcoming_act_elites(public_map, boss_one) == ()
    assert reachable_room_summary(public_map, boss_one) is MISSING

    # Active Boss 2 of 2 (even with position=None): only Boss 2 remains, no elites/rooms leak.
    boss_two = Progress(acts=3, act=3, floor=49, position=None, room_type="boss", bosses_left=1)
    assert is_post_boss(boss_two, public_map) is False
    assert [boss.definition_id for boss in upcoming_act_bosses(public_map, boss_two)] == [
        "ENCOUNTER.TEST_SUBJECT_BOSS"
    ]
    assert upcoming_act_elites(public_map, boss_two) == ()
    assert reachable_room_summary(public_map, boss_two) is MISSING

    # Partial boss publication (bosses_left > len(bosses)) returns known Bosses safely.
    partial_map = public_map.model_copy(update={"bosses": public_map.bosses[:1]})
    assert [boss.definition_id for boss in upcoming_act_bosses(partial_map, boss_one)] == [
        "ENCOUNTER.QUEEN_BOSS"
    ]

    # Post-Boss (bosses_left == 0) in Boss room or epilogue Event room.
    post_boss = Progress(
        acts=3, act=3, floor=49, position="map:2:0", room_type="boss", bosses_left=0
    )
    post_epilogue = Progress(
        acts=3, act=3, floor=50, position="map:2:0", room_type="event", bosses_left=0
    )
    assert is_post_boss(post_boss, public_map) is True
    assert is_post_boss(post_epilogue, public_map) is True
    assert upcoming_act_bosses(public_map, post_boss) == ()
    assert upcoming_act_bosses(public_map, post_epilogue) == ()
    assert upcoming_act_bosses(MISSING, boss_one) == ()

    # Legacy recordings without bosses_left fall back to the map-node heuristic.
    legacy_boss = Progress(acts=3, act=1, floor=16, position="map:2:0", room_type="boss")
    legacy_monster = Progress(acts=3, act=1, floor=1, position="map:0:0", room_type="monster")
    assert is_post_boss(legacy_boss, public_map) is True
    assert upcoming_act_bosses(public_map, legacy_boss) == ()
    assert is_post_boss(legacy_monster, public_map) is False
    assert [boss.definition_id for boss in upcoming_act_bosses(public_map, legacy_monster)] == [
        "ENCOUNTER.QUEEN_BOSS",
        "ENCOUNTER.TEST_SUBJECT_BOSS",
    ]


def test_reachable_room_summary_counts_ahead_rooms_and_handles_post_boss() -> None:
    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"Boss","definition_id":"ENCOUNTER.BOSS"}],"nodes":['
        '{"position":"map:0:0","room_type":"monster","children":["map:1:0","map:1:1","map:1:2"]},'
        '{"position":"map:1:0","room_type":"elite","children":["map:2:0"]},'
        '{"position":"map:1:1","room_type":"elite","children":["map:2:0"]},'
        '{"position":"map:1:2","room_type":"shop","children":["map:2:1"]},'
        '{"position":"map:2:0","room_type":"restsite","children":["map:3:0"]},'
        '{"position":"map:2:1","room_type":"unknown","children":["map:3:0"]},'
        '{"position":"map:3:0","room_type":"boss","children":[]}],'
        '"legal_destinations":null}'
    )
    progress = Progress(acts=3, act=1, floor=1, position="map:0:0", room_type="monster")
    assert reachable_room_summary(public_map, progress) == ReachableSummary(
        next_rooms=("E", "$"),
        counts={"E": 2, "R": 1, "$": 1, "?": 1, "B": 1},
    )

    post_boss = Progress(
        acts=3, act=1, floor=16, position="map:3:0", room_type="boss", bosses_left=0
    )
    assert reachable_room_summary(public_map, post_boss) is MISSING
    assert reachable_room_summary(MISSING, progress) is MISSING


def test_branch_summaries_dag_dp_handles_diamonds_no_elite_and_rest_before_elite() -> None:
    # Branch graph from start map:0:0:
    # - s2 (map:1:0, M) -> diamond fork:
    #     - map:2:0 (R) -> map:3:0 (E) -> map:4:0 (R) -> map:5:0 (B):
    #       elites=1, rests=2, shops=0, rest_before=True
    #     - map:2:1 ($) -> map:3:0 (E) -> map:4:0 (R) -> map:5:0 (B):
    #       elites=1, rests=1, shops=1, rest_before=False
    #     - map:2:1 ($) -> map:3:1 (M) -> map:4:0 (R) -> map:5:0 (B):
    #       elites=0, rests=1, shops=1
    #   => s2: elites=[0,1], rests=[1,2], shops=[0,1], rest_before_first_elite=True
    # - s3 (map:1:1, M) -> fork:
    #     - map:2:2 (E) -> map:4:0 (R) -> map:5:0 (B):
    #       elites=1, rests=1, shops=0, rest_before=False
    #     - map:2:3 (R) -> map:4:0 (R) -> map:5:0 (B):
    #       elites=0, rests=2, shops=0
    #   => s3: elites=[0,1], rests=[1,2], shops=[0,0], rest_before_first_elite=False
    #      (the rest path never reaches an elite; the only elite path hits E before any R)
    # - s4 (map:1:2, $) -> map:2:3 (R) -> map:4:0 (R) -> map:5:0 (B)  [elites=0, rests=2, shops=1]
    #   => s4: elites=[0,0], rests=[2,2], shops=[1,1], rest_before_first_elite=None
    public_map = PublicMap.model_validate_json(
        json.dumps(
            {
                "bosses": [{"name": "Boss", "definition_id": "ENCOUNTER.BOSS"}],
                "nodes": [
                    {
                        "position": "map:0:0",
                        "room_type": "ancient",
                        "children": ["map:1:0", "map:1:1", "map:1:2"],
                    },
                    {
                        "position": "map:1:0",
                        "room_type": "monster",
                        "children": ["map:2:0", "map:2:1"],
                    },
                    {
                        "position": "map:1:1",
                        "room_type": "monster",
                        "children": ["map:2:2", "map:2:3"],
                    },
                    {"position": "map:1:2", "room_type": "shop", "children": ["map:2:3"]},
                    {"position": "map:2:0", "room_type": "restsite", "children": ["map:3:0"]},
                    {
                        "position": "map:2:1",
                        "room_type": "shop",
                        "children": ["map:3:0", "map:3:1"],
                    },
                    {"position": "map:2:2", "room_type": "elite", "children": ["map:4:0"]},
                    {"position": "map:2:3", "room_type": "restsite", "children": ["map:4:0"]},
                    {"position": "map:3:0", "room_type": "elite", "children": ["map:4:0"]},
                    {"position": "map:3:1", "room_type": "monster", "children": ["map:4:0"]},
                    {"position": "map:4:0", "room_type": "restsite", "children": ["map:5:0"]},
                    {"position": "map:5:0", "room_type": "boss", "children": []},
                ],
                "legal_destinations": ["map:1:0", "map:1:1", "map:1:2"],
            }
        )
    )
    progress = Progress(acts=3, act=1, floor=0, position="map:0:0", room_type="ancient")
    projected = json.loads(project_map(public_map, progress, None).to_json())
    assert projected["next"] == ["s2", "s3", "s4"]
    assert projected["branch_summaries"] == {
        "s2": {
            "monsters": [1, 2],
            "elites": [0, 1],
            "rests": [1, 2],
            "shops": [0, 1],
            "rest_before_first_elite": True,
            "next_rest": 2,
            "pre_boss_rest_only": False,
        },
        "s3": {
            "monsters": [1, 1],
            "elites": [0, 1],
            "rests": [1, 2],
            "shops": [0, 0],
            "rest_before_first_elite": False,
            "next_rest": 2,
            "pre_boss_rest_only": False,
        },
        "s4": {
            "monsters": [0, 0],
            "elites": [0, 0],
            "rests": [2, 2],
            "shops": [1, 1],
            "rest_before_first_elite": None,
            "next_rest": 2,
            "pre_boss_rest_only": False,
        },
    }

    # With >= 2 legal destinations, branch_summaries stays emitted even when a plan is active.
    plan = RoutePlan(
        "map:0:0",
        "safe",
        (
            Edge("map:0:0", "map:1:2"),
            Edge("map:1:2", "map:2:3"),
            Edge("map:2:3", "map:4:0"),
            Edge("map:4:0", "map:5:0"),
        ),
    )
    planned_view = json.loads(project_map(public_map, progress, plan).to_json())
    assert planned_view["plan"] == ["s4", "s8", "s11"]
    assert planned_view["branch_summaries"] == projected["branch_summaries"]


def test_branch_summaries_emission_rules_and_special_mid_stretch_entry() -> None:
    from test_mod_client import RUN

    from sts2_harness.client.models import RunState
    from sts2_harness.context import RunActInput

    public_map = PublicMap.model_validate_json(
        '{"bosses":[],"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"elite","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"restsite","children":["map:3:0"]},'
        '{"position":"map:3:0","room_type":"elite","children":["map:4:0"]},'
        '{"position":"map:4:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    progress = Progress(acts=3, act=1, floor=0, position="map:0:0", room_type="ancient")
    active_plan = RoutePlan(
        "map:0:0",
        "straight",
        (
            Edge("map:0:0", "map:1:0"),
            Edge("map:1:0", "map:2:0"),
            Edge("map:2:0", "map:3:0"),
            Edge("map:3:0", "map:4:0"),
        ),
    )

    # Single destination with active plan: omitted.
    with_plan = json.loads(project_map(public_map, progress, active_plan).to_json())
    assert with_plan["plan"] == ["s1"]
    assert "branch_summaries" not in with_plan

    # Single destination with no plan: emitted (starts at map:1:0 Elite -> rest_before is False).
    without_plan = json.loads(project_map(public_map, progress, None).to_json())
    assert without_plan["branch_summaries"] == {
        "s1": {
            "monsters": [0, 0],
            "elites": [2, 2],
            "rests": [1, 1],
            "shops": [0, 0],
            "rest_before_first_elite": False,
            "next_rest": 2,
            "pre_boss_rest_only": False,
        }
    }

    # Special mid-stretch entry jumping over map:1:0 directly to map:2:0 (Rest -> Elite -> Boss):
    # only counts rooms from map:2:0 onward, so elites=[1,1] and rest_before_first_elite=True.
    flying = public_map.model_copy(update={"legal_destinations": ("map:2:0",)})
    flying_view = json.loads(project_map(flying, progress, None).to_json())
    assert flying_view["next"] == ["map:2:0"]
    assert flying_view["branch_summaries"] == {
        "map:2:0": {
            "monsters": [0, 0],
            "elites": [1, 1],
            "rests": [1, 1],
            "shops": [0, 0],
            "rest_before_first_elite": True,
            "next_rest": 1,
            "pre_boss_rest_only": False,
        }
    }

    # Verify Run Context preserves null rest_before_first_elite and omits MISSING branch_summaries.
    no_elite_map = PublicMap.model_validate_json(
        '{"bosses":[],"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"shop","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    obs = Observation.model_validate_json(RUN)
    assert isinstance(obs.state, RunState)
    obs = obs.model_copy(
        update={
            "map": no_elite_map,
            "state": obs.state.model_copy(update={"progress": progress}),
        }
    )
    context = Context(DecisionOwner.RUN)
    context.append_task(RunActInput(), obs)
    rendered_map = json.loads(context.model_input()[-1].text)["observation"]["map"]
    assert rendered_map["branch_summaries"] == {
        "s1": {
            "monsters": [0, 0],
            "elites": [0, 0],
            "rests": [0, 0],
            "shops": [1, 1],
            "rest_before_first_elite": None,
            "next_rest": None,
            "pre_boss_rest_only": None,
        }
    }

    planned_context = Context(DecisionOwner.RUN)
    planned_context.set_route_plan(
        RoutePlan("map:0:0", "shop", (Edge("map:0:0", "map:1:0"), Edge("map:1:0", "map:2:0")))
    )
    planned_context.append_task(RunActInput(), obs)
    planned_rendered = json.loads(planned_context.model_input()[-1].text)["observation"]["map"]
    assert "branch_summaries" not in planned_rendered


def test_unknown_event_pool_projection_sanitization_and_context_gating() -> None:
    from test_mod_client import RUN

    from sts2_harness.client.models import RunScreen, RunState
    from sts2_harness.context import RunActInput
    from sts2_harness.execution.reason_display import ReasonDisplaySanitizer

    raw_with_unknown = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"}],'
        '"unknown_event_pool":{'
        '"eligible_events":[{"name":"脑蛭","definition_id":"EVENT.BRAIN_LEECH"}],'
        '"forced_override":{"name":"战争史官雷皮","definition_id":"EVENT.WAR_HISTORIAN_REPY"}'
        '},"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"unknown","children":["map:2:0"],'
        '"odds":{"monster":0.1,"elite":0,"event":0.85,"shop":0.03,"treasure":0.02}},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    progress = Progress(acts=3, act=3, floor=34, position="map:0:0", room_type="ancient")

    # Fail closed by default unless the caller explicitly enables MAP-screen event-pool delivery.
    default_view = json.loads(project_map(raw_with_unknown, progress, None).to_json())
    assert "unknown_event_pool" not in default_view

    # Emitted when choosing destinations on MAP and at least one '?' room remains reachable.
    view = json.loads(
        project_map(raw_with_unknown, progress, None, allow_unknown_event_pool=True).to_json()
    )
    assert view["unknown_event_pool"] == {
        "eligible_events": [{"name": "脑蛭", "definition_id": "EVENT.BRAIN_LEECH"}],
        "forced_override": {
            "name": "战争史官雷皮",
            "definition_id": "EVENT.WAR_HISTORIAN_REPY",
        },
    }

    # Omit forced_override when absent or null on the wire, and normalize outer null.
    raw_without_override = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"}],'
        '"unknown_event_pool":{'
        '"eligible_events":[{"name":"脑蛭","definition_id":"EVENT.BRAIN_LEECH"}]'
        '},"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"unknown","children":["map:2:0"],'
        '"odds":{"monster":0.1,"elite":0,"event":0.85,"shop":0.03,"treasure":0.02}},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    view_without_override = json.loads(
        project_map(raw_without_override, progress, None, allow_unknown_event_pool=True).to_json()
    )
    assert "forced_override" not in view_without_override["unknown_event_pool"]

    raw_null_override = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"}],'
        '"unknown_event_pool":{'
        '"eligible_events":[{"name":"脑蛭","definition_id":"EVENT.BRAIN_LEECH"}],'
        '"forced_override":null'
        '},"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"unknown","children":["map:2:0"],'
        '"odds":{"monster":0.1,"elite":0,"event":0.85,"shop":0.03,"treasure":0.02}},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    view_null_override = json.loads(
        project_map(raw_null_override, progress, None, allow_unknown_event_pool=True).to_json()
    )
    assert "forced_override" not in view_null_override["unknown_event_pool"]

    raw_null_pool = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"}],'
        '"unknown_event_pool":null,"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"unknown","children":["map:2:0"],'
        '"odds":{"monster":0.1,"elite":0,"event":0.85,"shop":0.03,"treasure":0.02}},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    assert raw_null_pool.unknown_event_pool is MISSING
    assert "unknown_event_pool" not in json.loads(
        project_map(raw_null_pool, progress, None, allow_unknown_event_pool=True).to_json()
    )
    stripped_map = raw_with_unknown.without_unknown_event_pool()
    assert stripped_map.unknown_event_pool is MISSING
    assert "unknown_event_pool" not in json.loads(stripped_map.to_json())

    # Omitted when travel is blocked (legal_destinations is None or empty).
    blocked_none = raw_with_unknown.model_copy(update={"legal_destinations": None})
    assert "unknown_event_pool" not in json.loads(
        project_map(blocked_none, progress, None, allow_unknown_event_pool=True).to_json()
    )
    blocked_empty = raw_with_unknown.model_copy(update={"legal_destinations": ()})
    assert "unknown_event_pool" not in json.loads(
        project_map(blocked_empty, progress, None, allow_unknown_event_pool=True).to_json()
    )

    # Omitted when legal_destinations restricts travel to a branch with no '?'
    # even if a sibling '?' exists.
    sibling_inaccessible = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"}],'
        '"unknown_event_pool":{'
        '"eligible_events":[{"name":"脑蛭","definition_id":"EVENT.BRAIN_LEECH"}]'
        '},"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0","map:1:1"]},'
        '{"position":"map:1:0","room_type":"monster","children":["map:2:0"]},'
        '{"position":"map:1:1","room_type":"unknown","children":["map:2:0"],'
        '"odds":{"monster":0.1,"elite":0,"event":0.85,"shop":0.03,"treasure":0.02}},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    assert "unknown_event_pool" not in json.loads(
        project_map(sibling_inaccessible, progress, None, allow_unknown_event_pool=True).to_json()
    )

    # End-to-end Run Context gating: emitted on MAP, omitted on non-map screens
    # even when legal_destinations remains populated.
    base_obs = Observation.model_validate_json(RUN)
    assert isinstance(base_obs.state, RunState)
    map_obs = base_obs.model_copy(
        update={
            "map": raw_with_unknown,
            "state": base_obs.state.model_copy(
                update={"screen": RunScreen.MAP, "progress": progress}
            ),
        }
    )
    context = Context(DecisionOwner.RUN)
    context.append_task(RunActInput(), map_obs)
    rendered_map = json.loads(context.model_input()[-1].text)["observation"]["map"]
    assert rendered_map["unknown_event_pool"]["eligible_events"][0]["definition_id"] == (
        "EVENT.BRAIN_LEECH"
    )
    assert rendered_map["unknown_event_pool"]["forced_override"]["definition_id"] == (
        "EVENT.WAR_HISTORIAN_REPY"
    )

    from sts2_harness.client.models import MapData
    from sts2_harness.llm.messages import ToolCall
    from sts2_harness.results import QueryToolResult, ReadCompleted

    for non_map_screen in (RunScreen.SHOP, RunScreen.SELECTION, RunScreen.EVENT, RunScreen.REST):
        non_map_obs = map_obs.model_copy(
            update={
                "map": raw_with_unknown,
                "state": map_obs.state.model_copy(update={"screen": non_map_screen}),
            }
        )
        non_map_context = Context(DecisionOwner.RUN)
        non_map_context.append_task(RunActInput(), non_map_obs)
        rendered_non_map = json.loads(non_map_context.model_input()[-1].text)["observation"]["map"]
        assert "unknown_event_pool" not in rendered_non_map

        # Context.append_tool_result also strips unknown_event_pool from map inspect off MAP.
        non_map_context.append_tool_result(
            ToolCall(id="call-map", name="run_inspect", arguments="{}"),
            QueryToolResult(ReadCompleted(), non_map_obs, MapData(map=raw_with_unknown)),
        )
        rendered_inspect = json.loads(non_map_context.model_input()[-1].text)
        assert "unknown_event_pool" not in rendered_inspect["data"]["map"]

    # Combat and focused-deck contexts also strip unknown_event_pool from MapData inspect results.
    combat_obs = Observation.model_validate_json(COMBAT).model_copy(
        update={"map": raw_with_unknown}
    )
    combat_context = Context(DecisionOwner.COMBAT)
    combat_context.append_task(CombatActInput(), combat_obs)
    combat_context.append_tool_result(
        ToolCall(id="call-combat-map", name="combat_inspect", arguments="{}"),
        QueryToolResult(ReadCompleted(), combat_obs, MapData(map=raw_with_unknown)),
    )
    assert (
        "unknown_event_pool" not in json.loads(combat_context.model_input()[-1].text)["data"]["map"]
    )

    focused_deck_context = Context(DecisionOwner.RUN, focused_deck=True)
    focused_deck_context.append_task(RunActInput(), map_obs)
    focused_deck_context.append_tool_result(
        ToolCall(id="call-deck-map", name="run_inspect", arguments="{}"),
        QueryToolResult(ReadCompleted(), map_obs, MapData(map=raw_with_unknown)),
    )
    assert (
        "unknown_event_pool"
        not in json.loads(focused_deck_context.model_input()[-1].text)["data"]["map"]
    )

    # On RunScreen.MAP, non-focused Run inspect(area="map") retains unknown_event_pool only when
    # '?' is reachable from legal_destinations.
    context.append_tool_result(
        ToolCall(id="call-run-map", name="run_inspect", arguments="{}"),
        QueryToolResult(ReadCompleted(), map_obs, MapData(map=raw_with_unknown)),
    )
    assert (
        json.loads(context.model_input()[-1].text)["data"]["map"]["unknown_event_pool"][
            "eligible_events"
        ][0]["definition_id"]
        == "EVENT.BRAIN_LEECH"
    )
    for blocked_map in (blocked_none, blocked_empty, sibling_inaccessible):
        context.append_tool_result(
            ToolCall(id="call-run-map-blocked", name="run_inspect", arguments="{}"),
            QueryToolResult(ReadCompleted(), map_obs, MapData(map=blocked_map)),
        )
        assert "unknown_event_pool" not in json.loads(context.model_input()[-1].text)["data"]["map"]

    sanitizer = ReasonDisplaySanitizer()
    sanitizer.observe(map_obs)
    assert (
        sanitizer.sanitize(
            "Route to unknown room for EVENT.WAR_HISTORIAN_REPY and EVENT.BRAIN_LEECH"
        )
        == "Route to unknown room for 战争史官雷皮 and 脑蛭"
    )


def test_normal_combats_and_weak_combats_left_projection_and_run_context() -> None:
    from test_mod_client import RUN

    from sts2_harness.client.models import RunState
    from sts2_harness.context import RunActInput

    base_map = PublicMap.model_validate_json(
        '{"bosses":[],"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"monster","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    progress = Progress(acts=3, act=1, floor=0, position="map:0:0", room_type="ancient")

    # Absent when native counts are omitted, and partial omission behaves independently.
    unknown_view = json.loads(project_map(base_map, progress, None).to_json())
    assert "normal_combats_this_act" not in unknown_view
    assert "weak_combats_left" not in unknown_view

    only_normal = base_map.model_copy(
        update={"normal_combats_this_act": 2, "weak_encounters_in_act": None}
    )
    only_normal_view = json.loads(project_map(only_normal, progress, None).to_json())
    assert only_normal_view["normal_combats_this_act"] == 2
    assert "weak_combats_left" not in only_normal_view

    only_weak = base_map.model_copy(
        update={"normal_combats_this_act": None, "weak_encounters_in_act": 3}
    )
    only_weak_view = json.loads(project_map(only_weak, progress, None).to_json())
    assert "normal_combats_this_act" not in only_weak_view
    assert "weak_combats_left" not in only_weak_view

    # Flying mid-stretch entry skips earlier Monster nodes, and merging keeps [min, max] monsters.
    monster_stretch = PublicMap.model_validate_json(
        '{"bosses":[],"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"monster","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"restsite","children":["map:3:0"]},'
        '{"position":"map:3:0","room_type":"monster","children":["map:4:0"]},'
        '{"position":"map:4:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    full_stretch_view = json.loads(project_map(monster_stretch, progress, None).to_json())
    assert full_stretch_view["branch_summaries"]["s1"]["monsters"] == [2, 2]

    flying_skip = monster_stretch.model_copy(update={"legal_destinations": ("map:2:0",)})
    flying_skip_view = json.loads(project_map(flying_skip, progress, None).to_json())
    assert flying_skip_view["branch_summaries"]["map:2:0"]["monsters"] == [1, 1]

    # Fork at map:0:0 so stretch s2 starts at map:1:0 ([map:1:0, map:2:0, map:3:0]).
    # From position map:1:0 with legal_destinations (map:1:0, map:2:0), both destinations
    # map to entry key "s2", exercising the same-entry merge branch ([1, 2]).
    forked_stretch = PublicMap.model_validate_json(
        '{"bosses":[],"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0","map:1:1"]},'
        '{"position":"map:1:0","room_type":"monster","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"restsite","children":["map:3:0"]},'
        '{"position":"map:3:0","room_type":"monster","children":["map:4:0"]},'
        '{"position":"map:1:1","room_type":"shop","children":["map:4:0"]},'
        '{"position":"map:4:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0","map:2:0"]}'
    )
    merged_progress = Progress(acts=3, act=1, floor=1, position="map:1:0", room_type="monster")
    merged_view = json.loads(project_map(forked_stretch, merged_progress, None).to_json())
    assert set(merged_view["branch_summaries"]) == {"s2"}
    assert merged_view["branch_summaries"]["s2"]["monsters"] == [1, 2]

    # Act 1 start (0/3 -> 3 left), partial (2/3 -> 1 left), and exhausted past pool (5/3 -> 0 left).
    for normal_count, weak_total, expected_left in (
        (0, 3, 3),
        (2, 3, 1),
        (5, 3, 0),
        (0, 2, 2),
        (2, 2, 0),
    ):
        updated = base_map.model_copy(
            update={
                "normal_combats_this_act": normal_count,
                "weak_encounters_in_act": weak_total,
            }
        )
        view = json.loads(project_map(updated, progress, None).to_json())
        assert view["normal_combats_this_act"] == normal_count
        assert view["weak_combats_left"] == expected_left

    # End-to-end Run Context preserves 0 values and keeps Deck progress untouched.
    exhausted_map = base_map.model_copy(
        update={"normal_combats_this_act": 3, "weak_encounters_in_act": 3}
    )
    obs = Observation.model_validate_json(RUN)
    assert isinstance(obs.state, RunState)
    obs = obs.model_copy(
        update={
            "map": exhausted_map,
            "state": obs.state.model_copy(update={"progress": progress}),
        }
    )
    run_context = Context(DecisionOwner.RUN)
    run_context.append_task(RunActInput(), obs)
    rendered_run = json.loads(run_context.model_input()[-1].text)["observation"]
    assert rendered_run["map"]["normal_combats_this_act"] == 3
    assert rendered_run["map"]["weak_combats_left"] == 0
    assert rendered_run["map"]["branch_summaries"]["s1"]["monsters"] == [1, 1]

    deck_context = Context(DecisionOwner.RUN, focused_deck=True)
    deck_context.append_task(RunActInput(), obs)
    rendered_deck = json.loads(deck_context.model_input()[-1].text)["observation"]
    assert "map" not in rendered_deck
    assert "normal_combats_this_act" not in rendered_deck["progress"]
    assert "weak_combats_left" not in rendered_deck["progress"]
