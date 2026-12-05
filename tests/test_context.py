import json
from collections.abc import Iterator

import pytest
from pydantic import JsonValue
from test_mod_client import COMBAT, RUN

from sts2_harness import context as context_module
from sts2_harness.client.models import (
    CardEntry,
    CombatState,
    DecisionOwner,
    MechanismKind,
    MechanismView,
    Observation,
    RelicStatus,
    ResourceCosts,
    RunState,
    TargetPreview,
)
from sts2_harness.context import CombatActInput, Context, QueryToolResult, ReadCompleted
from sts2_harness.context.models import RunActInput
from sts2_harness.llm.messages import AssistantMessage, ResponsesReply, ToolCall
from sts2_harness.note_values import NotesView


def test_changed_hand_is_complete_and_original_history_stays_unchanged() -> None:
    observation = Observation.model_validate_json(COMBAT)
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), observation)
    original = context.model_input()[0].text
    initial = json.loads(original)["observation"]
    assert [row["ref"] for row in initial["hand"]] == ["c2", "c1"]
    assert initial["enemies"][0]["intents"][1]["hits"] == 2
    assert initial["hand"][1]["cost"]["energy"] == "X"
    assert "stars" not in initial["hand"][1]["cost"]
    assert initial["hand"][0]["text"] == "造成3点伤害。"
    assert initial["player"]["empty_potion_slot_count"] == 1
    assert not {"gold", "potion_slot_count"} & initial["player"].keys()
    card = observation.objects["c1"]
    assert isinstance(card, CardEntry)
    changed = observation.model_copy(
        update={
            "objects": {
                **observation.objects,
                "c1": card.model_copy(update={"cost": ResourceCosts(energy=0)}),
            }
        }
    )
    context.append_tool_result(
        ToolCall("inspect", "combat_inspect", "{}"), QueryToolResult(ReadCompleted(), changed)
    )
    update = json.loads(context.model_input()[-1].text)["observation"]
    assert [row["ref"] for row in update["hand"]] == ["c2", "c1"]
    assert update["hand"][1]["cost"]["energy"] == 0
    assert "defs" not in update
    assert "enemies" not in update
    assert context.model_input()[0].text == original


def test_combat_reports_a_full_potion_belt_and_the_slot_freed_after_use() -> None:
    full = json.loads(COMBAT)
    full["state"]["player"]["empty_potion_slot_count"] = 0
    full["state"]["potions"] = ["p1"]
    full["objects"]["p1"] = {
        "kind": "potion",
        "definition_id": "POTION.BLOCK_POTION",
        "name": "Block Potion",
        "usable": True,
        "needs_target": False,
        "target_type": None,
        "usage": None,
    }
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(full)))
    initial = json.loads(context.model_input()[-1].text)["observation"]
    assert initial["player"]["empty_potion_slot_count"] == 0

    after_use = Observation.model_validate_json(COMBAT)
    context.append_tool_result(
        ToolCall("inspect", "combat_inspect", "{}"), QueryToolResult(ReadCompleted(), after_use)
    )
    update = json.loads(context.model_input()[-1].text)["observation"]
    assert update["potions"] == []
    assert update["player"]["empty_potion_slot_count"] == 1


def test_pile_membership_aggregates_without_order_or_instance_refs() -> None:
    observation = Observation.model_validate_json(COMBAT)
    state = observation.state
    assert isinstance(state, CombatState)
    card = observation.objects["c1"]
    observation = observation.model_copy(
        update={
            "state": state.model_copy(
                update={
                    "piles": state.piles.model_copy(
                        update={
                            "hand": (),
                            "draw": ("c1", "c2"),
                        }
                    )
                }
            ),
            "descriptions": {"c1": "造成3点伤害。", "c2": "造成3点伤害。"},
            "objects": {"c1": card, "c2": card},
            "modifier_descriptions": {},
        }
    )
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), observation)
    state = json.loads(context.model_input()[0].text)["observation"]
    assert len(state["draw"]) == 1
    assert state["draw"][0]["id"] == "CARD.ONE"
    assert state["draw"][0]["n"] == 2
    assert "ref" not in state["draw"][0]


def test_combat_projects_move_id_changes_with_identical_public_intents() -> None:
    payload = json.loads(COMBAT)
    enemy = payload["state"]["enemies"][0]
    enemy["next_move_id"] = "JAB_MOVE"
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(payload)))
    first = json.loads(context.model_input()[-1].text)["observation"]["enemies"][0]

    enemy["next_move_id"] = "JAB_MOVE_2"
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(payload)))
    second = json.loads(context.model_input()[-1].text)["observation"]["enemies"][0]

    assert first["next_move_id"] == "JAB_MOVE"
    assert second["next_move_id"] == "JAB_MOVE_2"
    assert first["intents"] == second["intents"]


def test_compaction_restores_defs_sections_and_opening_notes() -> None:
    observation = Observation.model_validate_json(COMBAT)
    context = Context(DecisionOwner.COMBAT)
    context.begin_group(observation, NotesView(other="ENGINE test"))
    context.append_task(CombatActInput(NotesView(other="ENGINE test")), observation)
    context.finish_group()
    candidate = context.compaction_candidate()
    context.validate_compaction(candidate)
    context.install_compaction(candidate)
    context.begin_group(observation, NotesView(other="ENGINE test"))
    context.append_reply(
        AssistantMessage(
            ResponsesReply.from_json(
                '[{"type":"function_call","id":"fc","call_id":"read",'
                '"name":"combat_inspect","arguments":"{}"}]'
            )
        )
    )
    context.append_tool_result(
        ToolCall("read", "combat_inspect", "{}"), QueryToolResult(ReadCompleted(), observation)
    )
    context.finish_group()
    context.install_compaction(context.compaction_candidate())
    baseline = json.loads(context.model_input()[0].text)["context_baseline"]
    assert baseline["observation"]["baseline"] is True
    assert baseline["observation"]["defs"][0]["id"] == "CARD.ONE"
    assert baseline["opening_notes"]["other"] == "ENGINE test"
    assert baseline["observation"]["hand"][0]["ref"] == "c2"


def test_role_boundary_hides_combat_menu_and_aggregates_native_deck_text() -> None:
    observation = Observation.model_validate_json(COMBAT)
    context = Context(DecisionOwner.RUN)
    context.append_task(RunActInput(), observation)
    state = json.loads(context.model_input()[0].text)["observation"]
    assert "hand" not in state
    assert "actions" not in state["choice"]
    assert state["deck"][0]["id"] == "CARD.ONE"
    assert "text" not in state["deck"][0]
    assert not any(row["id"].startswith("CARD.") for row in state.get("defs", []))
    assert "ref" not in state["deck"][0]
    context.append_task(RunActInput(), Observation.model_validate_json(RUN))
    update = json.loads(context.model_input()[-1].text)["observation"]
    assert update["deck"] == []
    assert update["choice"]["actions"][0]["ref"] == "travel"


def test_automatic_upgrade_previews_remain_beside_candidates_and_update() -> None:
    observation = Observation.model_validate_json(COMBAT)
    combat_state = observation.state
    assert isinstance(combat_state, CombatState)
    run = Observation.model_validate_json(RUN)
    assert isinstance(run.state, RunState)
    for role, state, task in (
        (DecisionOwner.COMBAT, combat_state, CombatActInput()),
        (
            DecisionOwner.RUN,
            run.state.model_copy(update={"selection": combat_state.selection}),
            RunActInput(),
        ),
    ):
        current = observation.model_copy(
            update={
                "state": state,
                "location": observation.location.model_copy(update={"owner": role}),
            }
        )
        context = Context(role)
        context.append_task(task, current)
        initial = json.loads(context.model_input()[-1].text)["observation"]
        candidates = (
            initial["hand"]
            if role is DecisionOwner.COMBAT
            else initial["choice"]["selection"]["candidates"]
        )
        assert candidates[1]["upgrade"] == {"status": "available", "text": "造成3点伤害。"}
        assert candidates[0]["upgrade"] == {"status": "not_upgradable"}

        changed = current.model_copy(update={"upgrades": {}})
        context.append_task(task, changed)
        update = json.loads(context.model_input()[-1].text)["observation"]
        updated = (
            update["hand"]
            if role is DecisionOwner.COMBAT
            else update["choice"]["selection"]["candidates"]
        )
        assert all("upgrade" not in row for row in updated)


def test_history_use_names_its_base_definition_scope_across_upgrade_rows() -> None:
    observation = Observation.model_validate_json(COMBAT)
    original = observation.objects["c1"]
    assert isinstance(original, CardEntry)
    state = observation.state
    assert isinstance(state, CombatState)
    observation = observation.model_copy(
        update={
            "state": state.model_copy(update={"deck": ("c1", "c2")}),
            "objects": {
                **observation.objects,
                "c2": original.model_copy(update={"upgrades": 1}),
            },
        }
    )
    context = Context(DecisionOwner.RUN)
    context.set_deck_stats({"observed_plays": 3}, {"CARD.ONE": 3})
    context.append_task(RunActInput(), observation)
    deck = json.loads(context.model_input()[-1].text)["observation"]["deck"]
    assert {row["id"] for row in deck} == {"CARD.ONE", "CARD.ONE+1"}
    assert all(row["use"] == {"observed_plays": 3} for row in deck)


def test_owned_deck_upgrades_group_copies_and_target_previews_keep_only_changes() -> None:
    observation = Observation.model_validate_json(COMBAT)
    state = observation.state
    card = observation.objects["c1"]
    assert isinstance(state, CombatState) and isinstance(card, CardEntry)
    observation = observation.model_copy(
        update={
            "state": state.model_copy(update={"deck": ("c1", "copy")}),
            "objects": {
                **observation.objects,
                "copy": card,
                "c1": card.model_copy(
                    update={
                        "previews": (
                            TargetPreview(target="same", text="Deal 3 damage."),
                            TargetPreview(target="different", text="Deal 9 damage."),
                        ),
                    }
                ),
            },
            "descriptions": {
                **observation.descriptions,
                "c1": "Deal 3 damage.",
                "copy": "Deal 3 damage.",
            },
            "modifier_descriptions": {
                **observation.modifier_descriptions,
                "copy": observation.modifier_descriptions["c1"],
            },
            "upgrades": {**observation.upgrades, "copy": observation.upgrades["c1"]},
        }
    )
    run = Context(DecisionOwner.RUN)
    run.append_task(RunActInput(), observation)
    deck = json.loads(run.model_input()[-1].text)["observation"]["deck"]
    assert len(deck) == 1 and deck[0]["n"] == 2
    assert deck[0]["upgrade"] == {"status": "available", "text": "造成3点伤害。"}
    combat = Context(DecisionOwner.COMBAT)
    combat.append_task(CombatActInput(), observation)
    hand = json.loads(combat.model_input()[-1].text)["observation"]["hand"]
    assert hand[1]["previews"] == [{"target": {"ref": "different"}, "text": "Deal 9 damage."}]
    changed = observation.model_copy(
        update={
            "objects": {
                **observation.objects,
                "c1": card.model_copy(
                    update={
                        "previews": (
                            TargetPreview(target="same", text=observation.descriptions["c1"] or ""),
                        ),
                    }
                ),
            }
        }
    )
    combat.append_task(CombatActInput(), changed)
    hand = json.loads(combat.model_input()[-1].text)["observation"]["hand"]
    assert "previews" not in hand[1]


def test_mechanisms_are_once_delivered_without_owners_and_restore_after_compaction() -> None:
    observation = Observation.model_validate_json(COMBAT)
    mechanism = MechanismView(
        kind=MechanismKind.POWER,
        definition_id="POWER.ONE",
        name="Power",
        owner="c1",
        text="Native rule",
    )
    observation = observation.model_copy(
        update={
            "mechanisms": (
                mechanism,
                mechanism.model_copy(update={"owner": "c2"}),
            )
        }
    )
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), observation)
    first = json.loads(context.model_input()[-1].text)["observation"]
    assert first["mechanisms"] == [
        {
            "kind": "power",
            "definition_id": "POWER.ONE",
            "name": "Power",
            "text": "Native rule",
        }
    ]
    assert "deck" not in first
    context.begin_group(observation, NotesView(other=""))
    state = observation.state
    assert isinstance(state, CombatState)
    changed = observation.model_copy(
        update={
            "state": state.model_copy(update={"turn": 2}),
            "mechanisms": (mechanism.model_copy(update={"owner": "c2"}),),
        }
    )
    context.append_task(CombatActInput(), changed)
    assert "mechanisms" not in json.loads(context.model_input()[-1].text)["observation"]
    context.finish_group()
    context.install_compaction(context.compaction_candidate())
    baseline = json.loads(context.model_input()[0].text)["context_baseline"]["observation"]
    assert baseline["mechanisms"] == first["mechanisms"]
    changed = changed.model_copy(
        update={"mechanisms": (mechanism.model_copy(update={"text": "Changed native rule"}),)}
    )
    context.append_task(CombatActInput(), changed)
    update = json.loads(context.model_input()[-1].text)["observation"]
    assert update["mechanisms"][0]["text"] == "Changed native rule"


def test_combat_delivers_native_enemy_rule_text_verbatim() -> None:
    observation = Observation.model_validate_json(COMBAT)
    mechanism = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="MONSTER.LAGAVULIN_MATRIARCH",
        name="樂加維林族母",
        text=(
            "First move: SLEEP_MOVE\n"
            "沉睡 (POWER.ASLEEP_POWER) · After damage resolves: attempt to stun the holder\n"
            "沉睡 (POWER.ASLEEP_POWER) · After side turn ends: attempt to subtract one stack"
        ),
    )
    context = Context(DecisionOwner.COMBAT)
    context.append_task(
        CombatActInput(), observation.model_copy(update={"mechanisms": (mechanism,)})
    )
    delivered = json.loads(context.model_input()[-1].text)["observation"]["mechanisms"]
    assert delivered == [json.loads(mechanism.to_json())]


def test_current_unknown_values_override_known_card_text_and_cost() -> None:
    observation = Observation.model_validate_json(COMBAT)
    card = observation.objects["c1"]
    assert isinstance(card, CardEntry)
    context = Context(DecisionOwner.COMBAT)
    known = observation.model_copy(
        update={"descriptions": {"c1": "Known current effect", "c2": "Known current effect"}}
    )
    context.append_task(CombatActInput(), known)
    unknown = known.model_copy(
        update={
            "objects": {
                **known.objects,
                "c1": card.model_copy(update={"cost": ResourceCosts(energy=None)}),
            },
            "descriptions": {"c1": None},
        }
    )
    context.append_task(CombatActInput(), unknown)
    row = json.loads(context.model_input()[-1].text)["observation"]["hand"][1]
    assert row["text"] is None
    assert row["cost"]["energy"] is None


def test_nonhand_piles_preserve_current_cost_and_effect_differences() -> None:
    observation = Observation.model_validate_json(COMBAT)
    assert isinstance(observation.state, CombatState)
    original = observation.objects["c1"]
    assert isinstance(original, CardEntry)
    observation = observation.model_copy(
        update={
            "state": observation.state.model_copy(
                update={
                    "piles": observation.state.piles.model_copy(
                        update={
                            "hand": (),
                            "draw": (),
                            "discard": ("c1", "c2", "c3"),
                        }
                    ),
                }
            ),
            "objects": {
                "c1": original.model_copy(update={"cost": ResourceCosts(energy=1)}),
                "c2": original.model_copy(update={"cost": ResourceCosts(energy=0)}),
                "c3": original.model_copy(update={"cost": ResourceCosts(energy=0)}),
            },
            "descriptions": {
                "c1": "Deal 8 damage.",
                "c2": "Deal 16 damage.",
                "c3": "Deal 16 damage.",
            },
            "modifier_descriptions": {},
        }
    )
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), observation)
    projected = json.loads(context.model_input()[-1].text)["observation"]
    assert len(projected["discard"]) == 2
    changed = next(row for row in projected["discard"] if row["n"] == 2)
    assert changed["cost"]["energy"] == 0
    assert changed["text"] == "Deal 16 damage."
    assert all("ref" not in row for row in projected["discard"])


def test_compaction_restores_rule_that_reappeared_after_an_absent_baseline() -> None:
    observation = Observation.model_validate_json(COMBAT)
    mechanism = MechanismView(
        kind=MechanismKind.POWER,
        definition_id="POWER.ONE",
        name="Power",
        owner="c1",
        text="Native recurring rule",
    )
    visible = observation.model_copy(update={"mechanisms": (mechanism,)})
    absent = observation.model_copy(update={"mechanisms": ()})
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), visible)
    context.append_task(CombatActInput(), absent)
    context.begin_group(absent, NotesView())
    context.append_task(CombatActInput(), visible)
    assert "mechanisms" not in json.loads(context.model_input()[-1].text)["observation"]
    candidate = context.compaction_candidate()
    context.validate_compaction(candidate)
    context.install_compaction(candidate)
    baseline = json.loads(context.model_input()[0].text)["context_baseline"]["observation"]
    assert baseline["mechanisms"][0]["text"] == "Native recurring rule"


class _ReversedSet(set[str]):
    def __iter__(self) -> Iterator[str]:
        ordered: list[str] = sorted(set[str].copy(self), reverse=True)
        return iter(ordered)


def test_compaction_baseline_definition_order_does_not_follow_set_iteration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observation = Observation.model_validate_json(COMBAT)
    card = observation.objects["c2"]
    assert isinstance(card, CardEntry)
    observation = observation.model_copy(
        update={
            "objects": {
                **observation.objects,
                "c2": card.model_copy(update={"definition_id": "CARD.TWO"}),
            }
        }
    )
    original = context_module.definition_references

    def reversed_references(value: JsonValue) -> set[str]:
        return _ReversedSet(original(value))

    monkeypatch.setattr(context_module, "definition_references", reversed_references)
    context = Context(DecisionOwner.COMBAT)
    context.begin_group(observation, NotesView())
    context.append_task(CombatActInput(), observation)
    context.finish_group()
    group = context._last_group  # pyright: ignore[reportPrivateUsage]
    assert group is not None
    # Only the retained message supplies these definitions to the compaction baseline.
    group.observation["defs"] = []
    _, baseline = context.compaction_input()
    definitions = json.loads(baseline.text)["context_baseline"]["observation"]["defs"]
    assert [row["id"] for row in definitions] == ["CARD.ONE", "CARD.TWO", "ENEMY.ONE"]


def test_precombat_boss_and_elite_mechanisms_route_by_role_and_remaining_bosses() -> None:
    from sts2_harness.client.models import NamedDefinition, PublicMap
    from sts2_harness.deck import card_rewards, deck_context, deck_observation
    from sts2_harness.prompts import PackagedPrompts
    from sts2_harness.run import run_observation

    base = Observation.model_validate_json(RUN)
    assert isinstance(base.state, RunState)
    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"},'
        '{"name":"实验体","definition_id":"ENCOUNTER.TEST_SUBJECT_BOSS"}],'
        '"elite_pool":[{"name":"骑士","definition_id":"ENCOUNTER.KNIGHTS_ELITE"}],'
        '"nodes":[{"position":"map:0:0","room_type":"monster","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    boss_first = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="ENCOUNTER.QUEEN_BOSS",
        name="女王",
        text="Monsters: 1× 女王 (MONSTER.QUEEN, 419 HP)",
        owner="act",
    )
    boss_second = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="ENCOUNTER.TEST_SUBJECT_BOSS",
        name="实验体",
        text="Monsters: 1× 实验体 (MONSTER.TEST_SUBJECT, 211 HP)",
        owner="act",
    )
    elite_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="ENCOUNTER.KNIGHTS_ELITE",
        name="骑士",
        text="Monsters: 1× 连枷骑士 (MONSTER.FLAIL_KNIGHT, 108 HP)",
        owner="act",
    )
    active = base.model_copy(
        update={
            "map": public_map,
            "state": base.state.model_copy(
                update={
                    "progress": base.state.progress.model_copy(
                        update={"position": "map:0:0", "room_type": "monster", "bosses_left": 2}
                    )
                }
            ),
            "mechanisms": (*base.mechanisms, boss_first, boss_second, elite_rule),
        }
    )

    # Run receives both upcoming Boss rules and the act's candidate Elite rules once per act.
    run_ctx = Context(DecisionOwner.RUN)
    run_ctx.append_task(RunActInput(), run_observation(active))
    run_payload = json.loads(run_ctx.model_input()[-1].text)["observation"]
    run_mech_ids = [row["definition_id"] for row in run_payload["mechanisms"]]
    assert "ENCOUNTER.QUEEN_BOSS" in run_mech_ids
    assert "ENCOUNTER.TEST_SUBJECT_BOSS" in run_mech_ids
    assert "ENCOUNTER.KNIGHTS_ELITE" in run_mech_ids
    assert run_payload["map"]["elite_pool"] == [
        {"name": "骑士", "definition_id": "ENCOUNTER.KNIGHTS_ELITE"}
    ]

    # Deck receives remaining Bosses in progress.boss and Boss rules, excluding Elite pool rules.
    offers, _ = card_rewards(active)
    deck_view = deck_observation(active, offers)
    deck_ctx = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    deck_ctx.append_task(RunActInput(), deck_view)
    deck_payload = json.loads(deck_ctx.model_input()[-1].text)["observation"]
    assert deck_payload["progress"]["boss"] == [
        {"name": "女王", "definition_id": "ENCOUNTER.QUEEN_BOSS"},
        {"name": "实验体", "definition_id": "ENCOUNTER.TEST_SUBJECT_BOSS"},
    ]
    deck_mech_ids = [row["definition_id"] for row in deck_payload.get("mechanisms", [])]
    assert "ENCOUNTER.QUEEN_BOSS" in deck_mech_ids
    assert "ENCOUNTER.TEST_SUBJECT_BOSS" in deck_mech_ids
    assert "ENCOUNTER.KNIGHTS_ELITE" not in deck_mech_ids

    # When only the second Boss remains, Deck keeps only the remaining Boss.
    one_left = active.model_copy(
        update={
            "state": active.state.model_copy(
                update={"progress": active.state.progress.model_copy(update={"bosses_left": 1})}
            )
        }
    )
    one_left_view = deck_observation(one_left, offers)
    one_left_ctx = deck_context(PackagedPrompts(), (), one_left_view, minimal=False)
    one_left_ctx.append_task(RunActInput(), one_left_view)
    one_left_payload = json.loads(one_left_ctx.model_input()[-1].text)["observation"]
    assert one_left_payload["progress"]["boss"] == [
        {"name": "实验体", "definition_id": "ENCOUNTER.TEST_SUBJECT_BOSS"}
    ]
    assert [
        row["definition_id"]
        for row in one_left_payload.get("mechanisms", [])
        if str(row.get("definition_id", "")).startswith("ENCOUNTER.")
    ] == ["ENCOUNTER.TEST_SUBJECT_BOSS"]

    # Post-Boss rewards omit defeated Bosses from Deck, and Combat ignores act-scoped Run rules.
    post_boss = active.model_copy(
        update={
            "map": public_map.model_copy(
                update={
                    "bosses": (NamedDefinition(name="女王", definition_id="ENCOUNTER.QUEEN_BOSS"),),
                    "legal_destinations": (),
                }
            ),
            "state": active.state.model_copy(
                update={
                    "progress": active.state.progress.model_copy(
                        update={"position": "map:1:0", "room_type": "boss", "bosses_left": 0}
                    )
                }
            ),
        }
    )
    post_view = deck_observation(post_boss, offers)
    post_ctx = deck_context(PackagedPrompts(), (), post_view, minimal=False)
    post_ctx.append_task(RunActInput(), post_view)
    post_payload = json.loads(post_ctx.model_input()[-1].text)["observation"]
    assert "boss" not in post_payload["progress"]
    assert not any(
        str(row.get("definition_id", "")).startswith("ENCOUNTER.")
        for row in post_payload.get("mechanisms", [])
    )

    combat_ctx = Context(DecisionOwner.COMBAT)
    combat_ctx.append_task(CombatActInput(), active)
    combat_payload = json.loads(combat_ctx.model_input()[-1].text)["observation"]
    assert not any(
        str(row.get("definition_id", "")).startswith("ENCOUNTER.")
        for row in combat_payload.get("mechanisms", [])
    )


def test_act_event_item_and_power_native_mechanisms_route_cleanly_across_roles() -> None:
    from sts2_harness.client.models import (
        Action,
        EventEntry,
        EventState,
        ObjectKind,
        Offer,
        OfferEntry,
        OfferKind,
        PublicMap,
        RelicEntry,
        RunScreen,
    )
    from sts2_harness.deck import card_rewards, deck_context, deck_observation
    from sts2_harness.prompts import PackagedPrompts
    from sts2_harness.run import run_observation

    base = Observation.model_validate_json(RUN)
    assert isinstance(base.state, RunState)
    combat_base = Observation.model_validate_json(COMBAT)
    deck_card = combat_base.objects["c1"]
    reward_card = combat_base.objects["c2"]
    assert isinstance(deck_card, CardEntry) and isinstance(reward_card, CardEntry)

    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"}],'
        '"elite_pool":[],"nodes":[{"position":"map:0:0","room_type":"event","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"boss","children":[]}],'
        '"legal_destinations":[]}'
    )
    act_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="ACT.OVERGROWTH",
        name="繁茂之地",
        text=(
            "Entering the next act's opening Ancient room after defeating this act's boss(es) "
            "heals floor(0.8 × missing HP)."
        ),
        owner="act",
    )
    event_rule_page1 = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="EVENT.FIELD_OF_MAN_SIZED_HOLES",
        name="人形孔洞之野",
        text=(
            "Option [钻入]: select 1 removable card(s) from deck to remove, "
            "then unconditionally add 1 常态 (CARD.NORMALITY) to deck"
        ),
        owner="ev1",
    )
    relic_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="RELIC.JUZU_BRACELET",
        name="数珠手链",
        text="Unknown (?) map nodes exclude room types: Monster, Elite.",
        owner="r1",
    )
    deck_card_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="CARD.ONE",
        name="打击",
        text=(
            "Resolves attack damage first, "
            "then selects from discard pile to move on top of draw pile."
        ),
        owner="c_deck",
    )
    reward_card_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="CARD.BURNING_PACT",
        name="燃烧契约",
        text=(
            "Selects card(s) in hand to exhaust first "
            "(auto-selects when only 1 other card is in hand); "
            "draws cards only if a card was selected and exhausted."
        ),
        owner="c_offer",
    )
    reward_power_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="POWER.DARK_EMBRACE_POWER",
        name="黑暗之拥",
        text=(
            "Exhaust draw timing: when an owned card is exhausted without Ethereal, "
            "holder immediately draws this power's current stacks card(s)"
        ),
        owner="c_offer",
    )

    event_obs = base.model_copy(
        update={
            "map": public_map,
            "state": base.state.model_copy(
                update={
                    "screen": RunScreen.EVENT,
                    "deck": ("c_deck",),
                    "relics": ("r1",),
                    "event": EventState(
                        ref="ev1",
                        name="人形孔洞之野",
                        ancient=False,
                        definition_id="EVENT.FIELD_OF_MAN_SIZED_HOLES",
                    ),
                }
            ),
            "objects": {
                **base.objects,
                "ev1": EventEntry(
                    kind=ObjectKind.EVENT,
                    name="人形孔洞之野",
                    ancient=False,
                    definition_id="EVENT.FIELD_OF_MAN_SIZED_HOLES",
                ),
                "r1": RelicEntry(
                    kind=ObjectKind.RELIC,
                    definition_id="RELIC.JUZU_BRACELET",
                    name="数珠手链",
                    status=RelicStatus.NORMAL,
                    is_used_up=False,
                    is_melted=False,
                    stack_count=1,
                ),
                "c_deck": deck_card,
            },
            "descriptions": {
                **base.descriptions,
                "ev1": "事件描述",
                "r1": "未知房间不再遇到怪物。",
                "c_deck": "造成6点伤害。",
            },
            "modifier_descriptions": {"c_deck": combat_base.modifier_descriptions["c1"]},
            "upgrades": {"c_deck": combat_base.upgrades["c1"]},
            "mechanisms": (act_rule, event_rule_page1, relic_rule, deck_card_rule),
        }
    )

    # Run receives act-transition, event-option, owned relic, and owned card rules once,
    # and re-delivers event rules when follow-up event options change rule text.
    run_ctx = Context(DecisionOwner.RUN)
    run_ctx.append_task(RunActInput(), run_observation(event_obs))
    run_mechs = json.loads(run_ctx.model_input()[-1].text)["observation"]["mechanisms"]
    assert {row["definition_id"] for row in run_mechs} == {
        "ACT.OVERGROWTH",
        "EVENT.FIELD_OF_MAN_SIZED_HOLES",
        "RELIC.JUZU_BRACELET",
        "CARD.ONE",
    }
    event_rule_page2 = event_rule_page1.model_copy(
        update={"text": "Option [深入]: lose 5 Max HP, then obtain 1 relic directly"}
    )
    event_page2_obs = event_obs.model_copy(
        update={"mechanisms": (act_rule, event_rule_page2, relic_rule, deck_card_rule)}
    )
    run_ctx.append_task(RunActInput(), run_observation(event_page2_obs))
    page2_mechs = json.loads(run_ctx.model_input()[-1].text)["observation"]["mechanisms"]
    assert [row["definition_id"] for row in page2_mechs] == ["EVENT.FIELD_OF_MAN_SIZED_HOLES"]
    assert page2_mechs[0]["text"] == event_rule_page2.text

    # On a card-reward screen, Deck receives owned + offered card/relic/power rules
    # and excludes act/event rules, while Run hides unowned card-reward rules until taken.
    reward_obs = event_obs.model_copy(
        update={
            "state": event_obs.state.model_copy(
                update={
                    "screen": RunScreen.REWARDS,
                    "event": None,
                    "offers": (
                        Offer(
                            ref="offer_card",
                            kind=OfferKind.CARD,
                            contents=("c_offer",),
                            actions=("act_offer",),
                            requires_selection=True,
                        ),
                    ),
                    "actions": (
                        Action(
                            ref="act_offer",
                            label="卡牌奖励",
                            enabled=True,
                            subject="offer_card",
                        ),
                    ),
                }
            ),
            "objects": {
                **event_obs.objects,
                "offer_card": OfferEntry(kind=ObjectKind.OFFER, name="卡牌奖励"),
                "c_offer": reward_card.model_copy(update={"definition_id": "CARD.BURNING_PACT"}),
            },
            "descriptions": {
                **event_obs.descriptions,
                "offer_card": "卡牌奖励",
                "c_offer": "消耗1张牌，抽2张牌。",
            },
            "modifier_descriptions": {
                **event_obs.modifier_descriptions,
                "c_offer": combat_base.modifier_descriptions["c1"],
            },
            "upgrades": {
                **event_obs.upgrades,
                "c_offer": combat_base.upgrades["c2"],
            },
            "mechanisms": (
                act_rule,
                event_rule_page1,
                relic_rule,
                deck_card_rule,
                reward_card_rule,
                reward_power_rule,
            ),
        }
    )
    offers, _ = card_rewards(reward_obs)
    deck_view = deck_observation(reward_obs, offers)
    deck_ctx = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    deck_ctx.append_task(RunActInput(), deck_view)
    deck_mechs = json.loads(deck_ctx.model_input()[-1].text)["observation"]["mechanisms"]
    assert {row["definition_id"] for row in deck_mechs} == {
        "RELIC.JUZU_BRACELET",
        "CARD.ONE",
        "CARD.BURNING_PACT",
        "POWER.DARK_EMBRACE_POWER",
    }

    run_reward_ctx = Context(DecisionOwner.RUN)
    run_reward_ctx.append_task(RunActInput(), run_observation(reward_obs))
    run_reward_obs = json.loads(run_reward_ctx.model_input()[-1].text)["observation"]
    run_reward_mechs = run_reward_obs["mechanisms"]
    assert "CARD.BURNING_PACT" not in {row["definition_id"] for row in run_reward_mechs}
    assert "POWER.DARK_EMBRACE_POWER" not in {row["definition_id"] for row in run_reward_mechs}
    assert "ACT.OVERGROWTH" in {row["definition_id"] for row in run_reward_mechs}

    # Combat excludes act-scoped and event-scoped mechanisms on foreign Run observations
    # while delivering owned card/relic rules, and delivers player power rules in Combat.
    combat_on_event = Context(DecisionOwner.COMBAT)
    combat_on_event.append_task(CombatActInput(), event_obs)
    foreign_mechs = json.loads(combat_on_event.model_input()[-1].text)["observation"]["mechanisms"]
    assert {row["definition_id"] for row in foreign_mechs} == {
        "RELIC.JUZU_BRACELET",
        "CARD.ONE",
    }

    combat_obs = combat_base.model_copy(
        update={
            "mechanisms": (
                act_rule,
                MechanismView(
                    kind=MechanismKind.OTHER,
                    definition_id="CARD.ONE",
                    name="打击",
                    text=deck_card_rule.text,
                    owner="c1",
                ),
                MechanismView(
                    kind=MechanismKind.OTHER,
                    definition_id="CARD.ONE",
                    name="打击+",
                    text=deck_card_rule.text,
                    owner="c2",
                ),
                MechanismView(
                    kind=MechanismKind.OTHER,
                    definition_id="POWER.DARK_EMBRACE_POWER",
                    name="黑暗之拥",
                    text=reward_power_rule.text,
                    owner="player",
                ),
            )
        }
    )
    combat_ctx2 = Context(DecisionOwner.COMBAT)
    combat_ctx2.append_task(CombatActInput(), combat_obs)
    combat_mechs = json.loads(combat_ctx2.model_input()[-1].text)["observation"]["mechanisms"]
    # Base and upgraded copies sharing definition_id and text deduplicate to one entry.
    assert [row["definition_id"] for row in combat_mechs] == [
        "CARD.ONE",
        "POWER.DARK_EMBRACE_POWER",
    ]

    # Run-role view of an active Combat observation excludes player/creature power rules
    # while keeping deck/relic/potion-owned rules.
    run_during_combat = Context(DecisionOwner.RUN)
    run_during_combat.append_task(RunActInput(), combat_obs)
    run_combat_mechs = json.loads(run_during_combat.model_input()[-1].text)["observation"].get(
        "mechanisms", []
    )
    assert "POWER.DARK_EMBRACE_POWER" not in {row["definition_id"] for row in run_combat_mechs}
    assert {row["definition_id"] for row in run_combat_mechs} == {"CARD.ONE"}


def test_hoisted_encounter_and_enemy_power_routing_and_deduplication() -> None:
    from sts2_harness.client.models import PublicMap
    from sts2_harness.deck import deck_context, deck_observation
    from sts2_harness.prompts import PackagedPrompts
    from sts2_harness.run import run_observation

    run_base = Observation.model_validate_json(RUN)
    combat_base = Observation.model_validate_json(COMBAT)
    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"首领","definition_id":"ENCOUNTER.BOSS"}],'
        '"elite_pool":[{"name":"精英甲","definition_id":"ENCOUNTER.ELITE_A"}],'
        '"nodes":[{"position":"map:0:0","room_type":"monster","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"boss","children":[]}],'
        '"legal_destinations":[]}'
    )
    boss_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="ENCOUNTER.BOSS",
        name="首领",
        text="Monsters: 1× 首领 (MONSTER.BOSS, 200 HP)",
        owner="act",
    )
    boss_power = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="POWER.PLATING_POWER",
        name="覆甲",
        text=(
            "At side turn end, early: if owner participates this turn: "
            "owner gains unpowered stacks Block"
        ),
        owner="act:ENCOUNTER.BOSS",
    )
    elite_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="ENCOUNTER.ELITE_A",
        name="精英甲",
        text="Monsters: 1× 精英甲 (MONSTER.ELITE_A, 120 HP)",
        owner="act",
    )
    elite_shared_power = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="POWER.PLATING_POWER",
        name="覆甲",
        text=boss_power.text,
        owner="act:ENCOUNTER.ELITE_A",
    )
    elite_only_power = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="POWER.HEX_POWER",
        name="妖术",
        text="After each card play resolves: add 1 晕眩 (CARD.DAZED) to discard pile",
        owner="act:ENCOUNTER.ELITE_A",
    )

    run_obs = run_base.model_copy(
        update={
            "map": public_map,
            "mechanisms": (
                boss_rule,
                boss_power,
                elite_rule,
                elite_shared_power,
                elite_only_power,
            ),
        }
    )

    # Run receives Boss + Elite encounters and deduplicates hoisted shared powers to one entry.
    run_ctx = Context(DecisionOwner.RUN)
    run_ctx.append_task(RunActInput(), run_observation(run_obs))
    run_mechs = json.loads(run_ctx.model_input()[-1].text)["observation"]["mechanisms"]
    assert [row["definition_id"] for row in run_mechs] == [
        "ENCOUNTER.BOSS",
        "POWER.PLATING_POWER",
        "ENCOUNTER.ELITE_A",
        "POWER.HEX_POWER",
    ]

    # Deck receives Boss encounter + Boss-referenced hoisted powers, excluding Elite-only powers.
    deck_view = deck_observation(run_obs, ())
    deck_ctx = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    deck_ctx.append_task(RunActInput(), deck_view)
    deck_mechs = json.loads(deck_ctx.model_input()[-1].text)["observation"]["mechanisms"]
    assert [row["definition_id"] for row in deck_mechs] == [
        "ENCOUNTER.BOSS",
        "POWER.PLATING_POWER",
    ]

    # Combat excludes all act:* hoisted encounter powers on foreign Run observations.
    combat_foreign = Context(DecisionOwner.COMBAT)
    combat_foreign.append_task(CombatActInput(), run_obs)
    foreign_payload = json.loads(combat_foreign.model_input()[-1].text)["observation"]
    assert "mechanisms" not in foreign_payload

    # Combat deduplicates hoisted enemy powers shared across multiple enemies.
    weak_text = (
        "After enemy turn ends: subtract 1 虚弱 (POWER.WEAK_POWER) stack "
        "(or clear its skip-next-tick flag)"
    )
    combat_obs = combat_base.model_copy(
        update={
            "mechanisms": (
                MechanismView(
                    kind=MechanismKind.OTHER,
                    definition_id="POWER.WEAK_POWER",
                    name="虚弱",
                    text=weak_text,
                    owner="e1",
                ),
                MechanismView(
                    kind=MechanismKind.OTHER,
                    definition_id="POWER.WEAK_POWER",
                    name="虚弱",
                    text=weak_text,
                    owner="e2",
                ),
            )
        }
    )
    combat_ctx = Context(DecisionOwner.COMBAT)
    combat_ctx.append_task(CombatActInput(), combat_obs)
    combat_mechs = json.loads(combat_ctx.model_input()[-1].text)["observation"]["mechanisms"]
    assert [row["definition_id"] for row in combat_mechs] == ["POWER.WEAK_POWER"]


def test_card_rewards_prefers_explicit_offer_refs_and_hides_them_from_model_input() -> None:
    from sts2_harness.client.models import Action, Offer, OfferKind, RunScreen, Selection
    from sts2_harness.deck import card_rewards, deck_context, deck_observation
    from sts2_harness.prompts import PackagedPrompts

    base = Observation.model_validate_json(RUN)
    combat_card = Observation.model_validate_json(COMBAT).objects["c1"]
    assert isinstance(base.state, RunState)
    card_ref = "card-candidate"
    overlay = Offer(
        ref="overlay-screen",
        kind=OfferKind.CARD,
        contents=(card_ref,),
        actions=("pick-card",),
        parent_offer_ref="reward-second",
        requires_selection=True,
    )
    first = Offer(
        ref="reward-first",
        kind=OfferKind.CARD,
        contents=(card_ref,),
        actions=("open-first",),
        requires_selection=True,
    )
    second = Offer(
        ref="reward-second",
        kind=OfferKind.CARD,
        contents=(card_ref,),
        actions=("open-second",),
        requires_selection=True,
    )
    selection = Selection(
        prompt="Choose a Card",
        source=None,
        min=0,
        max=1,
        candidates=(card_ref,),
        selected=(),
        offer_ref="reward-second",
    )
    obs = base.model_copy(
        update={
            "objects": {**base.objects, card_ref: combat_card},
            "descriptions": {**base.descriptions, card_ref: "Deal 6 damage."},
            "state": base.state.model_copy(
                update={
                    "screen": RunScreen.REWARDS,
                    "offers": (overlay, first, second),
                    "selection": selection,
                    "actions": (
                        Action(ref="pick-card", label="Pick", enabled=True, subject=card_ref),
                        Action(ref="open-first", label="First", enabled=False),
                        Action(ref="open-second", label="Second", enabled=False),
                    ),
                }
            ),
        }
    )

    # Identical candidate contents across two offers still resolve via explicit refs.
    offers, active = card_rewards(obs)
    assert [offer.ref for offer in offers] == ["reward-first", "reward-second"]
    assert active is not None and active.ref == "reward-second"

    # Explicit offer_ref that matches no logical offer does not fall back or leak overlays.
    unmatched = obs.model_copy(
        update={
            "state": obs.state.model_copy(
                update={"selection": selection.model_copy(update={"offer_ref": "missing-offer"})}
            )
        }
    )
    unmatched_offers, unmatched_active = card_rewards(unmatched)
    assert [offer.ref for offer in unmatched_offers] == ["reward-first", "reward-second"]
    assert unmatched_active is None

    # Filtering out the open offer drops its selection even when another offer shares candidates.
    filtered_first = deck_observation(obs, (first,))
    assert isinstance(filtered_first.state, RunState)
    assert filtered_first.state.selection is None
    assert card_rewards(filtered_first) == ((first,), None)

    # Standalone card reward screen without parent_offer_ref resolves to itself.
    standalone = obs.model_copy(
        update={
            "state": obs.state.model_copy(
                update={
                    "offers": (
                        Offer(
                            ref="standalone-screen",
                            kind=OfferKind.CARD,
                            contents=(card_ref,),
                            actions=("pick-card",),
                            requires_selection=True,
                        ),
                    ),
                    "selection": selection.model_copy(update={"offer_ref": "standalone-screen"}),
                }
            )
        }
    )
    standalone_offers, standalone_active = card_rewards(standalone)
    assert [offer.ref for offer in standalone_offers] == ["standalone-screen"]
    assert standalone_active is not None and standalone_active.ref == "standalone-screen"

    # Legacy observations without offer_ref / parent_offer_ref fall back to candidate matching.
    legacy = obs.model_copy(
        update={
            "state": obs.state.model_copy(
                update={
                    "offers": (
                        Offer(
                            ref="overlay-screen",
                            kind=OfferKind.CARD,
                            contents=(card_ref,),
                            actions=("pick-card",),
                            requires_selection=True,
                        ),
                        first,
                    ),
                    "selection": Selection(
                        prompt="Choose a Card",
                        source=None,
                        min=0,
                        max=1,
                        candidates=(card_ref,),
                        selected=(),
                    ),
                }
            )
        }
    )
    legacy_offers, legacy_active = card_rewards(legacy)
    assert [offer.ref for offer in legacy_offers] == ["reward-first"]
    assert legacy_active is not None and legacy_active.ref == "reward-first"

    # Internal offer_ref / parent_offer_ref fields must not leak into model-visible context.
    run_ctx = Context(DecisionOwner.RUN)
    run_ctx.append_task(RunActInput(), obs)
    run_choice = json.loads(run_ctx.model_input()[-1].text)["observation"]["choice"]
    assert "selection" in run_choice and "offer_ref" not in run_choice["selection"]
    assert len(run_choice["offers"]) == 3
    assert all("parent_offer_ref" not in row for row in run_choice["offers"])

    deck_view = deck_observation(obs, offers)
    deck_ctx = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    deck_ctx.append_task(RunActInput(), deck_view)
    deck_choice = json.loads(deck_ctx.model_input()[-1].text)["observation"]["choice"]
    assert "selection" in deck_choice and "offer_ref" not in deck_choice["selection"]
    assert all("parent_offer_ref" not in row for row in deck_choice["offers"])


def test_mechanisms_omit_exact_relic_and_potion_definition_duplicates() -> None:
    from sts2_harness.client.models import ObjectKind, PotionEntry, RelicEntry

    base = Observation.model_validate_json(COMBAT)
    assert isinstance(base.state, CombatState)
    obs = base.model_copy(
        update={
            "state": base.state.model_copy(update={"relics": ("r1",), "potions": ("p1",)}),
            "objects": {
                **base.objects,
                "r1": RelicEntry(
                    kind=ObjectKind.RELIC,
                    definition_id="RELIC.BURNING_BLOOD",
                    name="燃烧之血",
                    status=RelicStatus.NORMAL,
                    is_used_up=False,
                    is_melted=False,
                    stack_count=1,
                ),
                "p1": PotionEntry(
                    kind=ObjectKind.POTION,
                    definition_id="POTION.FIRE_POTION",
                    name="火焰药水",
                    usable=True,
                    needs_target=True,
                    target_type="any_enemy",
                    usage="combat_only",
                ),
            },
            "descriptions": {
                **base.descriptions,
                "r1": "在战斗结束时，回复6点生命。",
                "p1": "造成20点伤害。",
            },
            "mechanisms": (
                MechanismView(
                    kind=MechanismKind.RELIC,
                    definition_id="RELIC.BURNING_BLOOD",
                    name="燃烧之血",
                    text="在战斗结束时，回复6点生命。",
                    owner="r1",
                ),
                MechanismView(
                    kind=MechanismKind.OTHER,
                    definition_id="RELIC.BURNING_BLOOD",
                    name="燃烧之血",
                    text="After combat victory: if owner is alive: owner heals 6 HP",
                    owner="r1",
                ),
                MechanismView(
                    kind=MechanismKind.POTION,
                    definition_id="POTION.FIRE_POTION",
                    name="火焰药水",
                    text="造成20点伤害。",
                    owner="p1",
                ),
                MechanismView(
                    kind=MechanismKind.RELIC,
                    definition_id="RELIC.UNOWNED_TIP",
                    name="未持有遗物",
                    text="仅在悬浮提示中出现的遗物说明。",
                    owner="c1",
                ),
                MechanismView(
                    kind=MechanismKind.POTION,
                    definition_id="POTION.FIRE_POTION",
                    name="火焰药水",
                    text="不同的补充说明。",
                    owner="p1",
                ),
            ),
        }
    )

    combat_ctx = Context(DecisionOwner.COMBAT)
    combat_ctx.begin_group(obs, NotesView())
    combat_ctx.append_task(CombatActInput(), obs)
    combat_ctx.finish_group()
    payload = json.loads(combat_ctx.model_input()[-1].text)["observation"]
    def_ids = {row["id"] for row in payload["defs"]}
    assert {"RELIC.BURNING_BLOOD", "POTION.FIRE_POTION"} <= def_ids
    assert [(row["kind"], row["definition_id"], row["text"]) for row in payload["mechanisms"]] == [
        (
            "other",
            "RELIC.BURNING_BLOOD",
            "After combat victory: if owner is alive: owner heals 6 HP",
        ),
        ("relic", "RELIC.UNOWNED_TIP", "仅在悬浮提示中出现的遗物说明。"),
        ("potion", "POTION.FIRE_POTION", "不同的补充说明。"),
    ]

    candidate = combat_ctx.compaction_candidate()
    combat_ctx.validate_compaction(candidate)
    combat_ctx.install_compaction(candidate)
    baseline = json.loads(combat_ctx.model_input()[0].text)["context_baseline"]["observation"]
    assert {"RELIC.BURNING_BLOOD", "POTION.FIRE_POTION"} <= {row["id"] for row in baseline["defs"]}
    assert [row["definition_id"] for row in baseline["mechanisms"]] == [
        "RELIC.BURNING_BLOOD",
        "RELIC.UNOWNED_TIP",
        "POTION.FIRE_POTION",
    ]


def test_mechanisms_dedup_preserves_incomplete_null_renamed_and_unreferenced_entries() -> None:
    from sts2_harness.client.models import (
        MechanismCompleteness,
        ObjectKind,
        PotionEntry,
        RelicEntry,
    )

    base = Observation.model_validate_json(RUN)
    assert isinstance(base.state, RunState)
    obs = base.model_copy(
        update={
            "state": base.state.model_copy(update={"relics": ("r1",), "potions": ("p1",)}),
            "objects": {
                **base.objects,
                "r1": RelicEntry(
                    kind=ObjectKind.RELIC,
                    definition_id="RELIC.VAJRA",
                    name="金刚杵",
                    status=RelicStatus.NORMAL,
                    is_used_up=False,
                    is_melted=False,
                    stack_count=1,
                ),
                "p1": PotionEntry(
                    kind=ObjectKind.POTION,
                    definition_id="POTION.BLOCK_POTION",
                    name="格挡药水",
                    usable=False,
                    needs_target=False,
                    target_type="none",
                    usage="combat_only",
                ),
            },
            "descriptions": {
                **base.descriptions,
                "r1": "在每场战斗开始时获得1点力量。",
                "p1": "获得12点格挡。",
            },
            "mechanisms": (
                MechanismView(
                    kind=MechanismKind.RELIC,
                    definition_id="RELIC.VAJRA",
                    name="金刚杵",
                    text="在每场战斗开始时获得1点力量。",
                    owner="r1",
                ),
                MechanismView(
                    kind=MechanismKind.RELIC,
                    definition_id="RELIC.VAJRA",
                    name="金刚杵",
                    text="在每场战斗开始时获得1点力量。",
                    completeness=MechanismCompleteness.PARTIAL,
                    owner="r1",
                ),
                MechanismView(
                    kind=MechanismKind.RELIC,
                    definition_id="RELIC.VAJRA",
                    name="金刚杵（别名）",
                    text="在每场战斗开始时获得1点力量。",
                    owner="r1",
                ),
                MechanismView(
                    kind=MechanismKind.POTION,
                    definition_id="POTION.BLOCK_POTION",
                    name="格挡药水",
                    text=None,
                    owner="p1",
                ),
                MechanismView(
                    kind=MechanismKind.POTION,
                    definition_id="POTION.BLOCK_POTION",
                    name="格挡药水",
                    text="获得12点格挡。",
                    owner="p1",
                ),
            ),
        }
    )

    run_ctx = Context(DecisionOwner.RUN)
    run_ctx.begin_group(obs, NotesView())
    run_ctx.append_task(RunActInput(), obs)
    run_ctx.finish_group()
    first = json.loads(run_ctx.model_input()[-1].text)["observation"]
    assert {"RELIC.VAJRA", "POTION.BLOCK_POTION"} <= {row["id"] for row in first["defs"]}
    assert [
        (row["kind"], row["definition_id"], row["name"], row.get("text"), row.get("completeness"))
        for row in first["mechanisms"]
    ] == [
        ("relic", "RELIC.VAJRA", "金刚杵", "在每场战斗开始时获得1点力量。", "partial"),
        ("relic", "RELIC.VAJRA", "金刚杵（别名）", "在每场战斗开始时获得1点力量。", None),
        ("potion", "POTION.BLOCK_POTION", "格挡药水", None, None),
    ]

    # Once a potion leaves referenced objects, its mechanism entry is no longer suppressed.
    later = obs.model_copy(
        update={
            "state": obs.state.model_copy(update={"potions": ()}),
            "mechanisms": (
                MechanismView(
                    kind=MechanismKind.POTION,
                    definition_id="POTION.BLOCK_POTION",
                    name="格挡药水",
                    text="获得12点格挡。",
                    owner="r1",
                ),
            ),
        }
    )
    run_ctx.begin_group(later, NotesView())
    run_ctx.append_task(RunActInput(), later)
    run_ctx.finish_group()
    second = json.loads(run_ctx.model_input()[-1].text)["observation"]
    assert [(row["kind"], row["definition_id"], row["text"]) for row in second["mechanisms"]] == [
        ("potion", "POTION.BLOCK_POTION", "获得12点格挡。")
    ]


def test_generated_deduplicates_copies_delivers_incrementally_and_survives_compaction() -> None:
    from sts2_harness.client.models import GeneratedCard

    base = Observation.model_validate_json(COMBAT)
    assert isinstance(base.state, CombatState)
    c1 = base.objects["c1"]
    assert isinstance(c1, CardEntry)
    preview = base.generated["c1"][0]

    # Two copies of CARD.ONE with different instance costs share one generated catalog entry.
    obs1 = base.model_copy(
        update={
            "objects": {
                **base.objects,
                "c1": c1.model_copy(update={"cost": ResourceCosts(energy=1), "playable": True}),
                "c2": c1.model_copy(update={"cost": ResourceCosts(energy=0), "playable": False}),
            },
            "generated": {"c1": (preview,), "c2": (preview,)},
        }
    )
    ctx = Context(DecisionOwner.COMBAT)
    ctx.append_task(CombatActInput(), obs1)
    first = json.loads(ctx.model_input()[-1].text)["observation"]
    assert len(first["generated"]) == 1
    assert first["generated"][0]["source"] == {"id": "CARD.ONE", "name": "牌"}
    assert "ref" not in first["generated"][0]["source"]
    assert "cost" not in first["generated"][0]["source"]
    assert "playable" not in first["generated"][0]["source"]

    # Changing mutable instance cost or removing generated does not re-emit or emit empty [].
    obs2 = obs1.model_copy(
        update={
            "state": obs1.state.model_copy(update={"turn": 2}),
            "objects": {
                **obs1.objects,
                "c1": c1.model_copy(update={"cost": ResourceCosts(energy=2), "playable": False}),
            },
        }
    )
    ctx.append_task(CombatActInput(), obs2)
    second = json.loads(ctx.model_input()[-1].text)["observation"]
    assert "generated" not in second

    # Absent generated on group start, then reappearing inside the retained group.
    absent = obs2.model_copy(
        update={
            "state": obs2.state.model_copy(update={"turn": 3}),
            "generated": {},
        }
    )
    ctx.append_task(CombatActInput(), absent)
    third = json.loads(ctx.model_input()[-1].text)["observation"]
    assert "generated" not in third

    ctx.begin_group(absent, NotesView())
    reappeared = obs2.model_copy(update={"state": obs2.state.model_copy(update={"turn": 4})})
    ctx.append_task(CombatActInput(), reappeared)
    fourth = json.loads(ctx.model_input()[-1].text)["observation"]
    assert "generated" not in fourth
    ctx.finish_group()

    candidate = ctx.compaction_candidate()
    ctx.validate_compaction(candidate)
    ctx.install_compaction(candidate)
    baseline = json.loads(ctx.model_input()[0].text)["context_baseline"]["observation"]
    assert baseline["generated"] == first["generated"]

    # Already-delivered entry is still suppressed after compaction; an upgraded source is delivered.
    upgraded_card = c1.model_copy(update={"upgrades": 1, "name": "牌+"})
    upgraded_preview = GeneratedCard(
        source=preview.source.model_copy(update={"name": "来源+"}),
        card=preview.card.model_copy(update={"upgrades": 1, "text": "造成5点伤害。"}),
    )
    obs5 = reappeared.model_copy(
        update={
            "state": reappeared.state.model_copy(update={"turn": 5}),
            "objects": {**reappeared.objects, "c3": upgraded_card},
            "generated": {
                "c1": (preview,),
                "c3": (upgraded_preview,),
            },
        }
    )
    ctx.append_task(CombatActInput(), obs5)
    fifth = json.loads(ctx.model_input()[-1].text)["observation"]
    assert len(fifth["generated"]) == 1
    assert fifth["generated"][0]["source"] == {"id": "CARD.ONE+1", "name": "牌+"}

    # Compaction also succeeds when a retained generated source is no longer in active sections.
    assert isinstance(obs5.state, CombatState)
    no_c3 = obs5.model_copy(
        update={
            "state": obs5.state.model_copy(
                update={
                    "turn": 6,
                    "piles": obs5.state.piles.model_copy(update={"hand": ("c1",)}),
                }
            ),
            "objects": {**obs5.objects, "c3": upgraded_card},
            "generated": {"c3": (upgraded_preview,)},
        }
    )
    ctx.begin_group(no_c3, NotesView())
    ctx.append_task(CombatActInput(), no_c3)
    ctx.finish_group()
    candidate2 = ctx.compaction_candidate()
    ctx.validate_compaction(candidate2)
    ctx.install_compaction(candidate2)
    baseline2 = json.loads(ctx.model_input()[0].text)["context_baseline"]["observation"]
    assert [row["source"] for row in baseline2["generated"]] == [
        {"id": "CARD.ONE", "name": "牌"},
        {"id": "CARD.ONE+1", "name": "牌+"},
    ]


def test_combat_projects_turn_activity_preserving_zero_counts_and_hides_battle_cards_played() -> (
    None
):
    from sts2_harness.client.models import NamedDefinition, TurnActivity

    combat_base = Observation.model_validate_json(COMBAT)
    assert isinstance(combat_base.state, CombatState)

    # Absent turn_activity stays omitted.
    ctx = Context(DecisionOwner.COMBAT)
    ctx.append_task(CombatActInput(), combat_base)
    initial = json.loads(ctx.model_input()[-1].text)["observation"]
    assert "turn_activity" not in initial

    # Zero counts must not be stripped by _slim.
    with_zeros = combat_base.model_copy(
        update={
            "state": combat_base.state.model_copy(
                update={
                    "turn_activity": TurnActivity(
                        cards_played=0,
                        attacks_played=0,
                        skills_played=0,
                        powers_played=0,
                        cards_exhausted=0,
                    )
                }
            )
        }
    )
    ctx.append_task(CombatActInput(), with_zeros)
    zeros_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert zeros_obs["turn_activity"] == {
        "cards_played": 0,
        "attacks_played": 0,
        "skills_played": 0,
        "powers_played": 0,
        "cards_exhausted": 0,
    }

    with_activity = combat_base.model_copy(
        update={
            "state": combat_base.state.model_copy(
                update={
                    "turn_activity": TurnActivity(
                        cards_played=3,
                        attacks_played=1,
                        skills_played=2,
                        powers_played=0,
                        cards_exhausted=1,
                        cards_discarded=2,
                    )
                }
            )
        }
    )
    ctx.append_task(CombatActInput(), with_activity)
    updated_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert updated_obs["turn_activity"] == {
        "cards_played": 3,
        "attacks_played": 1,
        "skills_played": 2,
        "powers_played": 0,
        "cards_exhausted": 1,
        "cards_discarded": 2,
    }

    # RunState.battle_cards_played is internal telemetry and never emitted in model-facing sections.
    run_base = Observation.model_validate_json(RUN)
    assert isinstance(run_base.state, RunState)
    with_played = run_base.model_copy(
        update={
            "state": run_base.state.model_copy(
                update={
                    "battle_cards_played": (
                        NamedDefinition(name="Strike", definition_id="CARD.STRIKE"),
                    )
                }
            )
        }
    )
    run_ctx = Context(DecisionOwner.RUN)
    run_ctx.append_task(RunActInput(), with_played)
    run_obs = json.loads(run_ctx.model_input()[-1].text)["observation"]
    assert "battle_cards_played" not in run_obs


def test_deck_receives_elites_fought_and_reachable_ahead_when_route_plan_is_absent() -> None:
    from sts2_harness.client.models import PublicMap
    from sts2_harness.deck import deck_context, deck_observation
    from sts2_harness.fights import FightEncounter
    from sts2_harness.prompts import PackagedPrompts
    from sts2_harness.route_plan import Edge, RoutePlan

    base = Observation.model_validate_json(RUN)
    assert isinstance(base.state, RunState)
    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"首领","definition_id":"ENCOUNTER.BOSS"}],'
        '"elite_pool":[{"name":"精英甲","definition_id":"ENCOUNTER.ELITE_A"},'
        '{"name":"精英乙","definition_id":"ENCOUNTER.ELITE_B"}],'
        '"nodes":['
        '{"position":"map:0:0","room_type":"monster","children":["map:1:0","map:1:1"]},'
        '{"position":"map:1:0","room_type":"elite","children":["map:2:0"]},'
        '{"position":"map:1:1","room_type":"shop","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":null}'
    )
    obs = base.model_copy(
        update={
            "map": public_map,
            "state": base.state.model_copy(
                update={
                    "progress": base.state.progress.model_copy(
                        update={"position": "map:0:0", "room_type": "monster"}
                    )
                }
            ),
        }
    )
    deck_view = deck_observation(obs, ())

    # Without route_plan: reachable_ahead is emitted; known empty elites_fought emits [].
    ctx_no_plan = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    ctx_no_plan.set_elites_fought(())
    ctx_no_plan.append_task(RunActInput(), deck_view)
    progress_no_plan = json.loads(ctx_no_plan.model_input()[-1].text)["observation"]["progress"]
    assert progress_no_plan["elites_fought"] == []
    assert progress_no_plan["reachable_ahead"] == {
        "next_rooms": ["E", "$"],
        "counts": {"E": 1, "$": 1, "B": 1},
    }
    assert "route" not in progress_no_plan

    # With a fought elite and active route plan: elites_fought lists it; reachable_ahead is omitted.
    fought = (FightEncounter(definition_id="ENCOUNTER.ELITE_A", name="精英甲"),)
    plan = RoutePlan(
        "map:0:0", "fight elite", (Edge("map:0:0", "map:1:0"), Edge("map:1:0", "map:2:0"))
    )
    ctx_with_plan = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    ctx_with_plan.set_route_plan(plan)
    ctx_with_plan.set_elites_fought(fought)
    ctx_with_plan.append_task(RunActInput(), deck_view)
    progress_with_plan = json.loads(ctx_with_plan.model_input()[-1].text)["observation"]["progress"]
    assert progress_with_plan["route"] == ["E", "B"]
    assert progress_with_plan["elites_fought"] == [
        {"definition_id": "ENCOUNTER.ELITE_A", "name": "精英甲"}
    ]
    assert "reachable_ahead" not in progress_with_plan

    # Unknown elites_fought (None) stays omitted.
    ctx_unknown = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    ctx_unknown.append_task(RunActInput(), deck_view)
    progress_unknown = json.loads(ctx_unknown.model_input()[-1].text)["observation"]["progress"]
    assert "elites_fought" not in progress_unknown


def test_player_facing_projects_in_combat_and_terminal_without_leaking_to_run() -> None:
    from sts2_harness.client.models import FacingDirection, TerminalState

    def combat_with_facing(facing: str | None, turn: int = 1) -> Observation:
        payload = json.loads(COMBAT)
        payload["state"]["turn"] = turn
        if facing is not None:
            payload["state"]["player"]["facing"] = facing
        else:
            payload["state"]["player"].pop("facing", None)
        return Observation.model_validate_json(json.dumps(payload))

    # Absent (MISSING) when Surrounded is not active, including legacy recordings.
    omitted_obs = combat_with_facing(None, turn=1)
    combat_ctx = Context(DecisionOwner.COMBAT, minimal=True)
    combat_ctx.append_task(CombatActInput(), omitted_obs)
    first_player = json.loads(combat_ctx.model_input()[-1].text)["observation"]["player"]
    assert "facing" not in first_player

    # Present when facing="left", and updated cleanly in turn deltas when facing flips to "right".
    left_obs = combat_with_facing(FacingDirection.LEFT, turn=2)
    combat_ctx.append_task(CombatActInput(), left_obs)
    second_obs = json.loads(combat_ctx.model_input()[-1].text)["observation"]
    assert second_obs["player"]["facing"] == "left"

    right_obs = combat_with_facing(FacingDirection.RIGHT, turn=3)
    combat_ctx.append_task(CombatActInput(), right_obs)
    third_obs = json.loads(combat_ctx.model_input()[-1].text)["observation"]
    assert third_obs["player"]["facing"] == "right"

    # When facing disappears (Surrounded ends), updated player section omits facing.
    cleared_obs = combat_with_facing(None, turn=4)
    combat_ctx.append_task(CombatActInput(), cleared_obs)
    fourth_obs = json.loads(combat_ctx.model_input()[-1].text)["observation"]
    assert "facing" not in fourth_obs["player"]

    # Run viewing a CombatState or TerminalState never receives combat-only facing.
    run_ctx = Context(DecisionOwner.RUN, minimal=True)
    run_ctx.append_task(RunActInput(), left_obs)
    run_combat_player = json.loads(run_ctx.model_input()[-1].text)["observation"]["player"]
    assert "facing" not in run_combat_player

    terminal_payload = json.loads(COMBAT)
    terminal_payload["input_readiness"] = "terminal"
    terminal_payload["location"] = {
        **terminal_payload["location"],
        "owner": None,
        "node_id": "terminal:1",
    }
    terminal_payload["state"] = {
        "phase": "terminal",
        "screen": "run_complete",
        "control": "unavailable",
        "progress": terminal_payload["state"]["progress"],
        "player": {**terminal_payload["state"]["player"], "facing": "left"},
        "relics": [],
        "potions": [],
        "actions": [],
        "selection": None,
        "result": "defeat",
        "deck": [],
        "last_observed_turn": 3,
    }
    terminal_with_facing = Observation.model_validate_json(json.dumps(terminal_payload))
    assert isinstance(terminal_with_facing.state, TerminalState)
    assert terminal_with_facing.state.player.facing is FacingDirection.LEFT

    # Combat retains facing on TerminalState when present; Run strips it via _run_player.
    combat_term_ctx = Context(DecisionOwner.COMBAT, minimal=True)
    combat_term_ctx.append_task(CombatActInput(), terminal_with_facing)
    combat_term_player = json.loads(combat_term_ctx.model_input()[-1].text)["observation"]["player"]
    assert combat_term_player["facing"] == "left"

    run_term_ctx = Context(DecisionOwner.RUN, minimal=True)
    run_term_ctx.append_task(RunActInput(), terminal_with_facing)
    run_term_player = json.loads(run_term_ctx.model_input()[-1].text)["observation"]["player"]
    assert "facing" not in run_term_player

    # Legacy TerminalState without facing still decodes and projects cleanly without facing.
    terminal_payload["state"]["player"].pop("facing")
    legacy_terminal = Observation.model_validate_json(json.dumps(terminal_payload))
    legacy_ctx = Context(DecisionOwner.COMBAT, minimal=True)
    legacy_ctx.append_task(CombatActInput(), legacy_terminal)
    legacy_player = json.loads(legacy_ctx.model_input()[-1].text)["observation"]["player"]
    assert "facing" not in legacy_player


def test_deck_between_chained_bosses_keeps_remaining_boss_and_omits_elites_and_reachable() -> None:
    from sts2_harness.client.models import PublicMap
    from sts2_harness.deck import deck_context, deck_observation
    from sts2_harness.prompts import PackagedPrompts

    base = Observation.model_validate_json(RUN)
    assert isinstance(base.state, RunState)
    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"},'
        '{"name":"实验体","definition_id":"ENCOUNTER.TEST_SUBJECT_BOSS"}],'
        '"elite_pool":[{"name":"精英","definition_id":"ENCOUNTER.ELITE"}],'
        '"nodes":['
        '{"position":"map:0:0","room_type":"elite","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"boss","children":[]}],'
        '"legal_destinations":[]}'
    )
    between_bosses = base.model_copy(
        update={
            "map": public_map,
            "state": base.state.model_copy(
                update={
                    "progress": base.state.progress.model_copy(
                        update={
                            "act": 3,
                            "position": "map:1:0",
                            "room_type": "boss",
                            "bosses_left": 1,
                        }
                    )
                }
            ),
        }
    )
    deck_view = deck_observation(between_bosses, ())
    ctx = deck_context(PackagedPrompts(), (), deck_view, minimal=False)
    ctx.append_task(RunActInput(), deck_view)
    progress = json.loads(ctx.model_input()[-1].text)["observation"]["progress"]
    assert progress["boss"] == [{"name": "实验体", "definition_id": "ENCOUNTER.TEST_SUBJECT_BOSS"}]
    assert "elite_pool" not in progress
    assert "reachable_ahead" not in progress

    chained_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"},'
        '{"name":"实验体","definition_id":"ENCOUNTER.TEST_SUBJECT_BOSS"}],'
        '"elite_pool":[{"name":"精英","definition_id":"ENCOUNTER.ELITE"}],'
        '"nodes":['
        '{"position":"map:1:0","room_type":"boss","children":["map:2:0"]},'
        '{"position":"map:2:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:2:0"]}'
    )
    chained_view = deck_observation(between_bosses.model_copy(update={"map": chained_map}), ())
    chained_ctx = deck_context(PackagedPrompts(), (), chained_view, minimal=False)
    chained_ctx.append_task(RunActInput(), chained_view)
    chained_progress = json.loads(chained_ctx.model_input()[-1].text)["observation"]["progress"]
    assert chained_progress["reachable_ahead"] == {"next_rooms": ["B"], "counts": {"B": 1}}


def test_combat_context_emits_progress_boss_when_map_arrives_later() -> None:
    from pydantic import MISSING

    from sts2_harness.client.models import PublicMap

    base = Observation.model_validate_json(COMBAT)
    assert isinstance(base.state, CombatState)
    no_map = base.model_copy(
        update={
            "map": MISSING,
            "state": base.state.model_copy(
                update={
                    "progress": base.state.progress.model_copy(
                        update={"act": 3, "room_type": "boss", "bosses_left": 2}
                    )
                }
            ),
        }
    )
    public_map = PublicMap.model_validate_json(
        '{"bosses":[{"name":"女王","definition_id":"ENCOUNTER.QUEEN_BOSS"},'
        '{"name":"实验体","definition_id":"ENCOUNTER.TEST_SUBJECT_BOSS"}],'
        '"nodes":[{"position":"map:0:0","room_type":"boss","children":[]}],'
        '"legal_destinations":[]}'
    )
    with_map = no_map.model_copy(update={"map": public_map})

    ctx = Context(DecisionOwner.COMBAT)
    ctx.append_task(CombatActInput(), no_map)
    first_progress = json.loads(ctx.model_input()[-1].text)["observation"]["progress"]
    assert "boss" not in first_progress

    ctx.append_task(CombatActInput(), with_map)
    second_progress = json.loads(ctx.model_input()[-1].text)["observation"]["progress"]
    assert second_progress["boss"] == [
        {"name": "女王", "definition_id": "ENCOUNTER.QUEEN_BOSS"},
        {"name": "实验体", "definition_id": "ENCOUNTER.TEST_SUBJECT_BOSS"},
    ]


def test_combat_context_emits_and_clears_draw_summary() -> None:
    base = Observation.model_validate_json(COMBAT)
    assert isinstance(base.state, CombatState)
    card_entry = base.objects["c1"]
    assert isinstance(card_entry, CardEntry)
    atk = card_entry.model_copy(update={"card_type": "attack"})
    skl = card_entry.model_copy(
        update={"definition_id": "CARD.TWO", "name": "防御", "card_type": "skill"}
    )

    small_objects = {**base.objects, "d1": atk, "d2": atk, "d3": skl}
    small_obs = base.model_copy(
        update={
            "objects": small_objects,
            "descriptions": {**base.descriptions, "d1": "a", "d2": "a", "d3": "s"},
            "modifier_descriptions": {
                **base.modifier_descriptions,
                "d1": base.modifier_descriptions["c1"],
                "d2": base.modifier_descriptions["c1"],
                "d3": base.modifier_descriptions["c1"],
            },
            "state": base.state.model_copy(
                update={"piles": base.state.piles.model_copy(update={"draw": ("d1", "d2", "d3")})}
            ),
        }
    )
    large_refs = tuple(f"dl{i}" for i in range(13))
    large_obs = base.model_copy(
        update={
            "objects": {**base.objects, **{r: atk for r in large_refs}},
            "descriptions": {**base.descriptions, **{r: "a" for r in large_refs}},
            "modifier_descriptions": {
                **base.modifier_descriptions,
                **{r: base.modifier_descriptions["c1"] for r in large_refs},
            },
            "state": base.state.model_copy(
                update={"piles": base.state.piles.model_copy(update={"draw": large_refs})}
            ),
        }
    )
    empty_obs = base.model_copy(
        update={
            "state": base.state.model_copy(
                update={"piles": base.state.piles.model_copy(update={"draw": ()})}
            )
        }
    )

    ctx = Context(DecisionOwner.COMBAT)
    ctx.append_task(CombatActInput(), small_obs)
    first_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert first_obs["draw_summary"] == {"count": 3, "types": {"attack": 2, "skill": 1}}

    ctx.append_task(CombatActInput(), large_obs)
    second_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert second_obs["draw_summary"] is None

    ctx.append_task(CombatActInput(), small_obs)
    third_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert third_obs["draw_summary"] == {"count": 3, "types": {"attack": 2, "skill": 1}}

    ctx.append_task(CombatActInput(), empty_obs)
    fourth_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert fourth_obs["draw_summary"] is None
