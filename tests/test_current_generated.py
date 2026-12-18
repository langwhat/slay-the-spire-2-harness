import json

import pytest
from test_mod_client import COMBAT

from sts2_harness.client.models import (
    CombatState,
    CostSymbol,
    DecisionOwner,
    GeneratedCard,
    MechanismKind,
    MechanismView,
    NamedDefinition,
    Observation,
    Power,
    ResourceCosts,
)
from sts2_harness.context import CombatActInput, Context, QueryToolResult, ReadCompleted
from sts2_harness.llm.messages import ToolCall
from sts2_harness.note_values import NotesView

POWER = "POWER.WITHERING_PRESENCE_POWER"
BASE_RULE = "Base card · Wither (CARD.WITHER) · Status, Unplayable; deal 3 unpowered damage"


def _battle(damage: int) -> Observation:
    base = Observation.model_validate_json(COMBAT)
    assert isinstance(base.state, CombatState)
    enemy = base.state.enemies[0]
    power = Power(name="Withering Presence", definition_id=POWER, amount=6, display_amount=1)
    preview = GeneratedCard(
        source=NamedDefinition(name=power.name, definition_id=POWER),
        card=base.generated["c1"][0].card.model_copy(
            update={
                "name": {3: "Wither", 6: "Wither+1", 9: "Wither+2"}[damage],
                "definition_id": "CARD.WITHER",
                "card_type": "status",
                "cost": ResourceCosts(energy=CostSymbol.NONE),
                "keywords": ("unplayable",),
                "text": f"Take {damage} damage.",
                "has_turn_end_in_hand_effect": True,
                "enchantment": None,
            }
        ),
    )
    rule = MechanismView(
        kind=MechanismKind.OTHER,
        name=power.name,
        definition_id=POWER,
        owner=enemy.ref,
        text=BASE_RULE,
    )
    return base.model_copy(
        update={
            "state": base.state.model_copy(
                update={"enemies": (enemy.model_copy(update={"powers": (power,)}),)}
            ),
            "generated": {enemy.ref: (preview, base.generated["c1"][0])},
            "mechanisms": (rule,),
        }
    )


@pytest.mark.parametrize(("damage", "name"), [(6, "Wither+1"), (9, "Wither+2")])
def test_generated_card_is_current_power_state_and_base_rule_stays_static(
    damage: int, name: str
) -> None:
    ctx = Context(DecisionOwner.COMBAT)
    base, upgraded = _battle(3), _battle(damage)
    ctx.append_task(CombatActInput(), base)
    first = json.loads(ctx.model_input()[-1].text)["observation"]
    assert first["mechanisms"][0]["text"] == BASE_RULE
    assert first["enemies"][0]["powers"][0]["current_generated"][0]["text"] == "Take 3 damage."
    assert [p["card"]["definition_id"] for p in first["generated"][0]["previews"]] == ["CARD.ONE"]

    ctx.append_tool_result(
        ToolCall("inspect", "combat_inspect", "{}"), QueryToolResult(ReadCompleted(), upgraded)
    )
    update = json.loads(ctx.model_input()[-1].text)["observation"]
    assert set(update) == {"enemies"}
    power = update["enemies"][0]["powers"][0]
    assert (power["amount"], power["display_amount"]) == (6, 1)
    (card,) = power["current_generated"]
    assert (card["id"], card["name"], card["text"]) == (
        "CARD.WITHER",
        name,
        f"Take {damage} damage.",
    )
    assert card["has_turn_end_in_hand_effect"]
    assert len(upgraded.generated["e1"]) == 2

    ctx.begin_group(upgraded, NotesView())
    ctx.append_task(CombatActInput(), upgraded)
    ctx.finish_group()
    candidate = ctx.compaction_candidate()
    ctx.validate_compaction(candidate)
    ctx.install_compaction(candidate)
    baseline = json.loads(ctx.model_input()[0].text)["context_baseline"]["observation"]
    assert baseline["enemies"] == update["enemies"]
    assert baseline["generated"] == first["generated"]
    assert baseline["mechanisms"] == first["mechanisms"]

    ctx.append_task(CombatActInput(), base)
    assert json.loads(ctx.model_input()[-1].text)["observation"]["enemies"] == first["enemies"]
    ctx.append_task(CombatActInput(), base.model_copy(update={"generated": {}}))
    cleared = json.loads(ctx.model_input()[-1].text)["observation"]
    assert "current_generated" not in cleared["enemies"][0]["powers"][0]


def test_identical_enemies_keep_independent_current_previews_after_compaction() -> None:
    battle = _battle(3)
    assert isinstance(battle.state, CombatState)
    enemy = battle.state.enemies[0]
    other = enemy.model_copy(update={"ref": "e2"})
    obs = battle.model_copy(
        update={
            "state": battle.state.model_copy(update={"enemies": (enemy, other)}),
            "generated": {
                enemy.ref: battle.generated[enemy.ref],
                other.ref: _battle(6).generated[enemy.ref],
            },
        }
    )
    ctx = Context(DecisionOwner.COMBAT)
    ctx.begin_group(obs, NotesView())
    ctx.append_task(CombatActInput(), obs)
    ctx.finish_group()
    ctx.install_compaction(ctx.compaction_candidate())
    baseline = json.loads(ctx.model_input()[0].text)["context_baseline"]["observation"]
    assert {
        e["ref"]: e["powers"][0]["current_generated"][0]["text"] for e in baseline["enemies"]
    } == {"e1": "Take 3 damage.", "e2": "Take 6 damage."}


@pytest.mark.parametrize(
    "case", ["duplicate", "other_power", "other_card", "no_text", "two_powers"]
)
def test_unverified_previews_stay_in_catalog(case: str) -> None:
    battle = _battle(9)
    assert isinstance(battle.state, CombatState)
    enemy = battle.state.enemies[0]
    preview = battle.generated[enemy.ref][0]
    if case == "other_power":
        preview = preview.model_copy(update={"source": NamedDefinition(name=preview.source.name)})
    if case == "other_card":
        preview = preview.model_copy(
            update={"card": preview.card.model_copy(update={"definition_id": "CARD.HANG"})}
        )
    if case == "no_text":
        preview = preview.model_copy(
            update={"card": preview.card.model_copy(update={"text": None})}
        )
    if case == "two_powers":
        enemy = enemy.model_copy(update={"powers": enemy.powers * 2})
    other = enemy.model_copy(update={"ref": "e2"})
    cards = (preview,) * (2 if case == "duplicate" else 1)
    obs = battle.model_copy(
        update={
            "state": battle.state.model_copy(update={"enemies": (enemy, other)}),
            "generated": {enemy.ref: cards},
        }
    )
    ctx = Context(DecisionOwner.COMBAT)
    ctx.append_task(CombatActInput(), obs)
    shown = json.loads(ctx.model_input()[-1].text)["observation"]
    assert len(shown["generated"][0]["previews"]) == len(cards)
    assert all("current_generated" not in p for e in shown["enemies"] for p in e["powers"])
