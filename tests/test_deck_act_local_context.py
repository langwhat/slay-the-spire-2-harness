import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx2 as httpx
import pytest
from pydantic import MISSING, JsonValue, TypeAdapter
from test_combat import reply
from test_lifecycle import terminal
from test_mod_client import CARD, RUN
from test_responses import configuration

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.context import Context
from sts2_harness.context.models import BaselineMessage, RunActContent, TaskMessage
from sts2_harness.decisions import (
    ActTask,
    BattleLocation,
    BattleReport,
    BattleResult,
    BoundaryValues,
    CombatHandoff,
)
from sts2_harness.deck_role import DeckAgent
from sts2_harness.execution import Executed, Execution
from sts2_harness.execution.recovery import Interrupted, ToolRecoveryBudget
from sts2_harness.game import LiveGame, RunEndReason
from sts2_harness.journal import DeckContextPolicy, Journal, Manifest, SessionMaterials
from sts2_harness.journal_models import (
    GuidanceText,
    ResultSnapshot,
    RunTaskSnapshot,
    TextSnapshot,
)
from sts2_harness.knowledge import MaterialRole, SubjectId
from sts2_harness.live_session import live_session
from sts2_harness.llm.client import Llm
from sts2_harness.materials import DocumentSource, FileDocuments
from sts2_harness.note_values import NotesState
from sts2_harness.notes import Notes
from sts2_harness.tools import ToolCatalog
from sts2_harness_eval import ModelAnchor, Reached, reach
from sts2_harness_eval.decision_cases import (
    AssistantEvent,
    DecisionCase,
    DecisionLabels,
    DecisionSource,
    DecisionVariant,
    DecisionVerdict,
    ResultEvent,
    TaskEvent,
)
from sts2_harness_eval.decision_extract import extract_case
from sts2_harness_eval.decision_replay import rebuild_case, sample_case


def _card(definition_id: str, name: str, *, energy: int = 1) -> native.CardEntry:
    base = native.CardEntry.model_validate_json(CARD)
    return base.model_copy(
        update={
            "definition_id": definition_id,
            "name": name,
            "cost": native.ResourceCosts(energy=energy),
        }
    )


def _reward_node(
    *,
    node_id: str,
    act: int,
    floor: int,
    stamp_seq: int,
    deck: tuple[str, ...],
    offer_ref: str,
    card_ref: str,
    card_id: str,
    card_name: str,
    with_gold: bool = False,
    map_position: str = "map:0:0",
) -> native.Observation:
    base = native.Observation.model_validate_json(RUN)
    assert isinstance(base.state, native.RunState)
    owned_objects: dict[str, native.ObjectEntry] = {
        "owned": _card("CARD.STRIKE", "Strike"),
        "relic-1": native.RelicEntry(
            kind=native.ObjectKind.RELIC,
            name="Burning Blood",
            definition_id="RELIC.BURNING_BLOOD",
            status=native.RelicStatus.NORMAL,
        ),
        "potion-1": native.PotionEntry(
            kind=native.ObjectKind.POTION,
            name="Fire Potion",
            definition_id="POTION.FIRE_POTION",
            usable=False,
            needs_target=False,
            target_type=None,
            usage=None,
        ),
        offer_ref: native.OfferEntry(kind=native.ObjectKind.OFFER, name="Card Reward"),
        card_ref: _card(card_id, card_name),
    }
    for extra in deck:
        if extra not in owned_objects:
            owned_objects[extra] = _card(f"CARD.{extra.upper()}", extra)
    descriptions: dict[str, str | None] = {
        "owned": "Deal 6 damage.",
        "relic-1": "Heal 6 HP at the end of combat.",
        "potion-1": "Deal 20 damage.",
        card_ref: f"Effect of {card_name}.",
    }
    for extra in deck:
        descriptions.setdefault(extra, f"Effect of {extra}.")
    offers: list[native.Offer] = []
    actions: list[native.Action] = []
    if with_gold:
        owned_objects["gold-offer"] = native.OfferEntry(
            kind=native.ObjectKind.OFFER, name="20 Gold"
        )
        offers.append(
            native.Offer(
                ref="gold-offer",
                kind=native.OfferKind.GOLD,
                contents=(),
                actions=("claim-gold",),
                requires_selection=False,
            )
        )
        actions.append(
            native.Action(
                ref="claim-gold",
                label="20 Gold",
                enabled=True,
                subject="gold-offer",
            )
        )
    offers.append(
        native.Offer(
            ref=offer_ref,
            kind=native.OfferKind.CARD,
            contents=(card_ref,),
            actions=(f"open-{offer_ref}",),
            requires_selection=True,
        )
    )
    actions.append(native.Action(ref=f"open-{offer_ref}", label="Choose a Card", enabled=True))
    actions.append(
        native.Action(
            ref="proceed",
            label="Continue",
            enabled=True,
            operation=native.ActionOperation.PROCEED,
        )
    )
    return base.model_copy(
        update={
            "game_language": "eng",
            "stamp": base.stamp.model_copy(update={"observation_sequence": stamp_seq}),
            "location": base.location.model_copy(update={"node_id": node_id}),
            "objects": owned_objects,
            "descriptions": descriptions,
            "mechanisms": (
                native.MechanismView(
                    kind=native.MechanismKind.OTHER,
                    name="Act Boss",
                    definition_id="ENCOUNTER.ACT_BOSS",
                    owner="act_boss:ENCOUNTER.ACT_BOSS",
                    text="Hits hard every 3 turns.",
                ),
            ),
            "state": base.state.model_copy(
                update={
                    "screen": native.RunScreen.REWARDS,
                    "progress": base.state.progress.model_copy(
                        update={
                            "act": act,
                            "acts": 3,
                            "floor": floor,
                            "room_type": "monster",
                            "position": map_position,
                        }
                    ),
                    "deck": deck,
                    "relics": ("relic-1",),
                    "potions": ("potion-1",),
                    "offers": tuple(offers),
                    "actions": tuple(actions),
                    "selection": None,
                }
            ),
            "map": native.PublicMap(
                bosses=(
                    native.NamedDefinition(name="Act Boss", definition_id="ENCOUNTER.ACT_BOSS"),
                ),
                nodes=(
                    native.MapNode(position="map:0:0", room_type="monster", children=("map:1:0",)),
                    native.MapNode(position="map:1:0", room_type="monster", children=("map:2:0",)),
                    native.MapNode(
                        position="map:2:0",
                        room_type="event",
                        children=(),
                    ),
                ),
                legal_destinations=None,
            ),
        }
    )


def _adding_selection_node(
    *,
    node_id: str,
    act: int,
    floor: int,
    stamp_seq: int,
    deck: tuple[str, ...],
    card_ref: str,
    card_id: str,
    card_name: str,
) -> native.Observation:
    base = _reward_node(
        node_id=node_id,
        act=act,
        floor=floor,
        stamp_seq=stamp_seq,
        deck=deck,
        offer_ref="unused",
        card_ref=card_ref,
        card_id=card_id,
        card_name=card_name,
        map_position="map:2:0",
    )
    assert isinstance(base.state, native.RunState)
    objects = {ref: obj for ref, obj in base.objects.items() if ref != "unused"}
    return base.model_copy(
        update={
            "input_readiness": native.InputReadiness.SELECTION,
            "objects": objects,
            "state": base.state.model_copy(
                update={
                    "screen": native.RunScreen.SELECTION,
                    "progress": base.state.progress.model_copy(update={"room_type": "event"}),
                    "offers": (),
                    "actions": (),
                    "selection": native.Selection(
                        prompt="Choose a card to add.",
                        source=None,
                        min=0,
                        max=1,
                        candidates=(card_ref,),
                        selected=(),
                    ),
                }
            ),
        }
    )


def _open_offer(obs: native.Observation, offer_ref: str) -> native.Observation:
    assert isinstance(obs.state, native.RunState)
    offer = next(item for item in obs.state.offers if item.ref == offer_ref)
    return obs.model_copy(
        update={
            "stamp": obs.stamp.model_copy(
                update={"observation_sequence": obs.stamp.observation_sequence + 1}
            ),
            "input_readiness": native.InputReadiness.SELECTION,
            "state": obs.state.model_copy(
                update={
                    "selection": native.Selection(
                        prompt="Choose a card",
                        source=None,
                        min=0,
                        max=1,
                        candidates=offer.contents,
                        selected=(),
                        offer_ref=offer_ref,
                    )
                }
            ),
        }
    )


def _map_note_node(
    *,
    node_id: str,
    act: int,
    floor: int,
    stamp_seq: int,
    deck: tuple[str, ...],
) -> native.Observation:
    base = _reward_node(
        node_id=node_id,
        act=act,
        floor=floor,
        stamp_seq=stamp_seq,
        deck=deck,
        offer_ref="unused",
        card_ref="unused-card",
        card_id="CARD.UNUSED",
        card_name="Unused",
        map_position="map:0:0",
    )
    assert isinstance(base.state, native.RunState)
    objects = {
        ref: obj for ref, obj in base.objects.items() if ref not in ("unused", "unused-card")
    }
    return base.model_copy(
        update={
            "objects": objects,
            "state": base.state.model_copy(
                update={
                    "screen": native.RunScreen.EVENT,
                    "progress": base.state.progress.model_copy(update={"room_type": "event"}),
                    "offers": (),
                    "actions": (
                        native.Action(ref="event-opt-1", label="Option 1", enabled=True),
                        native.Action(ref="event-opt-2", label="Option 2", enabled=True),
                    ),
                    "selection": None,
                }
            ),
        }
    )


@pytest.mark.parametrize("minimal", [False, True])
def test_act_local_deck_reuses_context_across_nodes_and_resets_on_act_change(
    tmp_path: Path, minimal: bool
) -> None:
    async def scenario() -> None:
        doc_boss_path = tmp_path / "boss.md"
        doc_boss_path.write_text("BOSS RULE: Block turn 3.", encoding="utf-8")
        doc_card2_path = tmp_path / "card2.md"
        doc_card2_path.write_text("CARD TWO GUIDE: Strong scaling.", encoding="utf-8")
        documents = FileDocuments(
            (
                DocumentSource(
                    "boss-guide",
                    "Boss Guide",
                    "Boss guidance",
                    doc_boss_path,
                    subjects=(SubjectId(category="encounter", definition_id="ENCOUNTER.ACT_BOSS"),),
                    auto_roles=(MaterialRole.RUN, MaterialRole.DECK),
                ),
                DocumentSource(
                    "card2-guide",
                    "Card Two Guide",
                    "Card two guidance",
                    doc_card2_path,
                    subjects=(SubjectId(category="card", definition_id="CARD.NODE_TWO"),),
                    auto_roles=(MaterialRole.DECK,),
                ),
            )
        )

        # Node 1 (Act 1, Floor 1): Gold + Card reward ("offer-1" / "card-1").
        # Then Run event node updates notes (in non-minimal mode).
        # Node 2 (Act 1, Floor 2): Gold + Card reward ("offer-2" / "card-2") -> reuses deck:1!
        # Node 3 (Act 1, Floor 3): Adding selection ("card-3"), reuses deck:1, checks stale ref.
        # Node 4 (Act 2, Floor 17): Card reward ("offer-4" / "card-4") -> resets to deck:2!
        current = _reward_node(
            node_id="act1-n1",
            act=1,
            floor=1,
            stamp_seq=1,
            deck=("owned",),
            offer_ref="offer-1",
            card_ref="card-1",
            card_id="CARD.NODE_ONE",
            card_name="Node One",
            with_gold=True,
            map_position="map:0:0",
        )
        claimed_gold_nodes: list[str | None] = []
        stage = "act1-n1"

        def mod(request: httpx.Request) -> httpx.Response:
            nonlocal current, stage
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={
                        "location": current.location.model_dump(mode="json"),
                        "presentation": None,
                        "control_intent": "running",
                        "receipt": None,
                        "input_readiness": current.input_readiness.value,
                    },
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=current
                    ).to_json(),
                )
            if request.url.path == "/inspect":
                return httpx.Response(
                    200,
                    content=native.InspectCompleted(
                        status=native.ResultStatus.COMPLETED,
                        observation=current,
                        data=native.MapData(
                            map=native.PublicMap(bosses=(), nodes=(), legal_destinations=None)
                        ),
                    ).to_json(),
                )
            assert request.url.path == "/action"
            step_req = native.StepRequest.model_validate_json(request.content)
            assert isinstance(current.state, native.RunState)
            step = step_req.step
            if isinstance(step, native.Interact):
                if step.action == "claim-gold":
                    claimed_gold_nodes.append(current.location.node_id)
                    current = current.model_copy(
                        update={
                            "stamp": current.stamp.model_copy(
                                update={
                                    "observation_sequence": current.stamp.observation_sequence + 1
                                }
                            ),
                            "state": current.state.model_copy(
                                update={
                                    "offers": tuple(
                                        o for o in current.state.offers if o.ref != "gold-offer"
                                    ),
                                    "actions": tuple(
                                        a for a in current.state.actions if a.ref != "claim-gold"
                                    ),
                                }
                            ),
                        }
                    )
                    return httpx.Response(
                        200,
                        json={
                            "operation_id": step_req.operation_id,
                            "status": "completed",
                            "boundary": "ready",
                        },
                    )
                if step.action.startswith("open-"):
                    offer_ref = step.action.removeprefix("open-")
                    current = _open_offer(current, offer_ref)
                    return httpx.Response(
                        200,
                        json={
                            "operation_id": step_req.operation_id,
                            "status": "completed",
                            "boundary": "selection",
                        },
                    )
                if step.action == "proceed":
                    if stage == "act1-n1":
                        stage = "act1-event"
                        current = _map_note_node(
                            node_id="act1-event",
                            act=1,
                            floor=1,
                            stamp_seq=10,
                            deck=current.state.deck,
                        )
                    elif stage == "act1-n2":
                        stage = "act1-n3"
                        current = _adding_selection_node(
                            node_id="act1-n3",
                            act=1,
                            floor=3,
                            stamp_seq=30,
                            deck=current.state.deck,
                            card_ref="card-3",
                            card_id="CARD.NODE_THREE",
                            card_name="Node Three",
                        )
                    elif stage == "act2-n4":
                        current = terminal(current)
                        return httpx.Response(
                            200,
                            json={
                                "operation_id": step_req.operation_id,
                                "status": "completed",
                                "boundary": "terminal",
                            },
                        )
                    return httpx.Response(
                        200,
                        json={
                            "operation_id": step_req.operation_id,
                            "status": "completed",
                            "boundary": "selection" if stage == "act1-n3" else "ready",
                        },
                    )
                if step.action == "event-opt-1":
                    stage = "act1-n2"
                    current = _reward_node(
                        node_id="act1-n2",
                        act=1,
                        floor=2,
                        stamp_seq=20,
                        deck=current.state.deck,
                        offer_ref="offer-2",
                        card_ref="card-2",
                        card_id="CARD.NODE_TWO",
                        card_name="Node Two",
                        with_gold=True,
                        map_position="map:1:0",
                    )
                    return httpx.Response(
                        200,
                        json={
                            "operation_id": step_req.operation_id,
                            "status": "completed",
                            "boundary": "ready",
                        },
                    )
            assert isinstance(step, native.Select)
            if stage == "act1-n3":
                new_deck = (*current.state.deck, *step.refs)
                stage = "act2-n4"
                current = _reward_node(
                    node_id="act2-n4",
                    act=2,
                    floor=17,
                    stamp_seq=40,
                    deck=new_deck,
                    offer_ref="offer-4",
                    card_ref="card-4",
                    card_id="CARD.ACT_TWO",
                    card_name="Act Two",
                    with_gold=False,
                    map_position="map:0:0",
                )
                return httpx.Response(
                    200,
                    json={
                        "operation_id": step_req.operation_id,
                        "status": "completed",
                        "boundary": "ready",
                    },
                )
            current = current.model_copy(
                update={
                    "stamp": current.stamp.model_copy(
                        update={"observation_sequence": current.stamp.observation_sequence + 1}
                    ),
                    "input_readiness": native.InputReadiness.READY,
                    "state": current.state.model_copy(
                        update={
                            "deck": (*current.state.deck, *step.refs),
                            "offers": (),
                            "selection": None,
                            "actions": tuple(
                                a for a in current.state.actions if a.ref == "proceed"
                            ),
                        }
                    ),
                }
            )
            return httpx.Response(
                200,
                json={
                    "operation_id": step_req.operation_id,
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        run_event_args: dict[str, JsonValue] = {
            "steps": [{"kind": "interact", "action": "event-opt-1"}],
            "reason": "Continue to floor 2.",
        }
        if not minimal:
            run_event_args["notes"] = {"plan": "Build scaling for Act 1 Boss."}

        model_replies = iter(
            (
                # Deck turn 1 (Act 1, Node 1): take card-1
                reply(
                    (
                        "d1",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-1",
                                        "choice": "take",
                                        "card": "card-1",
                                        "reason": "Take Node One.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                # Run event turn (Act 1, event): update notes (if non-minimal) & proceed
                reply(("r1", "run_act", json.dumps(run_event_args))),
                # Deck turn 2 (Act 1, Node 2): take card-2
                reply(
                    (
                        "d2",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-2",
                                        "choice": "take",
                                        "card": "card-2",
                                        "reason": "Take Node Two.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                # Deck turn 3a (Act 1, Node 3): attempt stale ref "card-1" -> rejected!
                reply(
                    (
                        "d3-stale",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "choice": "take",
                                        "card": "card-1",
                                        "reason": "Stale ref from node 1.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                # Deck turn 3b (Act 1, Node 3): take live ref "card-3"
                reply(
                    (
                        "d3-live",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "choice": "take",
                                        "card": "card-3",
                                        "reason": "Take Node Three.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                # Deck turn 4 (Act 2, Node 4): fresh deck:2 stream, skip offer-4
                reply(
                    (
                        "d4",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-4",
                                        "choice": "skip",
                                        "reason": "Skip Act Two offer.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
            )
        )

        def model(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=next(model_replies), headers={"Content-Type": "text/event-stream"}
            )

        archive = tmp_path / "act-local-deck.sqlite"
        async with live_session(
            ModClient("http://mod", transport=httpx.MockTransport(mod)),
            Manifest(
                materials=SessionMaterials(
                    entry_documents_enabled=True, act_guidance={}, battle_guidance=()
                ),
                recording_id="act-local-deck",
                core_version="test",
                game_instance_id="game",
                run_id="run",
                initial_notes=NotesState(plan="Initial Act 1 plan."),
                minimal=minimal,
                deck_context_policy=DeckContextPolicy.ACT_LOCAL_V1,
            ),
            archive,
            model=Llm(configuration(tmp_path), transport=httpx.MockTransport(model)),
            documents=documents,
        ) as session:
            assert (await session.run()).reason is RunEndReason.TERMINAL

        # BattleRewardAuto still runs on BOTH Act 1 Node 1 and Node 2 even though deck:1 is alive.
        assert claimed_gold_nodes == ["act1-n1", "act1-n2"]

        with closing(Journal.open(archive)) as journal:
            assert journal.manifest.deck_context_policy is DeckContextPolicy.ACT_LOCAL_V1
            requests = journal.requests()
            assert [r.stream for r in requests] == [
                "deck:1",
                "run:1",
                "deck:1",
                "deck:1",
                "deck:1",
                "deck:2",
            ]
            deck1_n1, _run1, deck1_n2, deck1_n3_stale, deck1_n3_live, deck2_act2 = requests

            # Exact append-only prefix reuse across Act 1 nodes in deck:1.
            assert deck1_n2.input[: len(deck1_n1.input)] == deck1_n1.input
            assert deck1_n3_stale.input[: len(deck1_n2.input)] == deck1_n2.input
            assert deck1_n3_live.input[: len(deck1_n3_stale.input)] == deck1_n3_stale.input

            # Only one baseline across all Act 1 Deck nodes.
            deck1_tasks = [
                m.content
                for m in deck1_n3_stale.input
                if isinstance(m, RunTaskSnapshot) and isinstance(m.content, RunActContent)
            ]
            assert len(deck1_tasks) == 3
            assert deck1_tasks[0].observation.baseline is True
            assert deck1_tasks[1].observation.baseline is MISSING
            assert deck1_tasks[2].observation.baseline is MISSING

            # Unchanged relics/potions/mechanisms/defs stay in prefix and are omitted on Node 2.
            n2_obs = deck1_tasks[1].observation
            assert n2_obs.relics is MISSING
            assert n2_obs.potions is MISSING
            assert n2_obs.mechanisms is MISSING
            assert n2_obs.deck is not MISSING
            assert n2_obs.deck_stats is not MISSING
            assert n2_obs.location is not MISSING and n2_obs.location["node_id"] == "act1-n2"

            # New supplementary document for CARD.NODE_TWO appends before Node 2 task;
            # boss-guide stays cached in system prompt and is not resent.
            n2_suffix = deck1_n2.input[len(deck1_n1.input) :]
            n2_guidance = [
                m.value
                for m in n2_suffix
                if isinstance(m, TextSnapshot) and isinstance(m.value, GuidanceText)
            ]
            assert len(n2_guidance) == 1
            assert [d.id for d in n2_guidance[0].documents] == ["card2-guide"]

            # Notes delta delivery: delivered on Node 1, redelivered on Node 2 (changed),
            # omitted on Node 3 (unchanged); never delivered in minimal mode.
            n1_obs = deck1_tasks[0].observation
            n3_obs = deck1_tasks[2].observation
            if minimal:
                assert n1_obs.notes is MISSING
                assert n2_obs.notes is MISSING
                assert n3_obs.notes is MISSING
            else:
                assert n1_obs.notes is not MISSING and n1_obs.notes.plan == "Initial Act 1 plan."
                assert (
                    n2_obs.notes is not MISSING
                    and n2_obs.notes.plan == "Build scaling for Act 1 Boss."
                )
                assert n3_obs.notes is MISSING

            # Stale ref from Node 1 was rejected on Node 3.
            rejection = next(
                m
                for m in reversed(deck1_n3_live.input)
                if isinstance(m, ResultSnapshot) and m.call_id == "d3-stale"
            )
            assert rejection.outcome.status.value == "rejected"

            # Act 2 starts a fresh deck:2 stream with a fresh baseline.
            act2_tasks = [
                m.content
                for m in deck2_act2.input
                if isinstance(m, RunTaskSnapshot) and isinstance(m.content, RunActContent)
            ]
            assert len(act2_tasks) == 1
            assert act2_tasks[0].observation.baseline is True
            assert act2_tasks[0].observation.location is not MISSING
            assert act2_tasks[0].observation.location["node_id"] == "act2-n4"

            # Full archive exact replay reaches the final Act 2 Deck request cleanly.
            anchor = ModelAnchor("act-local-deck", deck2_act2.sequence)
            async with reach(archive, anchor) as reached:
                assert reached == Reached(
                    anchor, deck2_act2.confirmed_operation_cursor, deck2_act2.semantic_digest
                )

            # Extract & replay Node 2's deck:1 decision -> preserves Node 1 Deck history!
            extracted = await extract_case(
                DecisionSource(
                    round="fixture",
                    seed="seed",
                    floor=2,
                    model_sequence=deck1_n2.sequence,
                    archive=archive,
                ),
                DecisionLabels(comment="Node 2 card pick", good=("CARD.NODE_TWO",)),
            )
            assert extracted.deck_context_policy is DeckContextPolicy.ACT_LOCAL_V1
            assert [type(e) for e in extracted.events] == [
                TaskEvent,
                AssistantEvent,
                ResultEvent,
                TaskEvent,
            ]
            assert extracted.recorded_choices == ("CARD.NODE_TWO",)

            sample_replies = iter(
                (
                    reply(
                        (
                            "sample-d2",
                            "run_deck_choice",
                            json.dumps(
                                {
                                    "choices": [
                                        {
                                            "offer": "offer-2",
                                            "choice": "take",
                                            "card": "card-2",
                                            "reason": "Take Node Two in replay.",
                                        }
                                    ]
                                }
                            ),
                        )
                    ),
                )
            )

            def sample_model(request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    content=next(sample_replies),
                    headers={"Content-Type": "text/event-stream"},
                )

            async with Llm(
                configuration(tmp_path), transport=httpx.MockTransport(sample_model)
            ) as replay_client:
                rebuilt = await rebuild_case(
                    extracted,
                    replay_client,
                    variant=DecisionVariant.DECK,
                )
                rebuilt_tasks = [m for m in rebuilt.prepared.input if isinstance(m, TaskMessage)]
                assert len(rebuilt_tasks) == 2
                assert isinstance(rebuilt_tasks[0].content, RunActContent)
                assert isinstance(rebuilt_tasks[1].content, RunActContent)
                assert rebuilt_tasks[0].content.observation.baseline is True
                assert rebuilt_tasks[1].content.observation.baseline is MISSING
                if minimal:
                    assert rebuilt_tasks[0].content.observation.notes is MISSING
                    assert rebuilt_tasks[1].content.observation.notes is MISSING
                else:
                    assert rebuilt_tasks[0].content.observation.notes is not MISSING
                    assert rebuilt_tasks[0].content.observation.notes.plan == "Initial Act 1 plan."
                    assert rebuilt_tasks[1].content.observation.notes is not MISSING
                    assert (
                        rebuilt_tasks[1].content.observation.notes.plan
                        == "Build scaling for Act 1 Boss."
                    )

                sample = await sample_case(extracted, replay_client, variant=DecisionVariant.DECK)
                assert sample.verdict is DecisionVerdict.PASSED
                assert sample.choices == ("CARD.NODE_TWO",)

    asyncio.run(scenario())


def test_act_local_deck_battle_dedup_pause_resume_and_compaction(tmp_path: Path) -> None:
    def battle(floor: int, review: str | None) -> CombatHandoff:
        return CombatHandoff(
            report=BattleReport(
                location=BattleLocation(act=1, floor=floor, room_type="monster"),
                result=BattleResult.WON,
                last_observed_turn=3,
                before=BoundaryValues(hp=70, max_hp=80, gold=100),
                after=BoundaryValues(hp=66, max_hp=80, gold=115),
            ),
            review=review,
        )

    async def scenario() -> None:
        node1 = _reward_node(
            node_id="n1",
            act=1,
            floor=1,
            stamp_seq=1,
            deck=("owned",),
            offer_ref="offer-1",
            card_ref="card-1",
            card_id="CARD.ONE",
            card_name="One",
        )
        node2 = _reward_node(
            node_id="n2",
            act=1,
            floor=2,
            stamp_seq=10,
            deck=("owned", "card-1"),
            offer_ref="offer-2",
            card_ref="card-2",
            card_id="CARD.TWO",
            card_name="Two",
        )
        node3 = _reward_node(
            node_id="n3",
            act=1,
            floor=3,
            stamp_seq=20,
            deck=("owned", "card-1", "card-2"),
            offer_ref="offer-3",
            card_ref="card-3",
            card_id="CARD.THREE",
            card_name="Three",
        )
        current = node1
        notes = Notes(NotesState(plan="Plan 1"))
        recorded_inputs: list[dict[str, JsonValue]] = []
        fail_once = False

        def mod(request: httpx.Request) -> httpx.Response:
            nonlocal current
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={
                        "location": current.location.model_dump(mode="json"),
                        "presentation": None,
                        "control_intent": "running",
                        "receipt": None,
                        "input_readiness": current.input_readiness.value,
                    },
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=current
                    ).to_json(),
                )
            if request.url.path == "/inspect":
                return httpx.Response(
                    200,
                    content=native.InspectCompleted(
                        status=native.ResultStatus.COMPLETED,
                        observation=current,
                        data=native.MapData(
                            map=native.PublicMap(bosses=(), nodes=(), legal_destinations=None)
                        ),
                    ).to_json(),
                )
            assert request.url.path == "/action"
            step_req = native.StepRequest.model_validate_json(request.content)
            assert isinstance(current.state, native.RunState)
            if isinstance(step_req.step, native.Interact):
                offer_ref = step_req.step.action.removeprefix("open-")
                current = _open_offer(current, offer_ref)
                return httpx.Response(
                    200,
                    json={
                        "operation_id": step_req.operation_id,
                        "status": "completed",
                        "boundary": "selection",
                    },
                )
            assert isinstance(step_req.step, native.Select)
            current = current.model_copy(
                update={
                    "stamp": current.stamp.model_copy(
                        update={"observation_sequence": current.stamp.observation_sequence + 1}
                    ),
                    "input_readiness": native.InputReadiness.READY,
                    "state": current.state.model_copy(
                        update={
                            "deck": (*current.state.deck, *step_req.step.refs),
                            "offers": (),
                            "selection": None,
                        }
                    ),
                }
            )
            return httpx.Response(
                200,
                json={
                    "operation_id": step_req.operation_id,
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        replies = iter(
            (
                reply(
                    (
                        "c1",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-1",
                                        "choice": "take",
                                        "card": "card-1",
                                        "reason": "Take 1.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                reply(
                    (
                        "c2",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-2",
                                        "choice": "take",
                                        "card": "card-2",
                                        "reason": "Take 2.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                reply(
                    (
                        "c3",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-3",
                                        "choice": "skip",
                                        "reason": "Skip 3.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
            )
        )

        def model(request: httpx.Request) -> httpx.Response:
            nonlocal fail_once
            body = TypeAdapter(dict[str, JsonValue]).validate_json(request.content)
            recorded_inputs.append(body)
            if fail_once:
                fail_once = False
                return httpx.Response(400, json={"error": {"message": "synthetic pause"}})
            return httpx.Response(
                200, content=next(replies), headers={"Content-Type": "text/event-stream"}
            )

        budget = ToolRecoveryBudget()
        async with (
            ModClient("http://mod", transport=httpx.MockTransport(mod)) as client,
            Llm(configuration(tmp_path), transport=httpx.MockTransport(model)) as llm,
        ):
            execution = Execution(
                LiveGame(client, namespace="deck-life", game_instance_id="game", run_id="run"),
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
                focused_deck=True,
            )
            agent = DeckAgent(lambda: llm, tools, budget)
            battle1 = battle(1, "Battle 1 review.")
            battle1_same_report = battle(1, None)
            battle2 = battle(3, "Battle 2 review.")

            # Node 1 with battle1.
            r1 = native.RouteKey.model_validate(node1.location.model_dump())
            assert isinstance(
                await execution.run_unit(agent, ActTask(r1, previous_battle=battle1)), Executed
            )

            # Node 2 with SAME battle1 report and unchanged notes: fail once (pause) then resume!
            current = node2
            r2 = native.RouteKey.model_validate(node2.location.model_dump())
            fail_once = True
            interrupted = await execution.run_unit(
                agent, ActTask(r2, previous_battle=battle1_same_report)
            )
            assert isinstance(interrupted, Interrupted)
            assert interrupted.pause_required is True
            # Resume on Node 2 without duplicating the TaskMessage!
            assert isinstance(
                await execution.run_unit(agent, ActTask(r2, previous_battle=battle1_same_report)),
                Executed,
            )

            # Node 3 with NEW battle2 and UPDATED notes: fail once (pause) then resume without dup!
            notes.write(NotesState(plan="Plan 3"), {"plan"})
            current = node3
            r3 = native.RouteKey.model_validate(node3.location.model_dump())
            fail_once = True
            interrupted3 = await execution.run_unit(agent, ActTask(r3, previous_battle=battle2))
            assert isinstance(interrupted3, Interrupted)
            assert interrupted3.pause_required is True
            assert isinstance(
                await execution.run_unit(agent, ActTask(r3, previous_battle=battle2)), Executed
            )

            # Verify compaction works cleanly across nodes on DeckAgent's Context.
            ctx = agent._context  # pyright: ignore[reportPrivateUsage]
            assert isinstance(ctx, Context)
            candidate = ctx.compaction_candidate()
            ctx.validate_compaction(candidate)
            ctx.install_compaction(candidate)
            compacted = ctx.model_input()
            baseline = next(m for m in compacted if isinstance(m, BaselineMessage))
            assert "context_baseline" in baseline.content

        # Paused and resumed requests must have identical inputs (no duplicate TaskMessage),
        # both when notes were unchanged (Node 2) and right after a notes update (Node 3).
        req1_in = recorded_inputs[0]["input"]
        req2_in = recorded_inputs[1]["input"]
        req3_in = recorded_inputs[2]["input"]
        req4_in = recorded_inputs[3]["input"]
        req5_in = recorded_inputs[4]["input"]
        assert isinstance(req1_in, list) and isinstance(req2_in, list)
        assert isinstance(req3_in, list) and isinstance(req4_in, list)
        assert isinstance(req5_in, list)
        assert req3_in == req2_in
        assert req5_in == req4_in

        # Check user task payloads across Node 1, Node 2, Node 3.
        user_tasks: list[dict[str, JsonValue]] = []
        for item in req5_in:
            if not isinstance(item, dict) or item.get("role") != "user":
                continue
            content = item.get("content")
            if isinstance(content, str) and content.startswith("{"):
                user_tasks.append(TypeAdapter(dict[str, JsonValue]).validate_json(content))
        assert len(user_tasks) == 3
        first_battle = user_tasks[0]["previous_battle"]
        assert isinstance(first_battle, dict)
        first_report = first_battle["battle_report"]
        assert isinstance(first_report, dict)
        first_location = first_report["location"]
        assert isinstance(first_location, dict)
        assert first_location["floor"] == 1
        assert "previous_battle" not in user_tasks[1]
        second_obs = user_tasks[1]["observation"]
        assert isinstance(second_obs, dict) and "notes" not in second_obs
        third_battle = user_tasks[2]["previous_battle"]
        assert isinstance(third_battle, dict)
        third_report = third_battle["battle_report"]
        assert isinstance(third_report, dict)
        third_location = third_report["location"]
        assert isinstance(third_location, dict)
        assert third_location["floor"] == 3
        third_obs = user_tasks[2]["observation"]
        assert isinstance(third_obs, dict)
        third_notes = third_obs["notes"]
        assert isinstance(third_notes, dict)
        assert third_notes["plan"] == "Plan 3"

    asyncio.run(scenario())


def test_historical_archive_omitting_deck_context_policy_defaults_to_node_local_and_replays(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        node1 = _reward_node(
            node_id="legacy-n1",
            act=1,
            floor=1,
            stamp_seq=1,
            deck=("owned",),
            offer_ref="offer-1",
            card_ref="card-1",
            card_id="CARD.ONE",
            card_name="One",
        )
        node2 = _reward_node(
            node_id="legacy-n2",
            act=1,
            floor=2,
            stamp_seq=10,
            deck=("owned", "card-1"),
            offer_ref="offer-2",
            card_ref="card-2",
            card_id="CARD.TWO",
            card_name="Two",
        )
        current = node1

        def mod(request: httpx.Request) -> httpx.Response:
            nonlocal current
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={
                        "location": current.location.model_dump(mode="json"),
                        "presentation": None,
                        "control_intent": "running",
                        "receipt": None,
                        "input_readiness": current.input_readiness.value,
                    },
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=current
                    ).to_json(),
                )
            if request.url.path == "/inspect":
                return httpx.Response(
                    200,
                    content=native.InspectCompleted(
                        status=native.ResultStatus.COMPLETED,
                        observation=current,
                        data=native.MapData(
                            map=native.PublicMap(bosses=(), nodes=(), legal_destinations=None)
                        ),
                    ).to_json(),
                )
            assert request.url.path == "/action"
            step_req = native.StepRequest.model_validate_json(request.content)
            assert isinstance(current.state, native.RunState)
            if isinstance(step_req.step, native.Interact):
                if step_req.step.action.startswith("open-"):
                    current = _open_offer(current, step_req.step.action.removeprefix("open-"))
                    return httpx.Response(
                        200,
                        json={
                            "operation_id": step_req.operation_id,
                            "status": "completed",
                            "boundary": "selection",
                        },
                    )
                if current.location.node_id == "legacy-n1":
                    current = node2
                    boundary = "ready"
                else:
                    current = terminal(current)
                    boundary = "terminal"
                return httpx.Response(
                    200,
                    json={
                        "operation_id": step_req.operation_id,
                        "status": "completed",
                        "boundary": boundary,
                    },
                )
            assert isinstance(step_req.step, native.Select)
            current = current.model_copy(
                update={
                    "stamp": current.stamp.model_copy(
                        update={"observation_sequence": current.stamp.observation_sequence + 1}
                    ),
                    "input_readiness": native.InputReadiness.READY,
                    "state": current.state.model_copy(
                        update={
                            "deck": (*current.state.deck, *step_req.step.refs),
                            "offers": (),
                            "selection": None,
                            "actions": tuple(
                                a for a in current.state.actions if a.ref == "proceed"
                            ),
                        }
                    ),
                }
            )
            return httpx.Response(
                200,
                json={
                    "operation_id": step_req.operation_id,
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        replies = iter(
            (
                reply(
                    (
                        "leg-1",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-1",
                                        "choice": "take",
                                        "card": "card-1",
                                        "reason": "Take 1.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                reply(
                    (
                        "leg-2",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-2",
                                        "choice": "take",
                                        "card": "card-2",
                                        "reason": "Take 2.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
            )
        )

        def model(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=next(replies), headers={"Content-Type": "text/event-stream"}
            )

        archive = tmp_path / "legacy-node-local.sqlite"
        async with live_session(
            ModClient("http://mod", transport=httpx.MockTransport(mod)),
            Manifest(
                materials=SessionMaterials(
                    entry_documents_enabled=False, act_guidance={}, battle_guidance=()
                ),
                recording_id="legacy-node-local",
                core_version="test",
                game_instance_id="game",
                run_id="run",
                initial_notes=NotesState(),
                minimal=True,
                deck_context_policy=DeckContextPolicy.NODE_LOCAL_V1,
            ),
            archive,
            model=Llm(configuration(tmp_path), transport=httpx.MockTransport(model)),
        ) as session:
            assert (await session.run()).reason is RunEndReason.TERMINAL

        # Strip deck_context_policy from the stored manifest JSON to simulate a historical archive.
        with closing(sqlite3.connect(archive)) as connection, connection:
            raw_manifest = connection.execute("SELECT value FROM manifest").fetchone()[0]
            data = json.loads(raw_manifest)
            data.pop("deck_context_policy", None)
            connection.execute(
                "UPDATE manifest SET value=? WHERE singleton=1",
                (json.dumps(data, ensure_ascii=False),),
            )

        assert Journal.read_manifest(archive).deck_context_policy is DeckContextPolicy.NODE_LOCAL_V1
        with closing(Journal.open(archive)) as journal:
            assert journal.manifest.deck_context_policy is DeckContextPolicy.NODE_LOCAL_V1
            requests = journal.requests()
            assert [r.stream for r in requests] == ["deck:1", "deck:2"]
            second = requests[1]

        anchor = ModelAnchor("legacy-node-local", second.sequence)
        async with reach(archive, anchor) as reached:
            assert reached == Reached(
                anchor, second.confirmed_operation_cursor, second.semantic_digest
            )

        extracted = await extract_case(
            DecisionSource(
                round="legacy",
                seed="seed",
                floor=2,
                model_sequence=second.sequence,
                archive=archive,
            ),
            DecisionLabels(comment="Legacy node-local deck case", good=("CARD.TWO",)),
        )
        assert extracted.deck_context_policy is DeckContextPolicy.NODE_LOCAL_V1
        assert len(extracted.events) == 1

        # Also verify a DecisionCase JSON omitting deck_context_policy loads and rebuilds cleanly.
        legacy_case_json = json.loads(extracted.model_dump_json())
        legacy_case_json.pop("deck_context_policy", None)
        reloaded = DecisionCase.model_validate_json(json.dumps(legacy_case_json))
        assert reloaded.deck_context_policy is None
        async with Llm(configuration(tmp_path)) as client:
            rebuilt = await rebuild_case(reloaded, client, variant=DecisionVariant.DECK)
            rebuilt_tasks = [m for m in rebuilt.prepared.input if isinstance(m, TaskMessage)]
            assert len(rebuilt_tasks) == 1

    asyncio.run(scenario())


def test_act_local_deck_survives_combat_and_resets_on_act_change(tmp_path: Path) -> None:
    from test_mod_client import COMBAT

    async def scenario() -> None:
        combat_obs = native.Observation.model_validate_json(COMBAT).model_copy(
            update={"game_language": "eng"}
        )
        assert isinstance(combat_obs.state, native.CombatState)
        combat_obs = combat_obs.model_copy(
            update={
                "location": combat_obs.location.model_copy(
                    update={"game_instance_id": "game", "run_id": "run", "node_id": "fight-1"}
                ),
                "state": combat_obs.state.model_copy(
                    update={
                        "progress": combat_obs.state.progress.model_copy(
                            update={"act": 1, "floor": 2}
                        )
                    }
                ),
                "map": native.PublicMap(bosses=(), nodes=(), legal_destinations=None),
            }
        )
        node1 = _reward_node(
            node_id="before-combat",
            act=1,
            floor=1,
            stamp_seq=1,
            deck=("owned",),
            offer_ref="offer-1",
            card_ref="card-1",
            card_id="CARD.ONE",
            card_name="One",
        )
        node2 = _reward_node(
            node_id="after-combat",
            act=1,
            floor=2,
            stamp_seq=20,
            deck=("owned", "card-1"),
            offer_ref="offer-2",
            card_ref="card-2",
            card_id="CARD.TWO",
            card_name="Two",
        )
        current: native.Observation = node1
        stage = "node1"

        def mod(request: httpx.Request) -> httpx.Response:
            nonlocal current, stage
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={
                        "location": current.location.model_dump(mode="json"),
                        "presentation": None,
                        "control_intent": "running",
                        "receipt": None,
                        "input_readiness": current.input_readiness.value,
                    },
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=current
                    ).to_json(),
                )
            if request.url.path == "/inspect":
                return httpx.Response(
                    200,
                    content=native.InspectCompleted(
                        status=native.ResultStatus.COMPLETED,
                        observation=current,
                        data=native.MapData(
                            map=native.PublicMap(bosses=(), nodes=(), legal_destinations=None)
                        ),
                    ).to_json(),
                )
            assert request.url.path == "/action"
            step_req = native.StepRequest.model_validate_json(request.content)
            step = step_req.step
            if isinstance(step, native.EndTurn):
                stage = "node2"
                current = node2
                return httpx.Response(
                    200,
                    json={
                        "operation_id": step_req.operation_id,
                        "status": "completed",
                        "boundary": "ready",
                    },
                )
            assert isinstance(current.state, native.RunState)
            if isinstance(step, native.Interact):
                if step.action.startswith("open-"):
                    current = _open_offer(current, step.action.removeprefix("open-"))
                    return httpx.Response(
                        200,
                        json={
                            "operation_id": step_req.operation_id,
                            "status": "completed",
                            "boundary": "selection",
                        },
                    )
                if stage == "node1":
                    stage = "combat"
                    current = combat_obs
                    boundary = "ready"
                else:
                    current = terminal(current)
                    boundary = "terminal"
                return httpx.Response(
                    200,
                    json={
                        "operation_id": step_req.operation_id,
                        "status": "completed",
                        "boundary": boundary,
                    },
                )
            assert isinstance(step, native.Select)
            current = current.model_copy(
                update={
                    "stamp": current.stamp.model_copy(
                        update={"observation_sequence": current.stamp.observation_sequence + 1}
                    ),
                    "input_readiness": native.InputReadiness.READY,
                    "state": current.state.model_copy(
                        update={
                            "deck": (*current.state.deck, *step.refs),
                            "offers": (),
                            "selection": None,
                            "actions": tuple(
                                a for a in current.state.actions if a.ref == "proceed"
                            ),
                        }
                    ),
                }
            )
            return httpx.Response(
                200,
                json={
                    "operation_id": step_req.operation_id,
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        replies = iter(
            (
                reply(
                    (
                        "d1",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-1",
                                        "choice": "take",
                                        "card": "card-1",
                                        "reason": "Take 1.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
                reply(("cb1", "combat_act", '{"steps":[{"kind":"end_turn"}]}')),
                reply(
                    (
                        "d2",
                        "run_deck_choice",
                        json.dumps(
                            {
                                "choices": [
                                    {
                                        "offer": "offer-2",
                                        "choice": "take",
                                        "card": "card-2",
                                        "reason": "Take 2 after combat.",
                                    }
                                ]
                            }
                        ),
                    )
                ),
            )
        )

        def model(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=next(replies), headers={"Content-Type": "text/event-stream"}
            )

        archive = tmp_path / "combat-survives.sqlite"
        async with live_session(
            ModClient("http://mod", transport=httpx.MockTransport(mod)),
            Manifest(
                materials=SessionMaterials(
                    entry_documents_enabled=False, act_guidance={}, battle_guidance=()
                ),
                recording_id="combat-survives",
                core_version="test",
                game_instance_id="game",
                run_id="run",
                initial_notes=NotesState(),
                minimal=True,
                deck_context_policy=DeckContextPolicy.ACT_LOCAL_V1,
            ),
            archive,
            model=Llm(configuration(tmp_path), transport=httpx.MockTransport(model)),
        ) as session:
            assert (await session.run()).reason is RunEndReason.TERMINAL

        with closing(Journal.open(archive)) as journal:
            requests = journal.requests()
            assert [r.stream for r in requests] == ["deck:1", "combat:1", "deck:1"]
            first_deck, _combat_req, second_deck = requests
            assert second_deck.input[: len(first_deck.input)] == first_deck.input
            tasks = [
                m.content
                for m in second_deck.input
                if isinstance(m, RunTaskSnapshot) and isinstance(m.content, RunActContent)
            ]
            assert len(tasks) == 2
            assert tasks[0].previous_battle is MISSING
            assert tasks[1].previous_battle is not MISSING
            assert tasks[1].previous_battle.battle_report.location.floor == 2

    asyncio.run(scenario())
