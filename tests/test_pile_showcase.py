"""Public-behavior tests for pile showcase: schema gating, soft-filtering, and orchestration."""

import asyncio
import json
from importlib.resources import files
from pathlib import Path

import httpx2 as httpx
import pytest
from pydantic import ValidationError
from test_mod_client import CARD, COMBAT, RUN

from sts2_harness.client import ClientFailureKind, ClientUnavailable, ModClient
from sts2_harness.client import models as native
from sts2_harness.context.models import AutomaticProgress
from sts2_harness.decisions import (
    ActionDecision,
    ActionKind,
    ActionProposal,
    ActionStep,
    ActTask,
    Decision,
    DecisionSource,
    DecisionTask,
)
from sts2_harness.execution import Executed, Execution, resolve_pile_showcase
from sts2_harness.execution.recovery import ToolRecoveryBudget
from sts2_harness.external import ExternalBackend
from sts2_harness.external_http import create_app
from sts2_harness.game import Admitted, LiveGame, RunEnded, RunEndReason, unwrap
from sts2_harness.journal import Manifest, SessionMaterials, current_core_identity
from sts2_harness.live_session import live_session
from sts2_harness.llm.messages import ToolCall
from sts2_harness.loop import CombatFactory, RunFlow
from sts2_harness.note_values import NotesView
from sts2_harness.notes import Notes
from sts2_harness.results import ActionCompleted, ActionToolResult, ExecutionResult, QueryToolResult
from sts2_harness.route_plan import RoutePlan
from sts2_harness.run import ActStart, RunRole
from sts2_harness.shadow_ahead import LookaheadPolicy, MirrorMode, ShadowAheadGame, ShadowHandle
from sts2_harness.tools import ToolCatalog, ToolName
from sts2_harness.tools.inputs import DEFINITIONS, Definition, strip_show_pile_schema, tool_schema


def _card_entry(definition_id: str, name: str) -> dict[str, object]:
    raw = json.loads(CARD)
    raw["definition_id"] = definition_id
    raw["name"] = name
    return raw


def _combat_observation(
    *,
    draw: dict[str, tuple[str, str]] | None = None,
    discard: dict[str, tuple[str, str]] | None = None,
    exhaust: dict[str, tuple[str, str]] | None = None,
) -> native.Observation:
    data = json.loads(COMBAT)
    data["input_readiness"] = "ready"
    data["state"]["screen"] = "combat"
    data["state"]["selection"] = None
    data["state"]["piles"]["hand"] = ["h1"]
    data["state"]["piles"]["draw"] = list((draw or {}).keys())
    data["state"]["piles"]["discard"] = list((discard or {}).keys())
    data["state"]["piles"]["exhaust"] = list((exhaust or {}).keys())
    data["state"]["piles"]["other"] = []
    objects: dict[str, object] = {"h1": _card_entry("CARD.STRIKE", "Strike")}
    for pile_map in (draw or {}, discard or {}, exhaust or {}):
        for ref, (def_id, name) in pile_map.items():
            objects[ref] = _card_entry(def_id, name)
    data["objects"] = objects
    data["descriptions"] = {ref: "Card text." for ref in objects}
    data["modifier_descriptions"] = {}
    data["upgrades"] = {}
    data["generated"] = {}
    return native.Observation.model_validate_json(json.dumps(data))


def _run_observation(*, deck: dict[str, tuple[str, str]] | None = None) -> native.Observation:
    data = json.loads(RUN)
    data["state"]["actions"] = [{"ref": "act:1", "label": "Continue", "enabled": True}]
    data["state"]["deck"] = list((deck or {}).keys())
    objects: dict[str, object] = {}
    for ref, (def_id, name) in (deck or {}).items():
        objects[ref] = _card_entry(def_id, name)
    data["objects"] = objects
    data["descriptions"] = {ref: "Card text." for ref in objects}
    return native.Observation.model_validate_json(json.dumps(data))


class _StaticSource:
    def __init__(self, decision: Decision) -> None:
        self._decision = decision
        self.outcomes: list[ExecutionResult] = []

    async def decide(self, task: DecisionTask, observation: native.Observation) -> Decision:
        return self._decision

    async def accept(self, outcome: ExecutionResult) -> None:
        self.outcomes.append(outcome)


class _StaticRunRole(_StaticSource):
    @property
    def route_plan(self) -> RoutePlan | None:
        return None

    async def enter_act(self, start: ActStart) -> None:
        return None

    def card_progress(self, progress: AutomaticProgress, result: ActionToolResult) -> None:
        return None


class _NoopFlow:
    async def run(self) -> RunEnded:
        return RunEnded(RunEndReason.TERMINAL, None)


def _dummy_catalog(role: native.DecisionOwner, *, pile_showcase: bool) -> ToolCatalog:
    obs = _combat_observation() if role is native.DecisionOwner.COMBAT else _run_observation()

    async def observe() -> native.Observation:
        return obs

    async def inspect(query: native.InspectQuery) -> native.InspectCompleted:
        return native.InspectCompleted(status=native.ResultStatus.COMPLETED, observation=obs)

    async def catalog(request: native.CatalogRequest) -> native.CatalogFailed:
        return native.CatalogFailed(
            status=native.ResultStatus.FAILED,
            error=native.CatalogFailure(
                code=native.ErrorCode.CATALOG_UNAVAILABLE, message="unavailable"
            ),
        )

    return ToolCatalog(
        role,
        observe=observe,
        inspect=inspect,
        catalog=catalog,
        notes=Notes("") if role is native.DecisionOwner.RUN else None,
        pile_showcase=pile_showcase,
    )


def _make_bootstrap(*, instance_id: str, run_id: str, floor: int = 0) -> native.RunBootstrap:
    return native.RunBootstrap(
        game_instance_id=instance_id,
        run_id=run_id,
        canonical_seed="SEED1234",
        game_mode="standard",
        is_custom_game=False,
        character="SILENT",
        ascension=0,
        act=1,
        floor=floor,
        executable_path="/fake/sts2",
        profile_files=native.ProfileFiles(),
        save_idle=True,
        action_queue_empty=True,
        has_run_save=False,
    )


class _OrderedModServer:
    def __init__(
        self,
        observations: list[native.Observation],
        *,
        bootstrap: native.RunBootstrap | None = None,
        action_gate: asyncio.Event | None = None,
    ) -> None:
        self.observations = list(observations)
        self.index = 0
        self.bootstrap = bootstrap
        self.action_gate = action_gate
        self.viewer_events: list[tuple[str, dict[str, object]]] = []
        self.fail_pile_present = False
        self.fail_state = False
        self.reject_next_action = False
        self.pause_on_next_action = False
        self.control_intent = native.ControlIntent.RUNNING
        self.pile_present_gate: asyncio.Event | None = None
        self.pile_present_entered = asyncio.Event()
        self.busy_polls_remaining = 0
        self.busy_polls_on_pile_failure = 0
        self.action_entered = asyncio.Event()

    @property
    def current(self) -> native.Observation:
        return self.observations[min(self.index, len(self.observations) - 1)]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/status":
            if self.busy_polls_remaining > 0:
                self.busy_polls_remaining -= 1
                readiness = native.InputReadiness.BUSY
            else:
                readiness = self.current.input_readiness
            return httpx.Response(
                200,
                content=native.Status(
                    presentation=None,
                    location=self.current.location,
                    control_intent=self.control_intent,
                    input_readiness=readiness,
                    receipt=None,
                ).to_json(),
            )
        if path == "/state":
            if self.fail_state:
                return httpx.Response(502, text="shadow crashed")
            return httpx.Response(
                200,
                content=native.StateCompleted(
                    status=native.ResultStatus.COMPLETED, observation=self.current
                ).to_json(),
            )
        if path == "/run/bootstrap":
            assert self.bootstrap is not None
            return httpx.Response(
                200,
                content=native.RunBootstrapCompleted(
                    status=native.ResultStatus.COMPLETED, bootstrap=self.bootstrap
                ).to_json(),
            )
        if path == "/display":
            body = json.loads(request.content)
            self.viewer_events.append(("/display", body))
            return httpx.Response(200, json={"status": "shown"})
        if path == "/pile/present":
            body = json.loads(request.content)
            self.viewer_events.append(("/pile/present", body))
            self.pile_present_entered.set()
            if self.pile_present_gate is not None:
                await self.pile_present_gate.wait()
            if self.fail_pile_present:
                self.busy_polls_remaining = self.busy_polls_on_pile_failure
                return httpx.Response(502, text="bad gateway")
            return httpx.Response(
                200,
                json={"status": "shown", "shown_cards": len(body.get("cards", []))},
            )
        assert path == "/action"
        self.action_entered.set()
        if self.action_gate is not None:
            await self.action_gate.wait()
        body = json.loads(request.content)
        self.viewer_events.append(("/action", body))
        if self.busy_polls_remaining > 0:
            return httpx.Response(
                200,
                json={
                    "operation_id": body["operation_id"],
                    "status": "rejected",
                    "error": {"code": "native_busy", "message": "pile showcase still closing"},
                },
            )
        if self.pause_on_next_action:
            self.pause_on_next_action = False
            self.control_intent = native.ControlIntent.PAUSED
            return httpx.Response(
                200,
                json={
                    "operation_id": body["operation_id"],
                    "status": "rejected",
                    "error": {"code": "action_unavailable", "message": "Agent control is paused."},
                },
            )
        if self.reject_next_action:
            self.reject_next_action = False
            return httpx.Response(
                200,
                json={
                    "operation_id": body["operation_id"],
                    "status": "rejected",
                    "error": {"code": "action_unavailable", "message": "not legal"},
                },
            )
        if self.index + 1 < len(self.observations):
            self.index += 1
        return httpx.Response(
            200,
            json={
                "operation_id": body["operation_id"],
                "status": "completed",
                "boundary": self.current.input_readiness.value,
            },
        )


class _FakeShadowHandle:
    def __init__(
        self,
        server: _OrderedModServer,
        opening: native.Observation,
        *,
        instance_id: str,
        run_id: str,
    ) -> None:
        self._client = ModClient("http://shadow.test", transport=httpx.MockTransport(server.handle))
        self._live = LiveGame(
            self._client,
            namespace="shadow",
            game_instance_id=instance_id,
            run_id=run_id,
            wait_for_start=False,
        )
        self._opening = opening

    @property
    def live(self) -> LiveGame:
        return self._live

    @property
    def client(self) -> ModClient:
        return self._client

    @property
    def opening(self) -> native.Observation:
        return self._opening

    async def aclose(self) -> None:
        await self._client.__aexit__(None, None, None)


class _FakeSpawner:
    def __init__(self, handles: list[_FakeShadowHandle] | None = None) -> None:
        self._handles = list(handles or [])

    async def spawn_new_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
        return self._handles.pop(0) if self._handles else None

    async def spawn_continue_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
        return None


# ---- 1. Tool Schema & Gating ----


def test_tool_schema_gates_show_pile_and_enforces_domain_constraints() -> None:
    combat_off = tool_schema("combat_act")
    combat_explicit_off = tool_schema("combat_act", pile_showcase=False)
    combat_on = tool_schema("combat_act", pile_showcase=True)
    assert combat_off == combat_explicit_off
    assert isinstance(combat_off["properties"], dict)
    assert "show_pile" not in combat_off["properties"]
    assert isinstance(combat_on["properties"], dict)
    combat_show = combat_on["properties"]["show_pile"]
    assert isinstance(combat_show, dict)
    assert combat_show["required"] == ["pile"]
    assert combat_show["additionalProperties"] is False
    assert isinstance(combat_show["properties"], dict)
    assert combat_show["properties"]["pile"] == {
        "type": "string",
        "enum": ["draw", "discard", "exhaust"],
    }
    combat_cards = combat_show["properties"]["cards"]
    assert isinstance(combat_cards, dict)
    assert combat_cards["maxItems"] == 4
    assert "uniqueItems" not in combat_cards

    run_off = tool_schema("run_act")
    run_on = tool_schema("run_act", pile_showcase=True)
    assert isinstance(run_off["properties"], dict)
    assert "show_pile" not in run_off["properties"]
    assert isinstance(run_on["properties"], dict)
    run_show = run_on["properties"]["show_pile"]
    assert isinstance(run_show, dict)
    assert run_show["required"] == ["pile"]
    assert run_show["additionalProperties"] is False
    assert isinstance(run_show["properties"], dict)
    assert run_show["properties"]["pile"] == {"type": "string", "enum": ["deck"]}
    run_cards = run_show["properties"]["cards"]
    assert isinstance(run_cards, dict)
    assert run_cards["maxItems"] == 4
    assert "uniqueItems" not in run_cards


def test_tool_catalog_dispatches_and_validates_show_pile() -> None:
    async def scenario() -> None:
        combat_on = _dummy_catalog(native.DecisionOwner.COMBAT, pile_showcase=True)
        combat_off = _dummy_catalog(native.DecisionOwner.COMBAT, pile_showcase=False)
        run_on = _dummy_catalog(native.DecisionOwner.RUN, pile_showcase=True)
        run_off = _dummy_catalog(native.DecisionOwner.RUN, pile_showcase=False)

        c_on_def = next(d for d in combat_on.definitions_for("zhs") if d.name == "combat_act")
        c_off_def = next(d for d in combat_off.definitions_for("zhs") if d.name == "combat_act")
        r_on_def = next(d for d in run_on.definitions_for("zhs") if d.name == "run_act")
        r_off_def = next(d for d in run_off.definitions_for("zhs") if d.name == "run_act")

        c_on_props = c_on_def.input_schema()["properties"]
        c_off_props = c_off_def.input_schema()["properties"]
        r_on_props = r_on_def.input_schema()["properties"]
        r_off_props = r_off_def.input_schema()["properties"]
        assert isinstance(c_on_props, dict) and "show_pile" in c_on_props
        assert isinstance(c_off_props, dict) and "show_pile" not in c_off_props
        assert isinstance(r_on_props, dict) and "show_pile" in r_on_props
        assert isinstance(r_off_props, dict) and "show_pile" not in r_off_props

        combat_route = native.RouteKey(
            game_instance_id="game", run_id="run", node_id="node", owner=native.DecisionOwner.COMBAT
        )
        run_route = native.RouteKey(
            game_instance_id="game", run_id="run", node_id="node", owner=native.DecisionOwner.RUN
        )

        # Duplicate card IDs are accepted by schema; deduplication happens at runtime.
        dup_call = ToolCall(
            "c1",
            ToolName.COMBAT_ACT,
            json.dumps(
                {
                    "steps": [{"kind": "end_turn"}],
                    "reason": "Check draw pile.",
                    "show_pile": {"pile": "draw", "cards": ["CARD.A", "CARD.A"]},
                }
            ),
        )
        proposal = await combat_on.dispatch_action(dup_call, ActTask(combat_route))
        assert isinstance(proposal, ActionProposal)
        assert proposal.pile_showcase == native.PileShowcase(
            pile=native.ShowcasePile.DRAW, cards=("CARD.A", "CARD.A")
        )

        # When pile_showcase=False, passing show_pile stays safe and skips showcase.
        skipped = await combat_off.dispatch_action(dup_call, ActTask(combat_route))
        assert isinstance(skipped, ActionProposal)
        assert skipped.pile_showcase is None

        # Wrong pile enum for combat ("deck") or >4 cards is rejected structurally.
        wrong_pile = ToolCall(
            "c2",
            ToolName.COMBAT_ACT,
            json.dumps(
                {
                    "steps": [{"kind": "end_turn"}],
                    "show_pile": {"pile": "deck"},
                }
            ),
        )
        assert isinstance(
            await combat_on.dispatch_action(wrong_pile, ActTask(combat_route)), QueryToolResult
        )

        too_many = ToolCall(
            "c3",
            ToolName.COMBAT_ACT,
            json.dumps(
                {
                    "steps": [{"kind": "end_turn"}],
                    "show_pile": {
                        "pile": "draw",
                        "cards": ["CARD.1", "CARD.2", "CARD.3", "CARD.4", "CARD.5"],
                    },
                }
            ),
        )
        assert isinstance(
            await combat_on.dispatch_action(too_many, ActTask(combat_route)), QueryToolResult
        )

        # Run accepts deck with omitted cards (browse whole deck), rejects draw.
        run_browse = ToolCall(
            "r1",
            ToolName.RUN_ACT,
            json.dumps(
                {
                    "steps": [{"kind": "interact", "action": "act:1"}],
                    "show_pile": {"pile": "deck"},
                }
            ),
        )
        run_prop = await run_on.dispatch_action(run_browse, ActTask(run_route))
        assert isinstance(run_prop, ActionProposal)
        assert run_prop.pile_showcase == native.PileShowcase(pile=native.ShowcasePile.DECK)

        run_wrong = ToolCall(
            "r2",
            ToolName.RUN_ACT,
            json.dumps(
                {
                    "steps": [{"kind": "interact", "action": "act:1"}],
                    "show_pile": {"pile": "draw"},
                }
            ),
        )
        assert isinstance(
            await run_on.dispatch_action(run_wrong, ActTask(run_route)), QueryToolResult
        )

    asyncio.run(scenario())


# ---- 2. ModClient Wire Contract ----


def test_mod_client_present_pile_wire_contract() -> None:
    async def scenario() -> None:
        captured: list[tuple[str, dict[str, object]]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            captured.append((request.url.path, json.loads(request.content)))
            if len(captured) == 1:
                return httpx.Response(200, json={"status": "shown", "shown_cards": 2})
            if len(captured) == 2:
                return httpx.Response(200, json={"status": "skipped", "shown_cards": 0})
            return httpx.Response(502, text="bad gateway")

        route = native.RouteKey(
            game_instance_id="game", run_id="run", node_id="node", owner=native.DecisionOwner.COMBAT
        )
        async with ModClient("http://mod.test", transport=httpx.MockTransport(respond)) as client:
            first = await client.present_pile(
                route, native.ShowcasePile.DISCARD, ("CARD.BASH", "CARD.POMMEL")
            )
            assert first == native.PilePresentReply(
                status=native.PilePresentStatus.SHOWN, shown_cards=2
            )
            second = await client.present_pile(route, native.ShowcasePile.DRAW)
            assert second == native.PilePresentReply(
                status=native.PilePresentStatus.SKIPPED, shown_cards=0
            )
            with pytest.raises(ClientUnavailable) as failure:
                await client.present_pile(route, native.ShowcasePile.EXHAUST, ("CARD.A",))
            assert failure.value.reason is ClientFailureKind.HTTP

        assert captured[0] == (
            "/pile/present",
            {
                "expected_route": route.model_dump(mode="json"),
                "pile": "discard",
                "cards": ["CARD.BASH", "CARD.POMMEL"],
            },
        )
        assert captured[1] == (
            "/pile/present",
            {
                "expected_route": route.model_dump(mode="json"),
                "pile": "draw",
                "cards": [],
            },
        )

    asyncio.run(scenario())


# ---- 3. Runtime Soft-Filtering ----


def test_resolve_pile_showcase_soft_filtering_rules() -> None:
    combat_obs = _combat_observation(
        draw={
            "d1": ("CARD.ALPHA", "Alpha"),
            "d2": ("CARD.BETA", "Beta"),
            "d3": ("CARD.ALPHA", "Alpha+"),
        },
        discard={"x1": ("CARD.GAMMA", "Gamma")},
        exhaust={},
    )
    run_obs = _run_observation(deck={"k1": ("CARD.DEFEND", "Defend"), "k2": ("CARD.BASH", "Bash")})
    empty_run_obs = _run_observation(deck={})

    # Deduplicate preserving order and drop missing IDs.
    assert resolve_pile_showcase(
        native.PileShowcase(
            pile=native.ShowcasePile.DRAW,
            cards=("CARD.BETA", "CARD.MISSING", "CARD.ALPHA", "CARD.BETA"),
        ),
        combat_obs,
    ) == (native.ShowcasePile.DRAW, ("CARD.BETA", "CARD.ALPHA"))

    # Non-empty cards with zero matches -> skip (do NOT browse whole pile).
    assert (
        resolve_pile_showcase(
            native.PileShowcase(pile=native.ShowcasePile.DRAW, cards=("CARD.NOPE", "CARD.GONE")),
            combat_obs,
        )
        is None
    )

    # Empty pile -> skip even when cards omitted or empty.
    assert (
        resolve_pile_showcase(native.PileShowcase(pile=native.ShowcasePile.EXHAUST), combat_obs)
        is None
    )
    assert (
        resolve_pile_showcase(
            native.PileShowcase(pile=native.ShowcasePile.EXHAUST, cards=()), combat_obs
        )
        is None
    )
    assert (
        resolve_pile_showcase(native.PileShowcase(pile=native.ShowcasePile.DECK), empty_run_obs)
        is None
    )

    # Omitted or empty cards on non-empty pile -> browse whole pile with cards=().
    assert resolve_pile_showcase(
        native.PileShowcase(pile=native.ShowcasePile.DISCARD), combat_obs
    ) == (native.ShowcasePile.DISCARD, ())
    assert resolve_pile_showcase(
        native.PileShowcase(pile=native.ShowcasePile.DISCARD, cards=()), combat_obs
    ) == (native.ShowcasePile.DISCARD, ())

    # Run deck filtering and phase guard.
    assert resolve_pile_showcase(
        native.PileShowcase(
            pile=native.ShowcasePile.DECK, cards=("CARD.BASH", "CARD.MISSING", "CARD.BASH")
        ),
        run_obs,
    ) == (native.ShowcasePile.DECK, ("CARD.BASH",))
    assert (
        resolve_pile_showcase(native.PileShowcase(pile=native.ShowcasePile.DECK), combat_obs)
        is None
    )
    assert (
        resolve_pile_showcase(native.PileShowcase(pile=native.ShowcasePile.DRAW), run_obs) is None
    )


# ---- 4. Direct GUI Ordering & Silent Degradation ----


def test_direct_gui_orders_display_then_pile_present_then_action_once_per_batch() -> None:
    async def scenario() -> None:
        obs = _combat_observation(
            draw={
                "d1": ("CARD.ALPHA", "Alpha"),
                "d2": ("CARD.BETA", "Beta"),
            }
        )
        route = native.RouteKey.model_validate(obs.location.model_dump())
        events: list[tuple[str, dict[str, object]]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={
                        "location": obs.location.model_dump(mode="json"),
                        "presentation": None,
                        "control_intent": "running",
                        "input_readiness": "ready",
                        "receipt": None,
                    },
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=obs
                    ).to_json(),
                )
            body = json.loads(request.content)
            events.append((request.url.path, body))
            if request.url.path == "/display":
                return httpx.Response(200, json={"status": "shown"})
            if request.url.path == "/pile/present":
                return httpx.Response(200, json={"status": "shown", "shown_cards": 2})
            assert request.url.path == "/action"
            return httpx.Response(
                200,
                json={
                    "operation_id": body["operation_id"],
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        proposal = ActionProposal(
            steps=(
                ActionStep(ActionKind.PLAY_CARD, "h1", "e1"),
                ActionStep(ActionKind.END_TURN),
            ),
            reason="Set up next turn draw.",
            pile_showcase=native.PileShowcase(
                pile=native.ShowcasePile.DRAW,
                cards=("CARD.BETA", "CARD.MISSING", "CARD.ALPHA", "CARD.BETA"),
            ),
        )
        source = _StaticSource(ActionDecision(proposal))
        async with ModClient("http://mod", transport=httpx.MockTransport(respond)) as client:
            execution = Execution(
                LiveGame(
                    client,
                    namespace="test",
                    game_instance_id="game",
                    run_id="run",
                    wait_for_start=False,
                ),
                game_instance_id="game",
                run_id="run",
                display=client.display,
                present_pile=client.present_pile,
            )
            result = await execution.run_unit(source, ActTask(route))

        assert isinstance(result, Executed)
        assert result.outcome.outcome == ActionCompleted(completed_steps=2)
        assert [path for path, _ in events] == [
            "/display",
            "/pile/present",
            "/action",
            "/action",
        ]
        assert events[0][1] == {"reason": "Set up next turn draw."}
        assert events[1][1] == {
            "expected_route": route.model_dump(mode="json"),
            "pile": "draw",
            "cards": ["CARD.BETA", "CARD.ALPHA"],
        }

    asyncio.run(scenario())


def test_direct_gui_skips_pile_present_when_cards_all_miss_or_pile_empty() -> None:
    async def scenario() -> None:
        obs = _combat_observation(draw={"d1": ("CARD.ALPHA", "Alpha")}, exhaust={})
        route = native.RouteKey.model_validate(obs.location.model_dump())
        events: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={
                        "location": obs.location.model_dump(mode="json"),
                        "presentation": None,
                        "control_intent": "running",
                        "input_readiness": "ready",
                        "receipt": None,
                    },
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=obs
                    ).to_json(),
                )
            events.append(request.url.path)
            if request.url.path == "/pile/present":
                return httpx.Response(200, json={"status": "shown", "shown_cards": 0})
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "operation_id": body["operation_id"],
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        async with ModClient("http://mod", transport=httpx.MockTransport(respond)) as client:
            execution = Execution(
                LiveGame(
                    client,
                    namespace="test",
                    game_instance_id="game",
                    run_id="run",
                    wait_for_start=False,
                ),
                game_instance_id="game",
                run_id="run",
                present_pile=client.present_pile,
            )
            miss_proposal = ActionProposal(
                steps=(ActionStep(ActionKind.END_TURN),),
                pile_showcase=native.PileShowcase(
                    pile=native.ShowcasePile.DRAW, cards=("CARD.ABSENT",)
                ),
            )
            res1 = await execution.run_unit(
                _StaticSource(ActionDecision(miss_proposal)), ActTask(route)
            )
            empty_proposal = ActionProposal(
                steps=(ActionStep(ActionKind.END_TURN),),
                pile_showcase=native.PileShowcase(pile=native.ShowcasePile.EXHAUST),
            )
            res2 = await execution.run_unit(
                _StaticSource(ActionDecision(empty_proposal)), ActTask(route)
            )

        assert isinstance(res1, Executed)
        assert res1.outcome.outcome == ActionCompleted(completed_steps=1)
        assert isinstance(res2, Executed)
        assert res2.outcome.outcome == ActionCompleted(completed_steps=1)
        assert events == ["/action", "/action"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure_mode",
    ("skipped", "aborted", "http_400", "http_500", "http_502", "bad_json", "timeout", "connect"),
)
def test_pile_present_degrades_silently_without_blocking_steps(failure_mode: str) -> None:
    async def scenario() -> None:
        obs = _combat_observation(draw={"d1": ("CARD.ALPHA", "Alpha")})
        route = native.RouteKey.model_validate(obs.location.model_dump())
        pile_called = 0
        actions: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            nonlocal pile_called
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    json={
                        "location": obs.location.model_dump(mode="json"),
                        "presentation": None,
                        "control_intent": "running",
                        "input_readiness": "ready",
                        "receipt": None,
                    },
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=obs
                    ).to_json(),
                )
            if request.url.path == "/pile/present":
                pile_called += 1
                if failure_mode == "skipped":
                    return httpx.Response(200, json={"status": "skipped", "shown_cards": 0})
                if failure_mode == "aborted":
                    return httpx.Response(200, json={"status": "aborted", "shown_cards": 0})
                if failure_mode == "http_400":
                    return httpx.Response(
                        400,
                        json={
                            "status": "rejected",
                            "error": {
                                "code": "invalid_request",
                                "message": "bad",
                                "fields": ["pile"],
                            },
                        },
                    )
                if failure_mode == "http_500":
                    return httpx.Response(
                        500,
                        json={
                            "status": "failed",
                            "error": {"code": "internal_error", "message": "boom"},
                        },
                    )
                if failure_mode == "http_502":
                    return httpx.Response(502, text="bad gateway")
                if failure_mode == "bad_json":
                    return httpx.Response(200, content=b"{not-json")
                if failure_mode == "timeout":
                    raise httpx.ReadTimeout("timed out")
                raise httpx.ConnectError("refused")
            assert request.url.path == "/action"
            body = native.StepRequest.model_validate_json(request.content)
            actions.append(body.step.kind.value)
            return httpx.Response(
                200,
                json={
                    "operation_id": body.operation_id,
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        proposal = ActionProposal(
            steps=(ActionStep(ActionKind.END_TURN),),
            pile_showcase=native.PileShowcase(pile=native.ShowcasePile.DRAW, cards=("CARD.ALPHA",)),
        )
        source = _StaticSource(ActionDecision(proposal))
        async with ModClient("http://mod", transport=httpx.MockTransport(respond)) as client:
            execution = Execution(
                LiveGame(
                    client,
                    namespace="test",
                    game_instance_id="game",
                    run_id="run",
                    wait_for_start=False,
                ),
                game_instance_id="game",
                run_id="run",
                present_pile=client.present_pile,
            )
            result = await execution.run_unit(source, ActTask(route))

        assert pile_called == 1
        assert isinstance(result, Executed)
        assert result.outcome.outcome == ActionCompleted(completed_steps=1)
        assert actions == ["end_turn"]

    asyncio.run(scenario())


# ---- 5. External HTTP Gating & Safe Skip ----


def test_external_http_gates_show_pile_and_skips_safely_when_disabled() -> None:
    async def scenario() -> None:
        obs = _run_observation(deck={"k1": ("CARD.BASH", "Bash")})
        pile_requests: list[dict[str, object]] = []
        action_requests: list[dict[str, object]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/control":
                return httpx.Response(200, json={"mode": "paused"})
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    content=native.Status(
                        presentation=None,
                        location=obs.location,
                        control_intent=native.ControlIntent.RUNNING,
                        input_readiness=obs.input_readiness,
                        receipt=None,
                    ).to_json(),
                )
            if request.url.path == "/state":
                return httpx.Response(
                    200,
                    content=native.StateCompleted(
                        status=native.ResultStatus.COMPLETED, observation=obs
                    ).to_json(),
                )
            if request.url.path == "/pile/present":
                pile_requests.append(json.loads(request.content))
                return httpx.Response(200, json={"status": "shown", "shown_cards": 1})
            assert request.url.path == "/action"
            body = json.loads(request.content)
            action_requests.append(body)
            return httpx.Response(
                200,
                json={
                    "operation_id": body["operation_id"],
                    "status": "completed",
                    "boundary": "ready",
                },
            )

        # Disabled: /tools hides show_pile, yet passing show_pile still succeeds and skips present.
        async with ExternalBackend(
            ModClient("http://mod", transport=httpx.MockTransport(respond)),
            auto_pause=False,
            pile_showcase=False,
        ) as backend_off:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend_off)),
                base_url="http://tools",
            ) as caller:
                discovery = json.loads((await caller.get("/tools")).content)
                run_def = next(i for i in discovery["roles"]["run"] if i["name"] == "run_act")
                combat_def = next(
                    i for i in discovery["roles"]["combat"] if i["name"] == "combat_act"
                )
                assert "show_pile" not in run_def["input_schema"]["properties"]
                assert "show_pile" not in combat_def["input_schema"]["properties"]

                await caller.post("/tools/run_inspect", json={"area": "state"})
                reply = await caller.post(
                    "/tools/run_act",
                    json={
                        "steps": [{"kind": "interact", "action": "act:1"}],
                        "show_pile": {"pile": "deck", "cards": ["CARD.BASH"]},
                    },
                )
                assert json.loads(reply.content)["outcome"] == {
                    "status": "completed",
                    "completed_steps": 1,
                }
        assert pile_requests == []
        assert len(action_requests) == 1

        # Enabled: /tools exposes show_pile and POST /pile/present runs before /action.
        async with ExternalBackend(
            ModClient("http://mod", transport=httpx.MockTransport(respond)),
            auto_pause=False,
            pile_showcase=True,
        ) as backend_on:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(backend_on)),
                base_url="http://tools",
            ) as caller:
                discovery = json.loads((await caller.get("/tools")).content)
                run_def = next(i for i in discovery["roles"]["run"] if i["name"] == "run_act")
                combat_def = next(
                    i for i in discovery["roles"]["combat"] if i["name"] == "combat_act"
                )
                assert "show_pile" in run_def["input_schema"]["properties"]
                assert "show_pile" in combat_def["input_schema"]["properties"]

                await caller.post("/tools/run_inspect", json={"area": "state"})
                reply = await caller.post(
                    "/tools/run_act",
                    json={
                        "steps": [{"kind": "interact", "action": "act:1"}],
                        "show_pile": {"pile": "deck", "cards": ["CARD.BASH"]},
                    },
                )
                assert json.loads(reply.content)["outcome"] == {
                    "status": "completed",
                    "completed_steps": 1,
                }
        assert len(pile_requests) == 1
        assert pile_requests[0]["pile"] == "deck"
        assert pile_requests[0]["cards"] == ["CARD.BASH"]

    asyncio.run(scenario())


# ---- 6. live_session Independent Gating ----


def test_live_session_decouples_pile_showcase_from_display_reasons(tmp_path: Path) -> None:
    async def scenario() -> None:
        obs = _run_observation(deck={"k1": ("CARD.BASH", "Bash")})
        route = native.RouteKey.model_validate(obs.location.model_dump())

        def make_manifest(recording_id: str) -> Manifest:
            return Manifest(
                minimal=False,
                materials=SessionMaterials(
                    entry_documents_enabled=False, act_guidance={}, battle_guidance=()
                ),
                recording_id=recording_id,
                game_instance_id="game",
                run_id="run",
                initial_notes="",
                **current_core_identity(),
            )

        async def run_case(
            recording_id: str, *, display_reasons: bool, pile_showcase: bool
        ) -> list[str]:
            seen_paths: list[str] = []

            def respond(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/status":
                    return httpx.Response(
                        200,
                        content=native.Status(
                            presentation=None,
                            location=obs.location,
                            control_intent=native.ControlIntent.RUNNING,
                            input_readiness=obs.input_readiness,
                            receipt=None,
                        ).to_json(),
                    )
                if request.url.path == "/state":
                    return httpx.Response(
                        200,
                        content=native.StateCompleted(
                            status=native.ResultStatus.COMPLETED, observation=obs
                        ).to_json(),
                    )
                seen_paths.append(request.url.path)
                if request.url.path == "/display":
                    return httpx.Response(200, json={"status": "shown"})
                if request.url.path == "/pile/present":
                    return httpx.Response(200, json={"status": "shown", "shown_cards": 1})
                body = json.loads(request.content)
                return httpx.Response(
                    200,
                    json={
                        "operation_id": body["operation_id"],
                        "status": "completed",
                        "boundary": "ready",
                    },
                )

            proposal = ActionProposal(
                steps=(ActionStep(ActionKind.INTERACT, "act:1"),),
                reason="Check deck before acting.",
                pile_showcase=native.PileShowcase(
                    pile=native.ShowcasePile.DECK, cards=("CARD.BASH",)
                ),
            )

            def make_run(
                execution: Execution, notes: Notes, recovery: ToolRecoveryBudget
            ) -> RunRole:
                return _StaticRunRole(ActionDecision(proposal))

            def make_combat(
                execution: Execution,
                recovery: ToolRecoveryBudget,
                opening: native.Observation,
                notes: NotesView,
            ) -> DecisionSource:
                return _StaticSource(ActionDecision(proposal))

            def make_flow(
                execution: Execution,
                recovery: ToolRecoveryBudget,
                notes: Notes,
                run: RunRole,
                combat: CombatFactory,
            ) -> RunFlow:
                return _NoopFlow()

            async with live_session(
                ModClient("http://mod", transport=httpx.MockTransport(respond)),
                make_manifest(recording_id),
                tmp_path / f"{recording_id}.sqlite",
                run_factory=make_run,
                combat_factory=make_combat,
                flow_factory=make_flow,
                display_reasons=display_reasons,
                pile_showcase=pile_showcase,
            ) as session:
                result = await session.execution.run_unit(
                    _StaticSource(ActionDecision(proposal)), ActTask(route)
                )
                assert isinstance(result, Executed)
                assert result.outcome.outcome == ActionCompleted(completed_steps=1)
            return seen_paths

        assert await run_case("only-pile", display_reasons=False, pile_showcase=True) == [
            "/pile/present",
            "/action",
        ]
        assert await run_case("only-display", display_reasons=True, pile_showcase=False) == [
            "/display",
            "/action",
        ]

    asyncio.run(scenario())


# ---- 7. Shadow-Ahead Queuing & Foreground Replay Ordering ----


@pytest.mark.parametrize("fail_gui_pile_present", (False, True))
def test_shadow_ahead_queues_pile_showcase_and_replays_in_order_on_gui(
    tmp_path: Path, fail_gui_pile_present: bool
) -> None:
    async def scenario() -> None:
        gui_obs1 = _run_observation(deck={"g-k1": ("CARD.BASH", "Bash")}).model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        gui_obs2 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=2),
                "location": gui_obs1.location.model_copy(update={"node_id": "g-n2"}),
                "state": gui_obs1.state.model_copy(
                    update={
                        "progress": gui_obs1.state.progress.model_copy(update={"floor": 1}),
                    }
                ),
            }
        )
        sh_obs1 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        sh_obs2 = gui_obs2.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=2),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n2",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )

        action_gate = asyncio.Event()
        gui_server = _OrderedModServer(
            [gui_obs1, gui_obs2],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
            action_gate=action_gate,
        )
        gui_server.fail_pile_present = fail_gui_pile_present
        sh_server = _OrderedModServer([sh_obs1, sh_obs2])
        sh_handle = _FakeShadowHandle(sh_server, sh_obs1, instance_id="sh-1", run_id="run-s")
        spawner = _FakeSpawner([sh_handle])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                policy=LookaheadPolicy.OVERLAP_1,
                output_directory=tmp_path,
            )
            try:
                admitted = await game.admit()
                assert isinstance(admitted.outcome, Admitted) and admitted.outcome.allowed
                assert game.mode is MirrorMode.SHADOW_AHEAD

                route1 = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.display_for_viewer("Checking deck.")
                pile_reply = await game.present_pile_for_viewer(
                    route1, native.ShowcasePile.DECK, ("CARD.BASH",)
                )
                assert pile_reply == native.PilePresentReply(
                    status=native.PilePresentStatus.SHOWN, shown_cards=1
                )
                # Shadow settles immediately without ever receiving /pile/present.
                settled = unwrap(
                    await game.settle(
                        route1, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptCompleted)
                assert not any(path == "/pile/present" for path, _ in sh_server.viewer_events)

                # Release foreground GUI action and verify display -> pile/present -> action order.
                await asyncio.wait_for(gui_server.action_entered.wait(), timeout=2.0)
                action_gate.set()
                for _ in range(50):
                    if game.gui_idle:
                        break
                    await asyncio.sleep(0.01)
                assert game.gui_idle
                assert game.diverged_reason is None
                assert [path for path, _ in gui_server.viewer_events] == [
                    "/display",
                    "/pile/present",
                    "/action",
                ]
                assert gui_server.viewer_events[1][1] == {
                    "expected_route": route1.model_dump(mode="json"),
                    "pile": "deck",
                    "cards": ["CARD.BASH"],
                }
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_ahead_clears_pending_pile_showcase_on_rejected_step(tmp_path: Path) -> None:
    async def scenario() -> None:
        gui_obs1 = _run_observation(deck={"g-k1": ("CARD.BASH", "Bash")}).model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        gui_obs2 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=2),
                "location": gui_obs1.location.model_copy(update={"node_id": "g-n2"}),
                "state": gui_obs1.state.model_copy(
                    update={"progress": gui_obs1.state.progress.model_copy(update={"floor": 1})}
                ),
            }
        )
        sh_obs1 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        sh_obs2 = gui_obs2.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=2),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n2",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        gui_server = _OrderedModServer(
            [gui_obs1, gui_obs2],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
        )
        sh_server = _OrderedModServer([sh_obs1, sh_obs2])
        sh_server.reject_next_action = True
        spawner = _FakeSpawner(
            [_FakeShadowHandle(sh_server, sh_obs1, instance_id="sh-1", run_id="run-s")]
        )

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                output_directory=tmp_path,
            )
            try:
                assert isinstance((await game.admit()).outcome, Admitted)
                route = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present_pile_for_viewer(route, native.ShowcasePile.DECK, ("CARD.BASH",))
                rejected = unwrap(
                    await game.settle(
                        route, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(rejected.receipt, native.ReceiptRejected)

                # Subsequent legal step without a pile showcase must not replay the stale one.
                accepted = unwrap(
                    await game.settle(
                        route, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(accepted.receipt, native.ReceiptCompleted)
                for _ in range(50):
                    if game.gui_idle and gui_server.viewer_events:
                        break
                    await asyncio.sleep(0.01)
                assert [path for path, _ in gui_server.viewer_events] == ["/action"]
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_ahead_direct_gui_calls_pile_present_directly_and_tolerates_gui_failure(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        obs1 = _run_observation(deck={"k1": ("CARD.BASH", "Bash")}).model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        obs2 = obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=2),
                "location": obs1.location.model_copy(update={"node_id": "g-n2"}),
            }
        )
        gui_server = _OrderedModServer(
            [obs1, obs2],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
        )
        gui_server.fail_pile_present = True
        spawner = _FakeSpawner()  # Returns None -> stays in DIRECT_GUI mode.

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                output_directory=tmp_path,
            )
            try:
                execution = Execution(
                    game,
                    game_instance_id="gui-1",
                    run_id="run-g",
                    display=game.display_for_viewer,
                    present_pile=game.present_pile_for_viewer,
                )
                route = native.RouteKey.model_validate(obs1.location.model_dump())
                proposal = ActionProposal(
                    steps=(ActionStep(ActionKind.INTERACT, "act:1"),),
                    reason="Direct fallback check.",
                    pile_showcase=native.PileShowcase(
                        pile=native.ShowcasePile.DECK, cards=("CARD.BASH",)
                    ),
                )
                result = await execution.run_unit(
                    _StaticSource(ActionDecision(proposal)), ActTask(route)
                )
                assert game.mode is MirrorMode.DIRECT_GUI
                assert isinstance(result, Executed)
                assert result.outcome.outcome == ActionCompleted(completed_steps=1)
                assert [path for path, _ in gui_server.viewer_events] == [
                    "/display",
                    "/pile/present",
                    "/action",
                ]
            finally:
                await game.aclose()

    asyncio.run(scenario())


# ---- 8. Review Regression Tests ----


def test_pile_present_request_rejects_whitespace_only_card_ids() -> None:
    route = native.RouteKey(
        game_instance_id="game",
        run_id="run",
        node_id="n1",
        owner=native.DecisionOwner.RUN,
    )
    for bad in ("", " ", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            native.PilePresentRequest(
                expected_route=route,
                pile=native.ShowcasePile.DECK,
                cards=(bad,),
            )

    valid = native.PilePresentRequest(
        expected_route=route,
        pile=native.ShowcasePile.DECK,
        cards=("CARD.BASH",),
    )
    assert valid.cards == ("CARD.BASH",)


def test_show_pile_descriptions_and_shared_strip_helper() -> None:
    external_run_act = Definition.model_validate_json(
        files("sts2_harness.tools").joinpath("external-run-act.json").read_text(encoding="utf-8"),
        strict=True,
    )
    checked = [
        next(item for item in DEFINITIONS if item.name == ToolName.COMBAT_ACT),
        next(item for item in DEFINITIONS if item.name == ToolName.RUN_ACT),
        external_run_act,
    ]
    for definition in checked:
        properties = definition.input_schema["properties"]
        assert isinstance(properties, dict)
        show_pile = properties["show_pile"]
        assert isinstance(show_pile, dict)
        description = show_pile["description"]
        assert isinstance(description, str)
        assert "alongside your reason" in description
        assert "while your reason is shown" not in description

        stripped = strip_show_pile_schema(
            definition.name, definition.input_schema, pile_showcase=False
        )
        stripped_props = stripped["properties"]
        assert isinstance(stripped_props, dict)
        assert "show_pile" not in stripped_props

        kept = strip_show_pile_schema(definition.name, definition.input_schema, pile_showcase=True)
        assert kept is definition.input_schema

    inspect_def = next(item for item in DEFINITIONS if item.name == ToolName.RUN_INSPECT)
    assert (
        strip_show_pile_schema(inspect_def.name, inspect_def.input_schema, pile_showcase=False)
        is inspect_def.input_schema
    )


def test_execution_pile_showcase_transport_failure_waits_for_not_busy() -> None:
    async def scenario() -> None:
        obs = _run_observation(deck={"k1": ("CARD.BASH", "Bash")})
        route = native.RouteKey.model_validate(obs.location.model_dump())
        server = _OrderedModServer([obs])
        server.fail_pile_present = True
        server.busy_polls_on_pile_failure = 2

        async def fast_wait(_seconds: float) -> None:
            await asyncio.sleep(0)

        async with ModClient("http://mod", transport=httpx.MockTransport(server.handle)) as client:
            game = LiveGame(
                client,
                namespace="ns",
                game_instance_id="game",
                run_id="run",
                wait=fast_wait,
            )
            execution = Execution(
                game,
                game_instance_id="game",
                run_id="run",
                present_pile=client.present_pile,
                read_status=client.status,
                wait=fast_wait,
            )
            proposal = ActionProposal(
                steps=(ActionStep(ActionKind.INTERACT, "act:1"),),
                reason="Checking deck.",
                pile_showcase=native.PileShowcase(
                    pile=native.ShowcasePile.DECK, cards=("CARD.BASH",)
                ),
            )
            result = await execution.run_unit(
                _StaticSource(ActionDecision(proposal)), ActTask(route)
            )
            assert isinstance(result, Executed)
            assert result.outcome.outcome == ActionCompleted(completed_steps=1)
            assert server.busy_polls_remaining == 0
            assert [path for path, _ in server.viewer_events] == ["/pile/present", "/action"]

    asyncio.run(scenario())


def test_shadow_ahead_mirror_transport_failure_waits_for_not_busy(tmp_path: Path) -> None:
    async def scenario() -> None:
        gui_obs1 = _run_observation(deck={"g-k1": ("CARD.BASH", "Bash")}).model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        gui_obs2 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=2),
                "location": gui_obs1.location.model_copy(update={"node_id": "g-n2"}),
                "state": gui_obs1.state.model_copy(
                    update={"progress": gui_obs1.state.progress.model_copy(update={"floor": 1})}
                ),
            }
        )
        sh_obs1 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        sh_obs2 = gui_obs2.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=2),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n2",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )

        gui_server = _OrderedModServer(
            [gui_obs1, gui_obs2],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
        )
        gui_server.fail_pile_present = True
        gui_server.busy_polls_on_pile_failure = 2
        sh_server = _OrderedModServer([sh_obs1, sh_obs2])
        spawner = _FakeSpawner(
            [_FakeShadowHandle(sh_server, sh_obs1, instance_id="sh-1", run_id="run-s")]
        )

        async def fast_wait(_seconds: float) -> None:
            await asyncio.sleep(0)

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
                wait=fast_wait,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                output_directory=tmp_path,
                wait=fast_wait,
            )
            try:
                assert isinstance((await game.admit()).outcome, Admitted)
                route = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present_pile_for_viewer(route, native.ShowcasePile.DECK, ("CARD.BASH",))
                settled = unwrap(
                    await game.settle(
                        route, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptCompleted)
                for _ in range(100):
                    if game.gui_idle and len(gui_server.viewer_events) >= 2:
                        break
                    await asyncio.sleep(0.01)
                assert game.gui_idle
                assert game.diverged_reason is None
                assert gui_server.busy_polls_remaining == 0
                assert [path for path, _ in gui_server.viewer_events] == [
                    "/pile/present",
                    "/action",
                ]
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_ahead_fault_drain_skips_and_cancels_slow_pile_showcase(tmp_path: Path) -> None:
    async def scenario() -> None:
        def make_run_obs(
            inst: str, run_id: str, seq: int, node: str, floor: int
        ) -> native.Observation:
            base = _run_observation(deck={"g-k1": ("CARD.BASH", "Bash")})
            return base.model_copy(
                update={
                    "stamp": native.Stamp(game_instance_id=inst, observation_sequence=seq),
                    "location": native.Location(
                        game_instance_id=inst,
                        run_id=run_id,
                        node_id=node,
                        owner=native.DecisionOwner.RUN,
                    ),
                    "state": base.state.model_copy(
                        update={"progress": base.state.progress.model_copy(update={"floor": floor})}
                    ),
                }
            )

        gui_obs = [
            make_run_obs("gui-1", "run-g", 1, "g-n1", 0),
            make_run_obs("gui-1", "run-g", 2, "g-n2", 1),
            make_run_obs("gui-1", "run-g", 3, "g-n3", 2),
        ]
        sh_obs = [
            make_run_obs("sh-1", "run-s", 1, "s-n1", 0),
            make_run_obs("sh-1", "run-s", 2, "s-n2", 1),
            make_run_obs("sh-1", "run-s", 3, "s-n3", 2),
        ]

        never_set = asyncio.Event()
        gui_server = _OrderedModServer(
            gui_obs,
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
        )
        gui_server.pile_present_gate = never_set
        sh_server = _OrderedModServer(sh_obs)
        spawner = _FakeSpawner(
            [_FakeShadowHandle(sh_server, sh_obs[0], instance_id="sh-1", run_id="run-s")]
        )

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                policy=LookaheadPolicy.BUFFER_1,
                output_directory=tmp_path,
            )
            try:
                assert isinstance((await game.admit()).outcome, Admitted)
                assert game.mode is MirrorMode.SHADOW_AHEAD
                route1 = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present_pile_for_viewer(route1, native.ShowcasePile.DECK, ("CARD.BASH",))
                settled1 = unwrap(
                    await game.settle(
                        route1, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(settled1.receipt, native.ReceiptCompleted)
                # Wait until step 1 is blocked inside the slow /pile/present on GUI.
                await asyncio.wait_for(gui_server.pile_present_entered.wait(), timeout=2.0)

                # Queue step 2 (also with a showcase) while step 1 is stuck in showcase.
                obs2 = unwrap(await game.observe()).observation
                route2 = native.RouteKey.model_validate(obs2.location.model_dump())
                await game.present_pile_for_viewer(route2, native.ShowcasePile.DECK, ("CARD.BASH",))
                settled2 = unwrap(
                    await game.settle(
                        route2, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(settled2.receipt, native.ReceiptCompleted)

                # Crash shadow worker and trigger fault drain via observe(); must drain both
                # confirmed /action steps immediately without waiting on slow showcases!
                sh_server.fail_state = True
                recovered = unwrap(await asyncio.wait_for(game.observe(), timeout=2.0)).observation
                assert game.mode is MirrorMode.DIRECT_GUI
                assert recovered.location.node_id == "g-n3"
                action_count = sum(1 for path, _ in gui_server.viewer_events if path == "/action")
                pile_count = sum(
                    1 for path, _ in gui_server.viewer_events if path == "/pile/present"
                )
                assert action_count == 2
                # Step 2's optional showcase was skipped completely during drain!
                assert pile_count == 1
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_ahead_terminal_drain_skips_optional_pile_showcases(tmp_path: Path) -> None:
    async def scenario() -> None:
        base_gui = _run_observation(deck={"gui-k1": ("CARD.BASH", "Bash")})
        gui_obs1 = base_gui.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        assert isinstance(gui_obs1.state, native.RunState)
        terminal_state = native.TerminalState(
            control=native.StateControl.UNAVAILABLE,
            progress=gui_obs1.state.progress,
            player=native.Player.model_validate(gui_obs1.state.player.model_dump()),
            relics=gui_obs1.state.relics,
            potions=gui_obs1.state.potions,
            actions=(),
            selection=None,
            phase=native.Phase.TERMINAL,
            screen=native.TerminalScreen.RUN_COMPLETE,
            result=native.TerminalResult.VICTORY,
            deck=gui_obs1.state.deck,
        )
        gui_terminal = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=2),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n2",
                    owner=None,
                ),
                "input_readiness": native.InputReadiness.TERMINAL,
                "state": terminal_state,
            }
        )
        sh_obs1 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        sh_terminal = gui_terminal.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=2),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n2",
                    owner=None,
                ),
            }
        )

        never_set = asyncio.Event()
        gui_server = _OrderedModServer(
            [gui_obs1, gui_terminal],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
        )
        gui_server.pile_present_gate = never_set
        sh_server = _OrderedModServer([sh_obs1, sh_terminal])
        spawner = _FakeSpawner(
            [_FakeShadowHandle(sh_server, sh_obs1, instance_id="sh-1", run_id="run-s")]
        )

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                terminal_drain_timeout_seconds=1.0,
                output_directory=tmp_path,
            )
            try:
                assert isinstance((await game.admit()).outcome, Admitted)
                route = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present_pile_for_viewer(route, native.ShowcasePile.DECK, ("CARD.BASH",))
                settled = unwrap(
                    await asyncio.wait_for(
                        game.settle(
                            route, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                        ),
                        timeout=2.0,
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptCompleted)
                assert settled.receipt.boundary is native.InputReadiness.TERMINAL
                assert [path for path, _ in gui_server.viewer_events] == ["/action"]
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_ahead_clears_pending_pile_showcase_on_unmappable_route_early_return(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        gui_obs1 = _run_observation(deck={"g-k1": ("CARD.BASH", "Bash")}).model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        gui_obs2 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=2),
                "location": gui_obs1.location.model_copy(update={"node_id": "g-n2"}),
                "state": gui_obs1.state.model_copy(
                    update={"progress": gui_obs1.state.progress.model_copy(update={"floor": 1})}
                ),
            }
        )
        sh_obs1 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        sh_obs2 = gui_obs2.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=2),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n2",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )

        gui_server = _OrderedModServer(
            [gui_obs1, gui_obs2],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
        )
        sh_server = _OrderedModServer([sh_obs1, sh_obs2])
        spawner = _FakeSpawner(
            [_FakeShadowHandle(sh_server, sh_obs1, instance_id="sh-1", run_id="run-s")]
        )

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                output_directory=tmp_path,
            )
            try:
                assert isinstance((await game.admit()).outcome, Admitted)
                stale_route = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="unmapped-node",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present_pile_for_viewer(
                    stale_route, native.ShowcasePile.DECK, ("CARD.BASH",)
                )
                rejected = unwrap(
                    await game.settle(
                        stale_route, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(rejected.receipt, native.ReceiptRejected)

                valid_route = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                accepted = unwrap(
                    await game.settle(
                        valid_route, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(accepted.receipt, native.ReceiptCompleted)
                for _ in range(50):
                    if game.gui_idle and gui_server.viewer_events:
                        break
                    await asyncio.sleep(0.01)
                assert [path for path, _ in gui_server.viewer_events] == ["/action"]
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_ahead_pause_requeue_does_not_replay_pile_showcase(tmp_path: Path) -> None:
    async def scenario() -> None:
        gui_obs1 = _run_observation(deck={"g-k1": ("CARD.BASH", "Bash")}).model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        gui_obs2 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="gui-1", observation_sequence=2),
                "location": gui_obs1.location.model_copy(update={"node_id": "g-n2"}),
                "state": gui_obs1.state.model_copy(
                    update={"progress": gui_obs1.state.progress.model_copy(update={"floor": 1})}
                ),
            }
        )
        sh_obs1 = gui_obs1.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=1),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n1",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )
        sh_obs2 = gui_obs2.model_copy(
            update={
                "stamp": native.Stamp(game_instance_id="sh-1", observation_sequence=2),
                "location": native.Location(
                    game_instance_id="sh-1",
                    run_id="run-s",
                    node_id="s-n2",
                    owner=native.DecisionOwner.RUN,
                ),
            }
        )

        gui_server = _OrderedModServer(
            [gui_obs1, gui_obs2],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", floor=0),
        )
        gui_server.pause_on_next_action = True
        sh_server = _OrderedModServer([sh_obs1, sh_obs2])
        spawner = _FakeSpawner(
            [_FakeShadowHandle(sh_server, sh_obs1, instance_id="sh-1", run_id="run-s")]
        )

        async def fast_wait(_seconds: float) -> None:
            await asyncio.sleep(0.005)

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=False,
                wait=fast_wait,
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui-1",
                gui_run_id="run-g",
                output_directory=tmp_path,
                wait=fast_wait,
            )
            try:
                assert isinstance((await game.admit()).outcome, Admitted)
                route = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present_pile_for_viewer(route, native.ShowcasePile.DECK, ("CARD.BASH",))
                settled = unwrap(
                    await game.settle(
                        route, native.Interact(kind=native.StepKind.INTERACT, action="act:1")
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptCompleted)

                # Wait until GUI hits pause on the first /action attempt and re-queues the step.
                await asyncio.wait_for(gui_server.action_entered.wait(), timeout=2.0)
                for _ in range(50):
                    if gui_server.control_intent is native.ControlIntent.PAUSED:
                        break
                    await asyncio.sleep(0.01)
                assert gui_server.control_intent is native.ControlIntent.PAUSED

                # Resume GUI and let the re-queued step finish.
                gui_server.control_intent = native.ControlIntent.RUNNING
                for _ in range(100):
                    if game.gui_idle:
                        break
                    await asyncio.sleep(0.01)

                assert game.gui_idle
                assert game.diverged_reason is None
                # Showcase ran ONCE before pause and was NOT replayed after resume!
                assert [path for path, _ in gui_server.viewer_events] == [
                    "/pile/present",
                    "/action",
                    "/action",
                ]
            finally:
                await game.aclose()

    asyncio.run(scenario())
