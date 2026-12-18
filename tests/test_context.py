import json

import pytest
from test_mod_client import COMBAT, RUN

from sts2_harness.client.models import (
    CardEntry,
    CombatState,
    DecisionOwner,
    MechanismCompleteness,
    MechanismKind,
    MechanismView,
    Observation,
    RelicStatus,
    ResourceCosts,
    RunState,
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


@pytest.mark.parametrize(
    ("hp", "block", "energy"), [(37, 0, 0), (37, 0, 3), (18, 0, 0), (18, 11, 3)]
)
def test_return_from_selection_reemits_current_combatants_once(
    hp: int, block: int, energy: int
) -> None:
    raw = json.loads(COMBAT)
    state = raw["state"]
    state["enemies"].append(
        {**state["enemies"][0], "ref": "e2", "hp": 37, "max_hp": 50, "hp_display": "numeric"}
    )
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(raw)))
    initial = json.loads(context.model_input()[-1].text)["observation"]

    raw["input_readiness"] = "ready"
    state.update(screen="combat", selection=None)
    state["enemies"][1]["hp"] = hp
    state["player"]["block"] = block
    state["player"]["resources"]["energy"] = energy
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(raw)))
    returned = json.loads(context.model_input()[-1].text)["observation"]
    assert returned["enemies"] == [initial["enemies"][0], {**initial["enemies"][1], "hp": hp}]
    assert returned["player"] == {
        **initial["player"],
        "block": block,
        "resources": {**initial["player"]["resources"], "energy": energy},
    }
    assert "defs" not in returned

    state["piles"]["hand"].remove("c2")
    state["piles"]["discard"].append("c2")
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(raw)))
    update = json.loads(context.model_input()[-1].text)["observation"]
    assert [card["ref"] for card in update["hand"]] == ["c1"]
    assert "player" not in update and "enemies" not in update


def test_enchantment_sources_follow_hand_instances_through_deltas_and_compaction() -> None:
    raw = json.loads(COMBAT)
    card = raw["objects"]["c1"]
    card["enchantment_preview"] = {"extra_card_text": False, "damage": True}
    card["global_preview"] = {"damage": "POWER.AIM_POWER"}
    card["previews"] = [{"target": "e1", "text": "Deal 5 damage."}]
    raw["state"]["piles"]["draw"] = ["c1"]
    raw["objects"]["c2"]["enchantment"]["status"] = "disabled"
    observation = Observation.model_validate_json(json.dumps(raw))
    context = Context(DecisionOwner.COMBAT)
    context.begin_group(observation, NotesView())
    context.append_task(CombatActInput(), observation)
    context.finish_group()
    initial = json.loads(context.model_input()[0].text)["observation"]
    disabled, active = initial["hand"]
    assert disabled["id"] == active["id"]
    assert "preview_includes" not in disabled
    assert active["preview_includes"] == {"Damage": ["ENCHANTMENT.ONE", "POWER.AIM_POWER"]}
    assert active["modifier_text"]["enchantment"] == "附魔说明"
    assert active["previews"][0]["text"] == "Deal 5 damage."
    assert "preview_includes" not in json.dumps([initial["defs"], initial["draw"]])
    candidate = context.compaction_candidate()
    context.validate_compaction(candidate)
    context.install_compaction(candidate)
    baseline = json.loads(context.model_input()[0].text)["context_baseline"]["observation"]
    assert baseline["hand"] == initial["hand"]

    del card["enchantment_preview"]
    del card["global_preview"]
    card["enchantment"]["status"] = "disabled"
    second = raw["objects"]["c2"]
    second["enchantment"]["status"] = "normal"
    second["enchantment_preview"] = {"extra_card_text": True, "damage": False}
    changed = Observation.model_validate_json(json.dumps(raw))
    context.append_tool_result(
        ToolCall("inspect", "combat_inspect", "{}"), QueryToolResult(ReadCompleted(), changed)
    )
    update = json.loads(context.model_input()[-1].text)["observation"]
    first, last = update["hand"]
    assert first["preview_includes"] == {"extra_card_text": "ENCHANTMENT.ONE"}
    assert last["enchantment"]["status"] == "disabled"
    assert "preview_includes" not in last
    assert "defs" not in update

    card["global_preview"] = {"poison_power": "RELIC.SNECKO_SKULL"}
    card["enchantment"] = None
    poison = Observation.model_validate_json(json.dumps(raw))
    context.append_task(CombatActInput(), poison)
    hand = json.loads(context.model_input()[-1].text)["observation"]["hand"]
    assert hand[1]["preview_includes"] == {"PoisonPower": ["RELIC.SNECKO_SKULL"]}


def test_hp_damage_inputs_follow_live_hand_values_without_changing_definitions() -> None:
    raw = json.loads(COMBAT)
    context = Context(DecisionOwner.COMBAT)
    for ref, stat in (("c1", "current_hp"), ("c2", "max_hp")):
        raw["objects"][ref]["global_preview"] = {
            "damage_hp": {"definition_id": "MONSTER.OSTY", "stat": stat, "value": 6}
        }
    context.append_task(CombatActInput(), Observation.model_validate_json(json.dumps(raw)))
    first = json.loads(context.model_input()[-1].text)["observation"]
    maximum, current = first["hand"]
    assert maximum["preview_includes"] == {"Damage": [{"id": "MONSTER.OSTY", "max_hp": 6}]}
    assert current["preview_includes"] == {"Damage": [{"id": "MONSTER.OSTY", "current_hp": 6}]}
    assert "preview_includes" not in json.dumps(first["defs"])

    raw["objects"]["c1"]["global_preview"]["damage_hp"]["value"] = 1
    context.append_tool_result(
        ToolCall("inspect", "combat_inspect", "{}"),
        QueryToolResult(ReadCompleted(), Observation.model_validate_json(json.dumps(raw))),
    )
    update = json.loads(context.model_input()[-1].text)["observation"]
    assert update["hand"][0] == maximum
    assert update["hand"][1]["preview_includes"] == {
        "Damage": [{"id": "MONSTER.OSTY", "current_hp": 1}]
    }
    assert "defs" not in update


def test_pile_membership_aggregates_with_sorted_refs_and_no_pile_order() -> None:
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
                            "draw": ("c2", "c1"),
                            "discard": ("c2",),
                            "other": ("c1",),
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
    projected = json.loads(context.model_input()[0].text)["observation"]
    assert len(projected["draw"]) == 1
    assert projected["draw"][0]["id"] == "CARD.ONE"
    assert projected["draw"][0]["n"] == 2
    assert "ref" not in projected["draw"][0]
    assert projected["draw"][0]["refs"] == ["c1", "c2"]
    assert projected["discard"][0]["refs"] == ["c2"]
    assert "refs" not in projected["other"][0]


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


def test_power_downgraded_from_complete_to_partial_retains_native_hover_tip() -> None:
    observation = Observation.model_validate_json(COMBAT)
    hover_tip = MechanismView(
        kind=MechanismKind.POWER,
        definition_id="POWER.THORNS_POWER",
        name="Thorns",
        owner="c1",
        text="Deal damage back when hit.",
    )
    complete_rule = MechanismView(
        kind=MechanismKind.OTHER,
        definition_id="POWER.THORNS_POWER",
        name="Thorns",
        owner="c1",
        text="After damage resolves: deal stacks Unpowered damage.",
    )
    partial_rule = complete_rule.model_copy(
        update={
            "text": (
                "After damage resolves: deal stacks Unpowered damage.\n"
                "Mod patch (thirdparty): modifies behavior"
            ),
            "completeness": MechanismCompleteness.PARTIAL,
        }
    )
    first_obs = observation.model_copy(update={"mechanisms": (hover_tip, complete_rule)})
    context = Context(DecisionOwner.COMBAT)
    context.append_task(CombatActInput(), first_obs)
    first_mechs = json.loads(context.model_input()[-1].text)["observation"]["mechanisms"]
    assert [m["kind"] for m in first_mechs] == ["other"]

    state = observation.state
    assert isinstance(state, CombatState)
    downgraded_obs = observation.model_copy(
        update={
            "state": state.model_copy(update={"turn": 2}),
            "mechanisms": (hover_tip, partial_rule),
        }
    )
    context.append_task(CombatActInput(), downgraded_obs)
    next_mechs = json.loads(context.model_input()[-1].text)["observation"]["mechanisms"]
    kinds = {m["kind"] for m in next_mechs}
    assert kinds == {"power", "other"}
    assert any(
        m["kind"] == "power" and m["text"] == "Deal damage back when hit." for m in next_mechs
    )
    assert any(m["kind"] == "other" and m.get("completeness") == "partial" for m in next_mechs)

    # Order-independence when both Complete and Partial entries exist for the same power ID,
    # and hover-tip retention when a previously Complete rule disappears (omitted on downgrade).
    mixed_obs = observation.model_copy(
        update={
            "state": state.model_copy(update={"turn": 3}),
            "mechanisms": (partial_rule, complete_rule, hover_tip),
        }
    )
    context2 = Context(DecisionOwner.COMBAT)
    context2.append_task(CombatActInput(), mixed_obs)
    mixed_mechs = json.loads(context2.model_input()[-1].text)["observation"]["mechanisms"]
    assert any(m["kind"] == "power" for m in mixed_mechs)

    omitted_obs = observation.model_copy(
        update={
            "state": state.model_copy(update={"turn": 4}),
            "mechanisms": (hover_tip,),
        }
    )
    context3 = Context(DecisionOwner.COMBAT)
    context3.append_task(CombatActInput(), first_obs)
    context3.append_task(CombatActInput(), omitted_obs)
    omitted_mechs = json.loads(context3.model_input()[-1].text)["observation"]["mechanisms"]
    assert any(
        m["kind"] == "power" and m["text"] == "Deal damage back when hit." for m in omitted_mechs
    )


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

    # When base_draw > draw count and discard is nonempty, below_base_draw is flagged.
    assert isinstance(small_obs.state, CombatState)
    shuffle_obs = small_obs.model_copy(
        update={
            "state": small_obs.state.model_copy(
                update={
                    "player": small_obs.state.player.model_copy(update={"base_draw": 5}),
                    "piles": small_obs.state.piles.model_copy(update={"discard": ("d1",)}),
                }
            )
        }
    )
    ctx.append_task(CombatActInput(), shuffle_obs)
    shuffle_summary = json.loads(ctx.model_input()[-1].text)["observation"]["draw_summary"]
    assert shuffle_summary == {
        "count": 3,
        "types": {"attack": 2, "skill": 1},
        "below_base_draw": True,
    }

    ctx.append_task(CombatActInput(), large_obs)
    second_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert second_obs["draw_summary"] is None

    ctx.append_task(CombatActInput(), small_obs)
    third_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert third_obs["draw_summary"] == {"count": 3, "types": {"attack": 2, "skill": 1}}

    ctx.append_task(CombatActInput(), empty_obs)
    fourth_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert fourth_obs["draw_summary"] is None


def test_reference_expired_reemits_choice_and_omits_option_subject_ref() -> None:
    from sts2_harness.client import models as native
    from sts2_harness.llm.messages import ToolCall
    from sts2_harness.results import (
        ActionStopped,
        ActionToolResult,
        Reason,
        ReasonCode,
        Suggestion,
    )

    base = native.Observation.model_validate_json(RUN)
    assert isinstance(base.state, native.RunState)
    rest_obs = base.model_copy(
        update={
            "objects": {
                **base.objects,
                "option:47:53": native.OptionEntry(
                    kind=native.ObjectKind.OPTION,
                    name="Rest",
                    heal_amount=24,
                ),
            },
            "descriptions": {**base.descriptions, "option:47:53": "Heal 30% max HP."},
            "state": base.state.model_copy(
                update={
                    "player": base.state.player.model_copy(update={"hp": 65, "max_hp": 80}),
                    "screen": native.RunScreen.REST,
                    "actions": (
                        native.Action(
                            ref="interaction:47:54",
                            label="Rest",
                            enabled=True,
                            subject="option:47:53",
                        ),
                    ),
                }
            ),
        }
    )
    ctx = Context(DecisionOwner.RUN)
    ctx.append_task(RunActInput(), rest_obs)
    first_choice = json.loads(ctx.model_input()[-1].text)["observation"]["choice"]
    assert first_choice["actions"][0]["ref"] == "interaction:47:54"
    assert "ref" not in first_choice["actions"][0]["subject"]
    assert first_choice["actions"][0]["subject"]["heal_amount"] == 24
    assert first_choice["actions"][0]["subject"]["post_heal_hp"] == 80
    assert first_choice["actions"][0]["subject"]["heal_wasted"] == 9

    shop_obs = base.model_copy(
        update={
            "state": base.state.model_copy(
                update={
                    "player": base.state.player.model_copy(update={"gold": 210}),
                    "screen": native.RunScreen.SHOP,
                    "offers": (
                        native.Offer(
                            ref="offer:rem",
                            kind=native.OfferKind.SERVICE,
                            price=75,
                            stocked=True,
                            contents=(),
                            actions=(),
                        ),
                    ),
                }
            )
        }
    )
    shop_ctx = Context(DecisionOwner.RUN)
    shop_ctx.append_task(RunActInput(), shop_obs)
    shop_choice = json.loads(shop_ctx.model_input()[-1].text)["observation"]["choice"]
    assert shop_choice["shop_budget"] == {
        "gold": 210,
        "remove_price": 75,
        "gold_after_remove": 135,
    }

    ctx.append_tool_result(
        ToolCall("c1", "run_act", '{"steps":[{"kind":"interact","action":"interaction:47:53"}]}'),
        ActionToolResult(
            outcome=ActionStopped(
                completed_steps=0,
                next_step=1,
                reason=Reason(
                    code=ReasonCode.REFERENCE_EXPIRED,
                    message="The references are not current members of this native input.",
                ),
                suggested_actions=(Suggestion(message="Use the current state to choose again."),),
            ),
            observation=rest_obs,
        ),
        defer_observation=True,
    )
    ctx.append_task(RunActInput(), rest_obs)
    retry_obs = json.loads(ctx.model_input()[-1].text)["observation"]
    assert retry_obs["choice"]["actions"][0]["ref"] == "interaction:47:54"
    assert "ref" not in retry_obs["choice"]["actions"][0]["subject"]

    # Combat REFERENCE_EXPIRED re-emits hand without mutating cached sections baseline.
    combat_obs = native.Observation.model_validate_json(COMBAT)
    c_ctx = Context(DecisionOwner.COMBAT)
    c_ctx.append_task(CombatActInput(), combat_obs)
    c_ctx.append_tool_result(
        ToolCall("c2", "combat_act", '{"steps":[{"kind":"play_card","card":"stale"}]}'),
        ActionToolResult(
            outcome=ActionStopped(
                completed_steps=0,
                next_step=1,
                reason=Reason(
                    code=ReasonCode.REFERENCE_EXPIRED,
                    message="The references are not current members of this native input.",
                ),
                suggested_actions=(Suggestion(message="Use the current state to choose again."),),
            ),
            observation=combat_obs,
        ),
        defer_observation=True,
    )
    c_ctx.append_task(CombatActInput(), combat_obs)
    combat_retry = json.loads(c_ctx.model_input()[-1].text)["observation"]
    assert "hand" in combat_retry and len(combat_retry["hand"]) == 2

    # Offline decision_extract route lookup falls back to prior seq at same location,
    # while respecting an explicit None recorded at the exact stamp.
    from sts2_harness.route_plan import RoutePlan
    from sts2_harness_eval.decision_extract import lookup_route_plan

    loc = rest_obs.location
    s1 = rest_obs.stamp.model_copy(update={"observation_sequence": 1})
    s2 = rest_obs.stamp.model_copy(update={"observation_sequence": 2})
    s3 = rest_obs.stamp.model_copy(update={"observation_sequence": 3})
    plan = RoutePlan(position=None, reason="test", edges=())
    plans: dict[tuple[native.Location, native.Stamp], RoutePlan | None] = {
        (loc, s1): plan,
        (loc, s3): None,
    }
    assert lookup_route_plan(plans, loc, s2) == plan
    assert lookup_route_plan(plans, loc, s3) is None


def test_safe_projection_gates_deck_upgrades_splits_map_stretches_and_keeps_legacy_prompts() -> (
    None
):
    from sts2_harness.client import models as native
    from sts2_harness.material_text import MaterialText
    from sts2_harness.prompts import state_format_prompt

    # 1. Run deck keeps inline card text, omits upgrade on MAP, keeps upgrade on REST/EVENT,
    #    and delivers static map_stretches once without resending on unchanged moves.
    combat_obs = Observation.model_validate_json(COMBAT)
    run_obs = Observation.model_validate_json(RUN)
    combat_card = combat_obs.objects["c1"]
    assert isinstance(run_obs.state, RunState)
    raw_map = native.PublicMap.model_validate_json(
        '{"bosses":[{"name":"首领","definition_id":"ENCOUNTER.BOSS"}],'
        '"elite_pool":[{"name":"精英","definition_id":"ENCOUNTER.ELITE"}],"nodes":['
        '{"position":"map:0:0","room_type":"ancient","children":["map:1:0"]},'
        '{"position":"map:1:0","room_type":"boss","children":[]}],'
        '"legal_destinations":["map:1:0"]}'
    )
    upgrade = native.UpgradeUnavailable(status=native.UpgradeStatus.UNAVAILABLE)
    map_obs = run_obs.model_copy(
        update={
            "state": run_obs.state.model_copy(
                update={
                    "screen": native.RunScreen.MAP,
                    "deck": ("c1",),
                    "progress": run_obs.state.progress.model_copy(
                        update={"position": "map:0:0", "room_type": "ancient"}
                    ),
                }
            ),
            "objects": {**run_obs.objects, "c1": combat_card},
            "descriptions": {**run_obs.descriptions, "c1": "造成3点伤害。"},
            "upgrades": {"c1": upgrade},
            "map": raw_map,
        }
    )
    r_ctx = Context(DecisionOwner.RUN)
    r_ctx.append_task(RunActInput(), map_obs)
    map_view = json.loads(r_ctx.model_input()[-1].text)["observation"]
    assert map_view["deck"][0]["text"] == "造成3点伤害。"
    assert "upgrade" not in map_view["deck"][0]
    assert "deck_upgrades" not in map_view
    assert "map_stretches" in map_view
    assert "stretches" not in map_view["map"]

    # Entering REST delivers deck_upgrades once without re-emitting unchanged deck.
    rest_obs = map_obs.model_copy(
        update={"state": map_obs.state.model_copy(update={"screen": native.RunScreen.REST})}
    )
    r_ctx.append_task(RunActInput(), rest_obs)
    rest1_view = json.loads(r_ctx.model_input()[-1].text)["observation"]
    assert "deck" not in rest1_view
    assert "map_stretches" not in rest1_view
    assert rest1_view["deck_upgrades"] == [
        {"id": "CARD.ONE", "name": "牌", "upgrade": {"status": "unavailable"}}
    ]

    # Leaving REST to MAP and entering a second REST re-emits neither deck nor deck_upgrades.
    r_ctx.append_task(RunActInput(), map_obs)
    back_to_map = json.loads(r_ctx.model_input()[-1].text)["observation"]
    assert "deck" not in back_to_map
    assert "deck_upgrades" not in back_to_map

    r_ctx.append_task(RunActInput(), rest_obs)
    rest2_view = json.loads(r_ctx.model_input()[-1].text)["observation"]
    assert "deck" not in rest2_view
    assert "deck_upgrades" not in rest2_view

    # 2. Legacy state-format.md without '## Combat fields' stays compatible.
    class LegacyPrompts:
        def read(self, name: str) -> MaterialText:
            assert name == "state-format"
            return MaterialText.create(
                "prompt:state-format",
                "Common.\n## Deck reward fields\nDeck. `notes` shows the strategy notes.\n",
            )

    legacy = LegacyPrompts()
    assert state_format_prompt(legacy, deck_fields=False, minimal=False).body == "Common."
    assert state_format_prompt(legacy, deck_fields=False, minimal=True).body == "Common."
    assert (
        state_format_prompt(legacy, deck_fields=True, minimal=False).body
        == "Common.\n## Deck reward fields\nDeck. `notes` shows the strategy notes.\n"
    )
    assert (
        state_format_prompt(legacy, deck_fields=True, minimal=True).body
        == "Common.\n## Deck reward fields\nDeck.\n"
    )
