import asyncio
import json
from pathlib import Path

import httpx2 as httpx
from pydantic import MISSING
from test_combat import reply
from test_mod_client import RUN
from test_responses import configuration
from test_run import RunHTTP

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.context.models import RunProjectedResult
from sts2_harness.decisions import ActionKind, ActionProposal, ActionStep, ActTask
from sts2_harness.execution import Executed, Execution
from sts2_harness.execution.recovery import Interrupted, ToolRecoveryBudget
from sts2_harness.game import LiveGame
from sts2_harness.journal_models import ShopReviewArchiveData, archive_data
from sts2_harness.llm.client import Llm
from sts2_harness.note_values import NotesState
from sts2_harness.notes import Notes
from sts2_harness.results import (
    Reason,
    ReasonCode,
    Rejected,
    ShopReviewData,
    ShopReviewTrigger,
    Suggestion,
)
from sts2_harness.run import RunAgent
from sts2_harness.shop_review import review_shop_proposal
from sts2_harness.tools import ToolCatalog


def _shop_observation(
    *,
    gold: int = 220,
    deck_size: int = 32,
    empty_potion_slots: int = 1,
    owned_potions: int = 1,
    owned_potion_usable: bool = False,
    act: int = 3,
    acts: int = 3,
    with_curse: bool = False,
    curse_ethereal: bool = False,
    curse_removable: bool = True,
    curse_upper_case: bool = False,
    later_shop: bool | None = None,
    with_relic: bool = True,
    relic_price: int = 160,
    removal_price: int | None = 100,
    card_prices: tuple[int, ...] = (75, 50),
    potion_prices: tuple[int, ...] = (60, 55),
    card_enabled: bool = True,
    node_id: str = "node:shop:1",
) -> native.Observation:
    base = native.Observation.model_validate_json(RUN)
    assert isinstance(base.state, native.RunState)
    objects: dict[str, native.ObjectEntry] = dict(base.objects)
    deck: list[str] = []
    for index in range(deck_size):
        ref = f"deck:{index}"
        is_curse = with_curse and index == 0
        keywords: tuple[str, ...] = ("unplayable",) if is_curse else ()
        if is_curse and curse_ethereal:
            keywords = ("Ethereal" if curse_upper_case else "ethereal", "unplayable")
        card_type = ("CURSE" if curse_upper_case else "curse") if is_curse else "attack"
        objects[ref] = native.CardEntry(
            definition_id="CARD.TEST_CURSE" if is_curse else f"CARD.TEST_{index}",
            name="Test Curse" if is_curse else f"Test Card {index}",
            upgrades=0,
            card_type=card_type,
            card_pool="CARD_POOL.CURSE_CARD_POOL" if is_curse else "CARD_POOL.TEST",
            rarity="curse" if is_curse else "common",
            is_upgradable=False,
            is_removable=curse_removable if is_curse else True,
            keywords=keywords,
            should_retain_this_turn=False,
            exhaust_on_next_play=False,
            has_turn_end_in_hand_effect=False,
            enchantment=None,
            affliction=None,
            cost=native.ResourceCosts(energy=None if is_curse else 1, stars=native.CostSymbol.NONE),
            kind=native.ObjectKind.CARD,
        )
        deck.append(ref)

    potions: list[str] = []
    for idx in range(owned_potions):
        ref = f"pot:owned:{idx}"
        objects[ref] = native.PotionEntry(
            definition_id=f"POTION.OWNED_{idx}",
            name=f"Owned Potion {idx}",
            usable=owned_potion_usable,
            needs_target=False,
            target_type="self",
            usage="any_time" if owned_potion_usable else "combat_only",
            kind=native.ObjectKind.POTION,
        )
        potions.append(ref)

    offers: list[native.Offer] = []
    actions: list[native.Action] = [
        native.Action(
            ref="close",
            label="Close",
            enabled=True,
            operation=native.ActionOperation.CLOSE_SHOP,
        )
    ]

    if with_relic:
        objects["shop_relic:1"] = native.RelicEntry(
            definition_id="RELIC.TEST_SHOP",
            name="Shop Relic",
            status=native.RelicStatus.NORMAL,
            counter=None,
            is_melted=False,
            kind=native.ObjectKind.RELIC,
        )
        offers.append(
            native.Offer(
                ref="offer:relic:1",
                kind=native.OfferKind.RELIC,
                contents=("shop_relic:1",),
                actions=("buy_relic_1",),
                price=relic_price,
                stocked=True,
            )
        )
        actions.append(
            native.Action(
                ref="buy_relic_1",
                label="Buy Relic",
                enabled=gold >= relic_price,
                subject="offer:relic:1",
            )
        )

    if removal_price is not None:
        offers.append(
            native.Offer(
                ref="offer:remove",
                kind=native.OfferKind.SERVICE,
                contents=(),
                actions=("buy_remove",),
                price=removal_price,
                stocked=True,
            )
        )
        actions.append(
            native.Action(
                ref="buy_remove",
                label="Card Removal",
                enabled=gold >= removal_price,
                subject="offer:remove",
            )
        )

    for idx, price in enumerate(card_prices, 1):
        obj_ref = f"shop_card:{idx}"
        act_ref = f"buy_card_{idx}"
        objects[obj_ref] = native.CardEntry(
            definition_id=f"CARD.SHOP_{idx}",
            name=f"Shop Card {idx}",
            upgrades=0,
            card_type="skill",
            card_pool="CARD_POOL.TEST",
            rarity="uncommon",
            is_upgradable=True,
            is_removable=True,
            keywords=(),
            should_retain_this_turn=False,
            exhaust_on_next_play=False,
            has_turn_end_in_hand_effect=False,
            enchantment=None,
            affliction=None,
            cost=native.ResourceCosts(energy=1, stars=native.CostSymbol.NONE),
            kind=native.ObjectKind.CARD,
        )
        offers.append(
            native.Offer(
                ref=f"offer:card:{idx}",
                kind=native.OfferKind.CARD,
                contents=(obj_ref,),
                actions=(act_ref,),
                price=price,
                stocked=True,
            )
        )
        actions.append(
            native.Action(
                ref=act_ref,
                label=f"Buy Card {idx}",
                enabled=card_enabled and gold >= price,
                subject=f"offer:card:{idx}",
            )
        )

    for idx, price in enumerate(potion_prices, 1):
        obj_ref = f"shop_pot:{idx}"
        act_ref = f"buy_pot_{idx}"
        objects[obj_ref] = native.PotionEntry(
            definition_id=f"POTION.SHOP_{idx}",
            name=f"Shop Potion {idx}",
            usable=True,
            needs_target=False,
            target_type="self",
            usage="combat_only",
            kind=native.ObjectKind.POTION,
        )
        offers.append(
            native.Offer(
                ref=f"offer:pot:{idx}",
                kind=native.OfferKind.POTION,
                contents=(obj_ref,),
                actions=(act_ref,),
                price=price,
                stocked=True,
            )
        )
        actions.append(
            native.Action(
                ref=act_ref,
                label=f"Buy Potion {idx}",
                enabled=gold >= price and empty_potion_slots > 0,
                subject=f"offer:pot:{idx}",
            )
        )

    public_map: native.PublicMap | object = MISSING
    if later_shop is not None:
        next_type = "shop" if later_shop else "restsite"
        public_map = native.PublicMap(
            nodes=(
                native.MapNode(position="map:0:1", room_type="shop", children=("map:0:2",)),
                native.MapNode(position="map:0:2", room_type=next_type, children=("map:0:3",)),
                native.MapNode(position="map:0:3", room_type="boss", children=()),
            ),
            legal_destinations=("map:0:2",),
            bosses=(native.NamedDefinition(name="Boss", definition_id="ENCOUNTER.BOSS"),),
        )

    state = base.state.model_copy(
        update={
            "screen": native.RunScreen.SHOP,
            "progress": base.state.progress.model_copy(
                update={
                    "act": act,
                    "acts": acts,
                    "floor": 45 if act == acts else 20,
                    "position": "map:0:1" if later_shop is not None else None,
                }
            ),
            "player": base.state.player.model_copy(
                update={
                    "gold": gold,
                    "potion_slot_count": owned_potions + empty_potion_slots,
                    "empty_potion_slot_count": empty_potion_slots,
                }
            ),
            "deck": tuple(deck),
            "potions": tuple(potions),
            "offers": tuple(offers),
            "actions": tuple(actions),
            "selection": None,
        }
    )
    return base.model_copy(
        update={
            "location": base.location.model_copy(update={"node_id": node_id}),
            "state": state,
            "objects": objects,
            "map": public_map,
        }
    )


def test_shop_review_triggers_and_counterfactual_guards() -> None:
    # 1. Ordinary expensive/multi-card purchases without removable curses do not false-trigger.
    obs = _shop_observation(gold=220, deck_size=32, relic_price=160, removal_price=100)
    proposal = ActionProposal((ActionStep(ActionKind.INTERACT, "buy_card_1"),))
    assert review_shop_proposal(obs, proposal) is None

    multi_card = ActionProposal(
        (
            ActionStep(ActionKind.INTERACT, "buy_card_1"),
            ActionStep(ActionKind.INTERACT, "buy_card_2"),
        )
    )
    assert (
        review_shop_proposal(
            _shop_observation(gold=200, deck_size=30, with_relic=False, card_prices=(45, 45)),
            multi_card,
        )
        is None
    )

    # A potion offer disabled even while an empty slot already exists (e.g., Sozu) is not counted
    # as purchasable merely because another potion was discarded earlier in the batch.
    blocked_pot = _shop_observation(
        gold=200,
        deck_size=30,
        owned_potions=1,
        empty_potion_slots=1,
        potion_prices=(50,),
        with_curse=True,
        removal_price=75,
    )
    assert isinstance(blocked_pot.state, native.RunState)
    blocked_actions = tuple(
        a.model_copy(update={"enabled": False}) if a.ref == "buy_potion_1" else a
        for a in blocked_pot.state.actions
    )
    blocked_pot = blocked_pot.model_copy(
        update={"state": blocked_pot.state.model_copy(update={"actions": blocked_actions})}
    )
    discard_then_blocked = ActionProposal(
        (
            ActionStep(ActionKind.DISCARD_POTION, "pot:1"),
            ActionStep(ActionKind.INTERACT, "buy_potion_1"),
        )
    )
    assert review_shop_proposal(blocked_pot, discard_then_blocked) is None

    # 2. Trailing over-budget / duplicate / invalid steps cannot bypass curse-skip review.
    for trailing in (
        ActionStep(ActionKind.INTERACT, "buy_relic_1"),  # 75 + 160 > 200 over-budget
        ActionStep(ActionKind.INTERACT, "buy_card_1"),  # duplicate offer
        ActionStep(ActionKind.INTERACT, "missing_ref"),  # invalid trailing ref
    ):
        bypass = ActionProposal((ActionStep(ActionKind.INTERACT, "buy_card_1"), trailing))
        bypass_review = review_shop_proposal(
            _shop_observation(gold=200, deck_size=32, with_curse=True), bypass
        )
        assert bypass_review is not None
        assert ShopReviewTrigger.SKIPPED_CURSE_REMOVAL in bypass_review.triggers
        assert bypass_review.proposed_spend == 75

    # Disabled buy or post-close buy is not counted as an executable purchase.
    assert (
        review_shop_proposal(
            _shop_observation(gold=200, deck_size=32, with_curse=True, card_enabled=False),
            ActionProposal((ActionStep(ActionKind.INTERACT, "buy_card_1"),)),
        )
        is None
    )
    assert (
        review_shop_proposal(
            _shop_observation(gold=200, deck_size=32, act=2, with_curse=True, later_shop=True),
            ActionProposal(
                (
                    ActionStep(ActionKind.INTERACT, "close"),
                    ActionStep(ActionKind.INTERACT, "buy_card_1"),
                )
            ),
        )
        is None
    )

    # 3. Buying relic + card + removal (removal last) does not false-trigger.
    good_bundle = ActionProposal(
        (
            ActionStep(ActionKind.INTERACT, "buy_relic_1"),
            ActionStep(ActionKind.INTERACT, "buy_card_1"),
            ActionStep(ActionKind.INTERACT, "buy_remove"),
        )
    )
    assert review_shop_proposal(_shop_observation(gold=360, deck_size=35), good_bundle) is None

    # 4. Buying relic + cheap leftover card with curse in deck does not trigger
    # when remaining + non-relic spend cannot afford removal.
    curse_obs = _shop_observation(
        gold=202,
        deck_size=36,
        with_curse=True,
        relic_price=162,
        removal_price=100,
        card_prices=(26,),
    )
    relic_plus_cheap = ActionProposal(
        (
            ActionStep(ActionKind.INTERACT, "buy_relic_1"),
            ActionStep(ActionKind.INTERACT, "buy_card_1"),
        )
    )
    assert review_shop_proposal(curse_obs, relic_plus_cheap) is None

    # 5. Buying potion while skipping removable non-Ethereal curse removal triggers
    # (case-insensitive card_type/keywords).
    curse_pot_obs = _shop_observation(
        gold=170,
        deck_size=34,
        with_curse=True,
        curse_upper_case=True,
        with_relic=False,
        removal_price=100,
    )
    pot_only = ActionProposal((ActionStep(ActionKind.INTERACT, "buy_pot_1"),))
    curse_review = review_shop_proposal(curse_pot_obs, pot_only)
    assert curse_review is not None
    assert ShopReviewTrigger.SKIPPED_CURSE_REMOVAL in curse_review.triggers
    assert len(curse_review.removable_non_ethereal_curses) == 1

    # 6. Ethereal (case-insensitive) or unremovable curse does not trigger SKIPPED_CURSE_REMOVAL
    eth_obs = _shop_observation(
        gold=170,
        deck_size=24,
        with_curse=True,
        curse_ethereal=True,
        curse_upper_case=True,
        with_relic=False,
        removal_price=100,
    )
    assert review_shop_proposal(eth_obs, pot_only) is None
    unrem_obs = _shop_observation(
        gold=170,
        deck_size=24,
        with_curse=True,
        curse_removable=False,
        with_relic=False,
        removal_price=100,
    )
    assert review_shop_proposal(unrem_obs, pot_only) is None

    # 7. Step-order potion slot checks
    full_belt_obs = _shop_observation(
        gold=200,
        deck_size=22,
        empty_potion_slots=0,
        owned_potions=2,
        owned_potion_usable=False,
        with_relic=False,
    )
    # Buying before discarding fails at step 1 -> triggers.
    buy_then_discard = ActionProposal(
        (
            ActionStep(ActionKind.INTERACT, "buy_pot_1"),
            ActionStep(ActionKind.DISCARD_POTION, "pot:owned:0"),
        )
    )
    bad_order_review = review_shop_proposal(full_belt_obs, buy_then_discard)
    assert bad_order_review is not None
    assert ShopReviewTrigger.POTION_WITHOUT_FREE_SLOT in bad_order_review.triggers

    # Discarding an owned potion first frees a slot -> no trigger.
    discard_then_buy = ActionProposal(
        (
            ActionStep(ActionKind.DISCARD_POTION, "pot:owned:0"),
            ActionStep(ActionKind.INTERACT, "buy_pot_1"),
        )
    )
    assert review_shop_proposal(full_belt_obs, discard_then_buy) is None

    # Buying 2 potions after discarding 1 with 0 empty slots -> second buy triggers.
    discard_then_two = ActionProposal(
        (
            ActionStep(ActionKind.DISCARD_POTION, "pot:owned:0"),
            ActionStep(ActionKind.INTERACT, "buy_pot_1"),
            ActionStep(ActionKind.INTERACT, "buy_pot_2"),
        )
    )
    two_review = review_shop_proposal(full_belt_obs, discard_then_two)
    assert two_review is not None
    assert ShopReviewTrigger.POTION_WITHOUT_FREE_SLOT in two_review.triggers

    # 9. Final-act last shop: exiting with unspent gold triggers, but partial in-shop steps do not.
    last_shop_obs = _shop_observation(
        gold=260, deck_size=25, with_curse=True, act=3, acts=3, later_shop=False
    )
    leave_only = ActionProposal((ActionStep(ActionKind.INTERACT, "close"),))
    last_review = review_shop_proposal(last_shop_obs, leave_only)
    assert last_review is not None
    assert ShopReviewTrigger.FINAL_ACT_LAST_SHOP_UNSPENT in last_review.triggers
    assert ShopReviewTrigger.SKIPPED_CURSE_REMOVAL in last_review.triggers
    assert last_review.later_marked_shop_reachable is False

    # Partial non-closing steps must NOT false-trigger or consume the review guard.
    for partial in (
        ActionProposal((ActionStep(ActionKind.INTERACT, "buy_remove"),)),
        ActionProposal((ActionStep(ActionKind.INTERACT, "buy_relic_1"),)),
        ActionProposal((ActionStep(ActionKind.DISCARD_POTION, "pot:owned:0"),)),
    ):
        assert review_shop_proposal(last_shop_obs, partial) is None

    earlier_shop_obs = _shop_observation(gold=180, deck_size=25, act=3, acts=3, later_shop=True)
    assert review_shop_proposal(earlier_shop_obs, leave_only) is None
    act2_last_obs = _shop_observation(gold=180, deck_size=25, act=2, acts=3, later_shop=False)
    assert review_shop_proposal(act2_last_obs, leave_only) is None

    # 10. Journal archive round-trip
    archived = archive_data(
        RunProjectedResult(
            outcome=Rejected(
                reason=Reason(code=ReasonCode.SHOP_REVIEW_REQUIRED, message="review"),
                suggested_actions=(Suggestion(message="submit final"),),
            ),
            observation=None,
            data=last_review,
        )
    )
    assert isinstance(archived, ShopReviewArchiveData)
    assert archived.value == last_review


def test_run_agent_reviews_high_risk_shop_once_without_mutating_notes_or_budget(
    tmp_path: Path,
) -> None:
    shop_obs = _shop_observation(
        gold=220, deck_size=34, with_curse=True, relic_price=160, removal_price=100
    )
    notes = Notes(NotesState(core=("CARD.TEST_1",), plan="Initial plan."))
    first_call = {
        "steps": [{"kind": "interact", "action": "buy_card_1"}],
        "notes": {"plan": "Card plan."},
    }
    second_call = {
        "steps": [{"kind": "interact", "action": "buy_relic_1"}],
        "notes": {"plan": "Relic plan."},
    }
    http = RunHTTP(
        [
            reply(("shop-1", "run_act", json.dumps(first_call))),
            reply(("shop-2", "run_act", json.dumps(second_call))),
        ]
    )
    http.observation = shop_obs
    budget = ToolRecoveryBudget()
    budget.record_failure()
    assert budget.failures == 1

    def model_response(request: httpx.Request) -> httpx.Response:
        if len(http.inputs) == 1:
            # Before the second request: notes untouched, recovery failure count preserved at 1.
            assert notes.read().plan == "Initial plan."
            assert budget.failures == 1
            assert http.actions == []
        return http.model(request)

    async def scenario() -> None:
        async with (
            ModClient("http://mod", transport=httpx.MockTransport(http.mod)) as client,
            Llm(configuration(tmp_path), transport=httpx.MockTransport(model_response)) as model,
        ):
            execution = Execution(
                LiveGame(client, namespace="shop", game_instance_id="game", run_id="run"),
                game_instance_id="game",
                run_id="run",
                recovery=budget,
            )
            tools = ToolCatalog(
                native.DecisionOwner.RUN,
                observe=execution.observe,
                inspect=execution.inspect,
                catalog=execution.catalog,
                notes=notes,
            )
            agent = RunAgent(lambda: model, tools, budget)
            route = native.RouteKey.model_validate(shop_obs.location.model_dump())
            assert isinstance(await execution.run_unit(agent, ActTask(route)), Executed)
        assert budget.failures == 0
        assert len(http.inputs) == 2
        assert len(http.actions) == 1
        assert isinstance(http.actions[0].step, native.Interact)
        assert http.actions[0].step.action == "buy_relic_1"
        assert notes.read().plan == "Relic plan."

        second_request_items = http.inputs[1]["input"]
        assert isinstance(second_request_items, list)
        tool_outputs: list[RunProjectedResult] = []
        for item in second_request_items:
            if isinstance(item, dict) and item.get("type") == "function_call_output":
                raw_output = item.get("output")
                if isinstance(raw_output, str):
                    tool_outputs.append(RunProjectedResult.model_validate_json(raw_output))
        assert len(tool_outputs) == 1
        assert isinstance(tool_outputs[0].outcome, Rejected)
        assert tool_outputs[0].outcome.reason.code is ReasonCode.SHOP_REVIEW_REQUIRED
        assert isinstance(tool_outputs[0].data, ShopReviewData)
        assert ShopReviewTrigger.SKIPPED_CURSE_REMOVAL in tool_outputs[0].data.triggers

    asyncio.run(scenario())


def test_run_agent_executes_unchanged_shop_proposal_on_second_call_without_looping(
    tmp_path: Path,
) -> None:
    shop_obs = _shop_observation(
        gold=220, deck_size=34, with_curse=True, relic_price=160, removal_price=100
    )
    notes = Notes(NotesState())
    same_call = {"steps": [{"kind": "interact", "action": "buy_card_1"}]}
    http = RunHTTP(
        [
            reply(("shop-1", "run_act", json.dumps(same_call))),
            reply(("shop-2", "run_act", json.dumps(same_call))),
        ]
    )
    http.observation = shop_obs

    async def scenario() -> None:
        budget = ToolRecoveryBudget()
        async with (
            ModClient("http://mod", transport=httpx.MockTransport(http.mod)) as client,
            Llm(configuration(tmp_path), transport=httpx.MockTransport(http.model)) as model,
        ):
            execution = Execution(
                LiveGame(client, namespace="shop", game_instance_id="game", run_id="run"),
                game_instance_id="game",
                run_id="run",
                recovery=budget,
            )
            tools = ToolCatalog(
                native.DecisionOwner.RUN,
                observe=execution.observe,
                inspect=execution.inspect,
                catalog=execution.catalog,
                notes=notes,
            )
            agent = RunAgent(lambda: model, tools, budget)
            route = native.RouteKey.model_validate(shop_obs.location.model_dump())
            assert isinstance(await execution.run_unit(agent, ActTask(route)), Executed)
        assert budget.failures == 0
        assert len(http.inputs) == 2
        assert len(http.actions) == 1
        assert isinstance(http.actions[0].step, native.Interact)
        assert http.actions[0].step.action == "buy_card_1"

    asyncio.run(scenario())


def test_run_agent_non_triggering_shop_executes_in_one_call(tmp_path: Path) -> None:
    shop_obs = _shop_observation(gold=220, deck_size=34, relic_price=160, removal_price=100)
    notes = Notes(NotesState())
    relic_call = {"steps": [{"kind": "interact", "action": "buy_relic_1"}]}
    http = RunHTTP([reply(("shop-1", "run_act", json.dumps(relic_call)))])
    http.observation = shop_obs

    async def scenario() -> None:
        budget = ToolRecoveryBudget()
        async with (
            ModClient("http://mod", transport=httpx.MockTransport(http.mod)) as client,
            Llm(configuration(tmp_path), transport=httpx.MockTransport(http.model)) as model,
        ):
            execution = Execution(
                LiveGame(client, namespace="shop", game_instance_id="game", run_id="run"),
                game_instance_id="game",
                run_id="run",
                recovery=budget,
            )
            tools = ToolCatalog(
                native.DecisionOwner.RUN,
                observe=execution.observe,
                inspect=execution.inspect,
                catalog=execution.catalog,
                notes=notes,
            )
            agent = RunAgent(lambda: model, tools, budget)
            route = native.RouteKey.model_validate(shop_obs.location.model_dump())
            assert isinstance(await execution.run_unit(agent, ActTask(route)), Executed)
        assert budget.failures == 0
        assert len(http.inputs) == 1
        assert len(http.actions) == 1
        assert isinstance(http.actions[0].step, native.Interact)
        assert http.actions[0].step.action == "buy_relic_1"

    asyncio.run(scenario())


def test_run_agent_reports_role_changed_instead_of_stale_shop_review(tmp_path: Path) -> None:
    shop_obs = _shop_observation(gold=220, deck_size=34, relic_price=160, removal_price=100)
    moved_obs = _shop_observation(
        gold=220, deck_size=34, relic_price=160, removal_price=100, node_id="node:shop:2"
    )
    notes = Notes(NotesState(plan="Before move."))
    card_call = {
        "steps": [{"kind": "interact", "action": "buy_card_1"}],
        "notes": {"plan": "Should not write."},
    }
    http = RunHTTP([reply(("shop-1", "run_act", json.dumps(card_call)))])
    http.observation = shop_obs

    def model_response(request: httpx.Request) -> httpx.Response:
        # Simulate the game moving to another node before the model reply arrives.
        http.observation = moved_obs
        return http.model(request)

    async def scenario() -> None:
        budget = ToolRecoveryBudget()
        async with (
            ModClient("http://mod", transport=httpx.MockTransport(http.mod)) as client,
            Llm(configuration(tmp_path), transport=httpx.MockTransport(model_response)) as model,
        ):
            execution = Execution(
                LiveGame(client, namespace="shop", game_instance_id="game", run_id="run"),
                game_instance_id="game",
                run_id="run",
                recovery=budget,
            )
            tools = ToolCatalog(
                native.DecisionOwner.RUN,
                observe=execution.observe,
                inspect=execution.inspect,
                catalog=execution.catalog,
                notes=notes,
            )
            agent = RunAgent(lambda: model, tools, budget)
            route = native.RouteKey.model_validate(shop_obs.location.model_dump())
            outcome = await execution.run_unit(agent, ActTask(route))
            assert isinstance(outcome, Interrupted)
            assert outcome.reason == Reason(
                code=ReasonCode.ROLE_CHANGED,
                message="The action route changed; choose the current role again.",
            )
        assert notes.read().plan == "Before move."
        assert http.actions == []
        assert len(http.inputs) == 1

    asyncio.run(scenario())
