import asyncio
import json

import httpx2 as httpx
import pytest
from test_interactive import ready_run
from test_mod_client import COMBAT

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.external import ExternalBackend
from sts2_harness.external_http import create_app
from sts2_harness.note_values import NotesView


class FakeMod:
    def __init__(self) -> None:
        self.observation = ready_run()
        self.control = native.ControlIntent.RUNNING
        self.actions: list[native.StepRequest] = []
        self.pause_after_first = False
        self.state_entered: asyncio.Event | None = None
        self.state_release: asyncio.Event | None = None

    async def respond(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/control":
            self.control = native.ControlIntent.PAUSED
            return httpx.Response(200, json={"mode": "paused"})
        if request.url.path == "/status":
            return httpx.Response(
                200,
                content=native.Status(
                    presentation=None,
                    location=self.observation.location,
                    control_intent=self.control,
                    input_readiness=self.observation.input_readiness,
                    receipt=None,
                ).to_json(),
            )
        if request.url.path == "/action":
            step = native.StepRequest.model_validate_json(request.content)
            self.actions.append(step)
            if self.pause_after_first:
                self.control = native.ControlIntent.PAUSED
            return httpx.Response(
                200,
                json={
                    "operation_id": step.operation_id,
                    "status": "completed",
                    "boundary": "ready",
                },
            )
        assert request.url.path == "/state"
        if self.state_entered is not None and self.state_release is not None:
            self.state_entered.set()
            await self.state_release.wait()
        return httpx.Response(
            200,
            content=native.StateCompleted(
                status=native.ResultStatus.COMPLETED, observation=self.observation
            ).to_json(),
        )

    def client(self) -> ModClient:
        return ModClient("http://mod", transport=httpx.MockTransport(self.respond))


def test_http_state_reads_are_complete_while_paused_without_model() -> None:
    async def run() -> None:
        mod = FakeMod()
        async with ExternalBackend(mod.client()) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                for _ in range(2):
                    response = await caller.post("/tools/run_inspect", json={"area": "state"})
                    assert response.status_code == 200
                    value = json.loads(response.content)
                    assert value["outcome"] == {"status": "completed"}
                    assert value["state"] == mod.observation.state.model_dump(mode="json")
                    assert value["objects"] == mod.observation.model_dump(mode="json")["objects"]
                    assert (
                        value["descriptions"]
                        == mod.observation.model_dump(mode="json")["descriptions"]
                    )
                    assert value["location"] == mod.observation.location.model_dump(mode="json")
                    assert {"stamp", "game_language", "updates", "data"}.isdisjoint(value)
                assert mod.control is native.ControlIntent.PAUSED
                assert mod.actions == []

    asyncio.run(run())


def test_writes_require_exposed_route_start_and_named_role_and_finish_batch() -> None:
    async def run() -> None:
        mod = FakeMod()
        action = {"steps": [{"kind": "interact", "action": "travel"}]}
        async with ExternalBackend(mod.client()) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                first = await caller.post("/tools/run_act", json=action)
                assert json.loads(first.content)["outcome"]["status"] == "rejected"
                assert mod.actions == []
                await caller.post("/tools/run_inspect", json={"area": "state"})
                paused = await caller.post("/tools/run_act", json=action)
                assert (
                    json.loads(paused.content)["outcome"]["reason"]["code"] == "control_unavailable"
                )
                mod.control = native.ControlIntent.RUNNING
                mod.pause_after_first = True
                completed = await caller.post("/tools/run_act", json={"steps": action["steps"] * 2})
                assert json.loads(completed.content)["outcome"] == {
                    "status": "completed",
                    "completed_steps": 2,
                }
                assert len(mod.actions) == 2
                mod.observation = mod.observation.model_copy(
                    update={
                        "location": mod.observation.location.model_copy(
                            update={"node_id": "next-node"}
                        ),
                    }
                )
                mod.control = native.ControlIntent.RUNNING
                stale = await caller.post("/tools/run_act", json=action)
                assert json.loads(stale.content)["outcome"]["reason"]["code"] == "reference_expired"
                wrong = await caller.post(
                    "/tools/combat_act", content='{"steps":[{"kind":"select","refs":[]}]}'
                )
                assert json.loads(wrong.content)["outcome"]["reason"]["code"] == "wrong_role"
                assert len(mod.actions) == 2
                mod.observation = native.Observation.model_validate_json(COMBAT)
                await caller.post("/tools/run_inspect", json={"area": "state"})
                written = await caller.post(
                    "/tools/run_notes", json={"mode": "write", "other": "Plan"}
                )
                assert json.loads(written.content)["data"] == {"updated": True}
                mod.control = native.ControlIntent.PAUSED
                denied = await caller.post(
                    "/tools/run_notes", json={"mode": "write", "other": "Wrong"}
                )
                assert json.loads(denied.content)["outcome"]["status"] == "rejected"
                notes = await caller.post("/tools/run_notes", json={"mode": "read"})
                assert json.loads(notes.content)["data"] == {
                    "notes": NotesView(other="Plan").model_dump(mode="json")
                }

    asyncio.run(run())


def test_new_run_never_receives_old_notes_or_old_write() -> None:
    async def run() -> None:
        mod = FakeMod()
        async with ExternalBackend(mod.client()) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                await caller.post("/tools/run_inspect", json={"area": "state"})
                mod.control = native.ControlIntent.RUNNING
                await caller.post("/tools/run_notes", json={"mode": "write", "other": "Old plan"})
                mod.observation = mod.observation.model_copy(
                    update={
                        "location": mod.observation.location.model_copy(
                            update={"run_id": "next-run"}
                        ),
                    }
                )
                old_write = await caller.post(
                    "/tools/run_notes", json={"mode": "write", "other": "Stale"}
                )
                assert (
                    json.loads(old_write.content)["outcome"]["reason"]["code"]
                    == "reference_expired"
                )
                notes = await caller.post("/tools/run_notes", json={"mode": "read"})
                assert json.loads(notes.content)["data"] == {
                    "notes": NotesView().model_dump(mode="json")
                }
                read_gate = asyncio.Event()
                release = asyncio.Event()
                mod.state_entered, mod.state_release = read_gate, release
                old_read = asyncio.create_task(
                    caller.post("/tools/run_notes", json={"mode": "read"})
                )
                await asyncio.wait_for(read_gate.wait(), 2)
                mod.observation = mod.observation.model_copy(
                    update={
                        "location": mod.observation.location.model_copy(
                            update={"run_id": "third-run"}
                        ),
                    }
                )
                release.set()
                value = json.loads((await old_read).content)
                assert value["outcome"]["status"] == "rejected"
                assert "data" not in value
                fresh = await caller.post("/tools/run_notes", json={"mode": "read"})
                assert json.loads(fresh.content)["data"] == {
                    "notes": NotesView().model_dump(mode="json")
                }
        assert mod.actions == []

    asyncio.run(run())


def test_shutdown_waits_for_accepted_call_after_http_waiter_is_cancelled() -> None:
    async def run() -> None:
        mod = FakeMod()
        mod.state_entered, mod.state_release = asyncio.Event(), asyncio.Event()
        stop = asyncio.Event()
        available: asyncio.Future[ExternalBackend] = asyncio.get_running_loop().create_future()

        async def own() -> None:
            async with ExternalBackend(mod.client()) as backend:
                available.set_result(backend)
                await stop.wait()

        owner = asyncio.create_task(own())
        backend = await available
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                waiting = asyncio.create_task(
                    caller.post("/tools/run_inspect", json={"area": "state"})
                )
                await asyncio.wait_for(mod.state_entered.wait(), 2)
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)
                stop.set()
                await asyncio.sleep(0)
                assert not owner.done()
                busy = await caller.post("/tools/run_notes", json={"mode": "read"})
                assert json.loads(busy.content)["outcome"]["reason"]["code"] == "busy"
        finally:
            mod.state_release.set()
            stop.set()
            await asyncio.wait_for(owner, 2)

    asyncio.run(run())


@pytest.mark.parametrize("unavailable", [False, True])
def test_combined_action_refusal_returns_the_newly_observed_state(unavailable: bool) -> None:
    class NodeChangingMod(FakeMod):
        reads = 0
        change = False

        async def respond(self, request: httpx.Request) -> httpx.Response:
            if self.change and request.url.path == "/state":
                self.reads += 1
                if self.reads == 2:
                    if unavailable:
                        raise httpx.ConnectError("The current state is unavailable.")
                    self.observation = self.observation.model_copy(
                        update={
                            "location": self.observation.location.model_copy(
                                update={"node_id": "new-node"}
                            ),
                            "state": self.observation.state.model_copy(
                                update={
                                    "player": self.observation.state.player.model_copy(
                                        update={"hp": 17}
                                    )
                                }
                            ),
                        }
                    )
            return await super().respond(request)

    async def run() -> None:
        mod = NodeChangingMod()
        async with ExternalBackend(mod.client()) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                await caller.post("/tools/run_inspect", json={"area": "state"})
                mod.control = native.ControlIntent.RUNNING
                mod.change = True
                response = await caller.post(
                    "/tools/run_act",
                    json={
                        "steps": [{"kind": "interact", "action": "travel"}],
                        "notes": {"other": "Updated plan"},
                    },
                )
                value = json.loads(response.content)
                if unavailable:
                    assert value["outcome"]["reason"]["code"] == "busy"
                    assert value["state"] is None
                else:
                    assert value["outcome"]["reason"]["code"] == "role_changed"
                    assert value["state"]["player"]["hp"] == 17
                assert mod.actions == []
                notes = await caller.post("/tools/run_notes", json={"mode": "read"})
                assert json.loads(notes.content)["data"]["notes"]["other"] == ""

    asyncio.run(run())


def test_external_run_act_exposes_and_executes_reroll_card_reward() -> None:
    from sts2_harness.decisions import (
        ActionDecision,
        ActionProposal,
        ActTask,
        DecisionTask,
        RerollCardRewardStep,
    )
    from sts2_harness.execution import Execution
    from sts2_harness.execution import Rejected as UnitRejected
    from sts2_harness.game import LiveGame
    from sts2_harness.llm.messages import ToolCall
    from sts2_harness.notes import Notes
    from sts2_harness.results import ExecutionResult, ReasonCode, Rejected
    from sts2_harness.tools import QueryView, ToolCatalog

    class RerollMod(FakeMod):
        def __init__(self) -> None:
            super().__init__()
            assert isinstance(self.observation.state, native.RunState)
            self.observation = self.observation.model_copy(
                update={
                    "input_readiness": native.InputReadiness.SELECTION,
                    "state": self.observation.state.model_copy(
                        update={
                            "screen": native.RunScreen.REWARDS,
                            "selection": native.Selection(
                                prompt="Choose a card",
                                source=None,
                                min=0,
                                max=1,
                                candidates=("c1",),
                                selected=(),
                                offer_ref="offer-card-1",
                            ),
                        }
                    ),
                }
            )

        async def respond(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/action":
                step = native.StepRequest.model_validate_json(request.content)
                self.actions.append(step)
                boundary = (
                    "selection"
                    if isinstance(step.step, (native.Interact, native.RerollCardReward))
                    else "ready"
                )
                return httpx.Response(
                    200,
                    json={
                        "operation_id": step.operation_id,
                        "status": "completed",
                        "boundary": boundary,
                    },
                )
            return await super().respond(request)

    async def run() -> None:
        mod = RerollMod()
        async with ExternalBackend(mod.client()) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                discovery = json.loads((await caller.get("/tools")).content)
                run_act_def = next(
                    item for item in discovery["roles"]["run"] if item["name"] == "run_act"
                )
                step_kinds = {
                    option["properties"]["kind"]["const"]
                    for option in run_act_def["input_schema"]["properties"]["steps"]["items"][
                        "oneOf"
                    ]
                }
                assert "reroll_card_reward" in step_kinds

                await caller.post("/tools/run_inspect", json={"area": "state"})
                mod.control = native.ControlIntent.RUNNING
                rerolled = await caller.post(
                    "/tools/run_act",
                    json={"steps": [{"kind": "reroll_card_reward"}]},
                )
                assert json.loads(rerolled.content)["outcome"] == {
                    "status": "completed",
                    "completed_steps": 1,
                }
                assert len(mod.actions) == 1
                assert isinstance(mod.actions[0].step, native.RerollCardReward)

                batched = await caller.post(
                    "/tools/run_act",
                    json={
                        "steps": [
                            {"kind": "interact", "action": "open-reward"},
                            {"kind": "reroll_card_reward"},
                        ]
                    },
                )
                assert json.loads(batched.content)["outcome"] == {
                    "status": "completed",
                    "completed_steps": 2,
                }
                assert isinstance(mod.actions[1].step, native.Interact)
                assert isinstance(mod.actions[2].step, native.RerollCardReward)

        # Built-in role catalog still rejects reroll_card_reward on run_act; Combat rejects step.
        async def unused_observe() -> native.Observation:
            return mod.observation

        async def unused_inspect(query: native.InspectQuery) -> native.InspectReply:
            raise AssertionError(query)

        async def unused_catalog(request: native.CatalogRequest) -> native.CatalogReply:
            raise AssertionError(request)

        role_tools = ToolCatalog(
            native.DecisionOwner.RUN,
            observe=unused_observe,
            inspect=unused_inspect,
            catalog=unused_catalog,
            notes=Notes(""),
            query_view=QueryView.ROLE,
        )
        route = native.RouteKey.model_validate(mod.observation.location.model_dump())
        rejected = await role_tools.dispatch_action(
            ToolCall("c1", "run_act", '{"steps":[{"kind":"reroll_card_reward"}]}'),
            ActTask(route),
            mod.observation,
        )
        assert not isinstance(rejected, ActionProposal)
        assert isinstance(rejected.outcome, Rejected)
        assert rejected.outcome.reason.code is ReasonCode.INVALID_ARGUMENTS

        combat_mod = FakeMod()
        combat_mod.observation = native.Observation.model_validate_json(COMBAT)
        combat_mod.control = native.ControlIntent.RUNNING
        combat_route = native.RouteKey.model_validate(combat_mod.observation.location.model_dump())

        class RerollSource:
            async def decide(
                self, task: DecisionTask, observation: native.Observation
            ) -> ActionDecision:
                return ActionDecision(ActionProposal((RerollCardRewardStep(),)))

            async def accept(self, outcome: ExecutionResult) -> None:
                return None

        async with combat_mod.client() as client:
            execution = Execution(
                LiveGame(
                    client,
                    namespace="combat-reroll",
                    game_instance_id=combat_route.game_instance_id,
                    run_id=combat_route.run_id,
                ),
                game_instance_id=combat_route.game_instance_id,
                run_id=combat_route.run_id,
            )
            unit = await execution.run_unit(RerollSource(), ActTask(combat_route))
        assert isinstance(unit, UnitRejected)
        assert unit.reason.code is ReasonCode.WRONG_ROLE

    asyncio.run(run())


def test_external_backend_guidance_skills_auto_pause_and_notes_schema(tmp_path: object) -> None:
    from pathlib import Path

    from sts2_harness.entry_materials import EntryMaterials, MaterialContext
    from sts2_harness.journal import SessionMaterials
    from sts2_harness.knowledge import MaterialRole, SubjectId
    from sts2_harness.materials import DocumentSource, FileDocuments

    base_dir = Path(str(tmp_path))
    doc_path = base_dir / "char-guide.md"
    doc_path.write_text("Focus on durable scaling and opening block.", encoding="utf-8")

    class MapAwareMod(FakeMod):
        async def respond(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/inspect":
                return httpx.Response(
                    200,
                    content=native.InspectCompleted(
                        status=native.ResultStatus.COMPLETED,
                        observation=self.observation,
                        data=native.MapData(
                            map=native.PublicMap(
                                bosses=(),
                                nodes=(),
                                legal_destinations=(),
                            )
                        ),
                    ).to_json(),
                )
            return await super().respond(request)

    mod = MapAwareMod()
    char_did = mod.observation.state.player.definition_id
    sources = (
        DocumentSource(
            id="guides/char/current",
            name="Character Guide",
            description="Character fundamentals",
            path=doc_path,
            subjects=(
                SubjectId(
                    category=native.NativeCategory.CHARACTER,
                    definition_id=char_did,
                ),
            ),
            auto_roles=(MaterialRole.RUN, MaterialRole.COMBAT),
        ),
    )

    def make_docs(context: MaterialContext) -> FileDocuments:
        return FileDocuments(sources)

    materials = EntryMaterials(
        documents=make_docs,
        settings=SessionMaterials(
            entry_documents_enabled=True,
            act_guidance={},
            battle_guidance=(),
        ),
    )

    async def run() -> None:
        async with ExternalBackend(mod.client(), materials=materials, auto_pause=False) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                discovery = json.loads((await caller.get("/tools")).content)
                run_act_def = next(
                    item for item in discovery["roles"]["run"] if item["name"] == "run_act"
                )
                assert "notes" in run_act_def["input_schema"]["properties"]

                state_reply = json.loads(
                    (await caller.post("/tools/run_inspect", json={"area": "state"})).content
                )
                assert mod.control is native.ControlIntent.RUNNING
                assert state_reply["run_rules"]["ascension"] == mod.observation.run_rules.ascension
                assert state_reply["guidance"] == [
                    {
                        "id": "guides/char/current",
                        "name": "Character Guide",
                        "body": "Focus on durable scaling and opening block.",
                    }
                ]

                skill_list = json.loads(
                    (await caller.post("/tools/run_skill", json={"mode": "list"})).content
                )
                assert [item["id"] for item in skill_list["data"]["skills"]] == [
                    "guides/char/current"
                ]

    asyncio.run(run())


def test_external_backend_runs_one_time_shop_review_guard() -> None:
    async def run() -> None:
        mod = FakeMod()
        assert isinstance(mod.observation.state, native.RunState)
        curse_card = native.CardEntry(
            kind=native.ObjectKind.CARD,
            definition_id="CARD.DOUBT",
            name="Doubt",
            upgrades=0,
            card_type="curse",
            card_pool="CARD_POOL.CURSE_CARD_POOL",
            rarity="curse",
            is_upgradable=False,
            is_removable=True,
            keywords=(),
            should_retain_this_turn=False,
            exhaust_on_next_play=False,
            has_turn_end_in_hand_effect=True,
            enchantment=None,
            affliction=None,
            cost=native.ResourceCosts(energy=None),
            playable=False,
            previews=(),
        )
        offer_card = native.CardEntry(
            kind=native.ObjectKind.CARD,
            definition_id="CARD.ANGER",
            name="Anger",
            upgrades=0,
            card_type="attack",
            card_pool="CARD_POOL.IRONCLAD_CARD_POOL",
            rarity="common",
            is_upgradable=True,
            is_removable=True,
            keywords=(),
            should_retain_this_turn=False,
            exhaust_on_next_play=False,
            has_turn_end_in_hand_effect=False,
            enchantment=None,
            affliction=None,
            cost=native.ResourceCosts(energy=0),
            playable=True,
            previews=(),
        )
        mod.observation = mod.observation.model_copy(
            update={
                "objects": {
                    **dict(mod.observation.objects),
                    "curse-1": curse_card,
                    "offer-card-entry": offer_card,
                },
                "state": mod.observation.state.model_copy(
                    update={
                        "screen": native.RunScreen.SHOP,
                        "player": mod.observation.state.player.model_copy(update={"gold": 200}),
                        "deck": ("curse-1",),
                        "offers": (
                            native.Offer(
                                ref="offer-remove",
                                kind=native.OfferKind.SERVICE,
                                price=75,
                                stocked=True,
                                actions=("act-remove",),
                                contents=(),
                            ),
                            native.Offer(
                                ref="offer-card",
                                kind=native.OfferKind.CARD,
                                price=60,
                                stocked=True,
                                actions=("act-buy-card",),
                                contents=("offer-card-entry",),
                            ),
                        ),
                        "actions": (
                            native.Action(
                                ref="act-remove",
                                label="Remove a card",
                                enabled=True,
                                subject="offer-remove",
                            ),
                            native.Action(
                                ref="act-buy-card",
                                label="Buy Anger",
                                enabled=True,
                                subject="offer-card",
                            ),
                            native.Action(
                                ref="act-leave",
                                label="Leave Shop",
                                enabled=True,
                                operation=native.ActionOperation.LEAVE_SHOP,
                            ),
                        ),
                    }
                ),
            }
        )
        async with ExternalBackend(mod.client(), auto_pause=False) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                await caller.post("/tools/run_inspect", json={"area": "state"})
                buy_req = {"steps": [{"kind": "interact", "action": "act-buy-card"}]}
                first = json.loads((await caller.post("/tools/run_act", json=buy_req)).content)
                assert first["outcome"]["status"] == "rejected"
                assert first["outcome"]["reason"]["code"] == "shop_review_required"
                assert "skipped_curse_removal" in first["data"]["triggers"]
                assert mod.actions == []

                second = json.loads((await caller.post("/tools/run_act", json=buy_req)).content)
                assert second["outcome"]["status"] == "completed"
                assert len(mod.actions) == 1

    asyncio.run(run())


def test_external_guidance_query_param_refusals_and_cross_role_skip(tmp_path: object) -> None:
    from pathlib import Path

    from sts2_harness.config import Configuration, Driver
    from sts2_harness.entry_materials import EntryMaterials
    from sts2_harness.external_http import run_external
    from sts2_harness.interactive import InteractiveOptions
    from sts2_harness.journal import SessionMaterials
    from sts2_harness.knowledge import MaterialRole, SubjectId
    from sts2_harness.materials import DocumentSource, FileDocuments

    base_dir = Path(str(tmp_path))
    run_doc = base_dir / "run-guide.md"
    combat_doc = base_dir / "combat-guide.md"
    run_doc.write_text("Run macro strategy.", encoding="utf-8")
    combat_doc.write_text("Combat tactical strategy.", encoding="utf-8")

    combat_obs = native.Observation.model_validate_json(COMBAT)
    run_obs = ready_run()
    run_obs = run_obs.model_copy(
        update={
            "location": run_obs.location.model_copy(
                update={
                    "game_instance_id": combat_obs.location.game_instance_id,
                    "run_id": combat_obs.location.run_id,
                }
            )
        }
    )

    class TransitionMod(FakeMod):
        def __init__(self) -> None:
            super().__init__()
            self.observation = combat_obs
            self.control = native.ControlIntent.RUNNING
            self.inspect_calls = 0
            self.next_observation: native.Observation | None = None

        async def respond(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/inspect":
                self.inspect_calls += 1
                return httpx.Response(
                    200,
                    content=native.InspectCompleted(
                        status=native.ResultStatus.COMPLETED,
                        observation=self.observation,
                        data=native.MapData(
                            map=native.PublicMap(bosses=(), nodes=(), legal_destinations=())
                        ),
                    ).to_json(),
                )
            if request.url.path == "/action":
                if self.next_observation is not None:
                    self.observation = self.next_observation
                    self.next_observation = None
            return await super().respond(request)

    mod = TransitionMod()
    combat_card = combat_obs.objects["c1"]
    assert isinstance(combat_card, native.CardEntry)
    sources = (
        DocumentSource(
            id="guides/run",
            name="Run Guide",
            description="Run guidance",
            path=run_doc,
            subjects=(
                SubjectId(
                    category=native.NativeCategory.CHARACTER,
                    definition_id=run_obs.state.player.definition_id,
                ),
            ),
            auto_roles=(MaterialRole.RUN,),
        ),
        DocumentSource(
            id="guides/combat",
            name="Combat Guide",
            description="Combat guidance",
            path=combat_doc,
            subjects=(
                SubjectId(
                    category=native.NativeCategory.CARD,
                    definition_id=combat_card.definition_id,
                ),
            ),
            auto_roles=(MaterialRole.COMBAT,),
        ),
    )
    materials = EntryMaterials(
        documents=lambda _ctx: FileDocuments(sources),
        settings=SessionMaterials(
            entry_documents_enabled=True,
            act_guidance={},
            battle_guidance=(),
        ),
    )

    async def run() -> None:
        async with ExternalBackend(mod.client(), materials=materials, auto_pause=False) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                # 1. ?guidance=0 / none suppresses guidance; default (ALL) and same_role include
                # matching-role Combat guidance; invalid ?guidance returns HTTP 400.
                suppressed = json.loads(
                    (
                        await caller.post(
                            "/tools/combat_inspect?guidance=0", json={"area": "state"}
                        )
                    ).content
                )
                assert "guidance" not in suppressed

                bad_guidance = await caller.post(
                    "/tools/combat_inspect?guidance=bogus", json={"area": "state"}
                )
                assert bad_guidance.status_code == 400
                assert json.loads(bad_guidance.content)["outcome"]["reason"]["code"] == (
                    "invalid_arguments"
                )

                included = json.loads(
                    (await caller.post("/tools/combat_inspect", json={"area": "state"})).content
                )
                assert [g["id"] for g in included["guidance"]] == ["guides/combat"]

                same_role_combat = json.loads(
                    (
                        await caller.post(
                            "/tools/combat_inspect?guidance=same_role", json={"area": "state"}
                        )
                    ).content
                )
                assert [g["id"] for g in same_role_combat["guidance"]] == ["guides/combat"]

                # 2. Refused action (_write_problem: paused) skips guidance even in ALL mode.
                mod.control = native.ControlIntent.PAUSED
                refused = json.loads(
                    (
                        await caller.post(
                            "/tools/combat_act", json={"steps": [{"kind": "end_turn"}]}
                        )
                    ).content
                )
                assert refused["outcome"]["status"] == "rejected"
                assert "guidance" not in refused
                mod.control = native.ControlIntent.RUNNING

                # 3. SAME_ROLE: combat_act exiting to RunState skips Run guidance & /inspect map.
                mod.next_observation = run_obs
                exited_same_role = json.loads(
                    (
                        await caller.post(
                            "/tools/combat_act?guidance=same_role",
                            json={"steps": [{"kind": "end_turn"}]},
                        )
                    ).content
                )
                assert exited_same_role["outcome"]["status"] == "completed"
                assert exited_same_role["state"]["phase"] == "run"
                assert "guidance" not in exited_same_role
                assert mod.inspect_calls == 0

                # 4. ALL (default): run_act entering CombatState resolves Combat guidance!
                await caller.post("/tools/run_inspect?guidance=0", json={"area": "state"})
                mod.next_observation = combat_obs
                entered_all = json.loads(
                    (
                        await caller.post(
                            "/tools/run_act",
                            json={"steps": [{"kind": "interact", "action": "travel"}]},
                        )
                    ).content
                )
                assert entered_all["outcome"]["status"] == "completed"
                assert entered_all["state"]["phase"] == "combat"
                assert [g["id"] for g in entered_all["guidance"]] == ["guides/combat"]

                # 5. ALL (default): combat_act exiting to RunState resolves Run guidance!
                mod.next_observation = run_obs
                exited_all = json.loads(
                    (
                        await caller.post(
                            "/tools/combat_act", json={"steps": [{"kind": "end_turn"}]}
                        )
                    ).content
                )
                assert exited_all["outcome"]["status"] == "completed"
                assert exited_all["state"]["phase"] == "run"
                assert [g["id"] for g in exited_all["guidance"]] == ["guides/run"]
                assert mod.inspect_calls == 1

                # 6. SAME_ROLE: run_act entering CombatState skips Combat guidance.
                mod.next_observation = combat_obs
                entered_same_role = json.loads(
                    (
                        await caller.post(
                            "/tools/run_act?guidance=same_role",
                            json={"steps": [{"kind": "interact", "action": "travel"}]},
                        )
                    ).content
                )
                assert entered_same_role["outcome"]["status"] == "completed"
                assert entered_same_role["state"]["phase"] == "combat"
                assert "guidance" not in entered_same_role

                # 7. run_external accepts ephemeral tool_port=0 and shuts down cleanly on stop.
                stop = asyncio.Event()
                stop.set()
                await run_external(
                    InteractiveOptions("http://127.0.0.1:17877", base_dir / "ext-out"),
                    Configuration(Driver.EXTERNAL, None),
                    tool_port=0,
                    stop_requested=stop,
                )

    asyncio.run(run())


def test_shop_review_not_consumed_on_asgi_disconnect() -> None:
    from starlette.types import Message

    async def run() -> None:
        mod = FakeMod()
        assert isinstance(mod.observation.state, native.RunState)
        curse_card = native.CardEntry(
            kind=native.ObjectKind.CARD,
            definition_id="CARD.DOUBT",
            name="Doubt",
            upgrades=0,
            card_type="curse",
            card_pool="CARD_POOL.CURSE_CARD_POOL",
            rarity="curse",
            is_upgradable=False,
            is_removable=True,
            keywords=(),
            should_retain_this_turn=False,
            exhaust_on_next_play=False,
            has_turn_end_in_hand_effect=True,
            enchantment=None,
            affliction=None,
            cost=native.ResourceCosts(energy=None),
            playable=False,
            previews=(),
        )
        offer_card = native.CardEntry(
            kind=native.ObjectKind.CARD,
            definition_id="CARD.ANGER",
            name="Anger",
            upgrades=0,
            card_type="attack",
            card_pool="CARD_POOL.IRONCLAD_CARD_POOL",
            rarity="common",
            is_upgradable=True,
            is_removable=True,
            keywords=(),
            should_retain_this_turn=False,
            exhaust_on_next_play=False,
            has_turn_end_in_hand_effect=False,
            enchantment=None,
            affliction=None,
            cost=native.ResourceCosts(energy=0),
            playable=True,
            previews=(),
        )
        mod.observation = mod.observation.model_copy(
            update={
                "objects": {
                    **dict(mod.observation.objects),
                    "curse-1": curse_card,
                    "offer-card-entry": offer_card,
                },
                "state": mod.observation.state.model_copy(
                    update={
                        "screen": native.RunScreen.SHOP,
                        "player": mod.observation.state.player.model_copy(update={"gold": 200}),
                        "deck": ("curse-1",),
                        "offers": (
                            native.Offer(
                                ref="offer-remove",
                                kind=native.OfferKind.SERVICE,
                                price=75,
                                stocked=True,
                                actions=("act-remove",),
                                contents=(),
                            ),
                            native.Offer(
                                ref="offer-card",
                                kind=native.OfferKind.CARD,
                                price=60,
                                stocked=True,
                                actions=("act-buy-card",),
                                contents=("offer-card-entry",),
                            ),
                        ),
                        "actions": (
                            native.Action(
                                ref="act-remove",
                                label="Remove a card",
                                enabled=True,
                                subject="offer-remove",
                            ),
                            native.Action(
                                ref="act-buy-card",
                                label="Buy Anger",
                                enabled=True,
                                subject="offer-card",
                            ),
                        ),
                    }
                ),
            }
        )
        async with ExternalBackend(mod.client(), auto_pause=False) as backend:
            app = create_app(backend)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://tools"
            ) as caller:
                await caller.post("/tools/run_inspect", json={"area": "state"})
                buy_req = {"steps": [{"kind": "interact", "action": "act-buy-card"}]}
                body_bytes = json.dumps(buy_req).encode("utf-8")

                # Simulate an ASGI disconnect before the shop_review_required response is sent.
                sent_body = False

                async def receive() -> Message:
                    nonlocal sent_body
                    if not sent_body:
                        sent_body = True
                        return {"type": "http.request", "body": body_bytes, "more_body": False}
                    return {"type": "http.disconnect"}

                # Cover both a Uvicorn-style no-op send and a raising send after disconnect.
                async def noop_send(message: Message) -> None:
                    del message

                async def failing_send(message: Message) -> None:
                    del message
                    raise ConnectionResetError("client disconnected before response")

                scope = {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/tools/run_act",
                    "raw_path": b"/tools/run_act",
                    "query_string": b"",
                    "headers": [(b"content-type", b"application/json")],
                    "client": ("127.0.0.1", 12345),
                    "server": ("127.0.0.1", 17878),
                }
                await app(scope, receive, noop_send)
                assert mod.actions == []
                sent_body = False
                with pytest.raises(ConnectionResetError):
                    await app(scope, receive, failing_send)
                assert mod.actions == []

                # Retrying the same request still receives shop_review_required (not consumed!).
                retry = json.loads((await caller.post("/tools/run_act", json=buy_req)).content)
                assert retry["outcome"]["status"] == "rejected"
                assert retry["outcome"]["reason"]["code"] == "shop_review_required"
                assert mod.actions == []

                # After shop_review_required is actually delivered, submitting proceeds.
                confirmed = json.loads((await caller.post("/tools/run_act", json=buy_req)).content)
                assert confirmed["outcome"]["status"] == "completed"
                assert len(mod.actions) == 1

    asyncio.run(run())


def test_ascension_material_rebind_failure_preserves_confirmed_action_outcome() -> None:
    from sts2_harness.entry_materials import EntryMaterials, MaterialContext
    from sts2_harness.journal import SessionMaterials
    from sts2_harness.material_text import MaterialUnavailable
    from sts2_harness.materials import FileDocuments

    async def run() -> None:
        mod = FakeMod()
        rebind_attempts: list[int | None] = []

        def build_documents(context: MaterialContext) -> FileDocuments:
            rebind_attempts.append(context.ascension)
            if context.ascension is not None:
                raise MaterialUnavailable("Ascension-specific guidance bundle is missing.")
            return FileDocuments(())

        materials = EntryMaterials(
            documents=build_documents,
            settings=SessionMaterials(
                entry_documents_enabled=True,
                act_guidance={},
                battle_guidance=(),
            ),
        )
        async with ExternalBackend(mod.client(), materials=materials, auto_pause=False) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                await caller.post("/tools/run_inspect?guidance=0", json={"area": "state"})
                response = await caller.post(
                    "/tools/run_act",
                    json={"steps": [{"kind": "interact", "action": "travel"}]},
                )
                value = json.loads(response.content)
                assert len(mod.actions) == 1
                assert value["outcome"] == {"status": "completed", "completed_steps": 1}
                assert value["state"] is not None
                assert "guidance" not in value
                assert None in rebind_attempts
                assert mod.observation.run_rules.ascension in rebind_attempts

    asyncio.run(run())


def test_run_notes_read_does_not_expose_new_run_for_stale_action() -> None:
    async def run() -> None:
        mod = FakeMod()
        async with ExternalBackend(mod.client(), auto_pause=False) as backend:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend)), base_url="http://tools"
            ) as caller:
                await caller.post("/tools/run_inspect", json={"area": "state"})
                # Switch to run B without inspecting run B's state.
                mod.observation = mod.observation.model_copy(
                    update={
                        "location": mod.observation.location.model_copy(update={"run_id": "run-b"})
                    }
                )
                read_notes = await caller.post("/tools/run_notes", json={"mode": "read"})
                assert json.loads(read_notes.content)["outcome"] == {"status": "completed"}
                stale_act = await caller.post(
                    "/tools/run_act", json={"steps": [{"kind": "interact", "action": "travel"}]}
                )
                assert json.loads(stale_act.content)["outcome"]["reason"]["code"] == (
                    "reference_expired"
                )
                assert mod.actions == []

    asyncio.run(run())
