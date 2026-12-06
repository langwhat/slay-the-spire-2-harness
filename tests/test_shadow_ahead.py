"""Tests for Route A: event-driven long-poll settle, MirrorCorrespondence, and ShadowAheadGame."""

import asyncio
import json
from pathlib import Path
from typing import Literal, cast

import httpx2 as httpx
import pytest
from test_lifecycle import terminal
from test_mod_client import RUN

from sts2_harness import cli
from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.config import Configuration, ConfigurationError, load_configuration
from sts2_harness.diagnostics import Diagnostics
from sts2_harness.game import (
    Admitted,
    LiveGame,
    Presented,
    unwrap,
)
from sts2_harness.mirror_correspondence import (
    CorrespondenceStatus,
    MirrorCorrespondence,
    is_transient_mismatch,
    translate_step,
)
from sts2_harness.shadow_ahead import (
    LookaheadPolicy,
    MirrorMode,
    ShadowAheadGame,
    ShadowHandle,
)
from sts2_harness.shadow_spawner import LocalShadowSpawner


def _make_run_obs(
    *,
    instance_id: str,
    run_id: str,
    node_id: str,
    seq: int = 1,
    floor: int = 0,
    hp: int = 70,
    gold: int = 99,
    screen: str = "map",
    room_type: str | None = None,
    action_ref: str = "interaction:1:1",
    relic_ref: str = "relic:1:1",
    relic_status: str = "normal",
    selection_candidates: list[str] | None = None,
    offer_ref: str | None = None,
    card_refs: list[str] | None = None,
) -> native.Observation:
    data = json.loads(RUN)
    data["stamp"] = {"game_instance_id": instance_id, "observation_sequence": seq}
    data["location"] = {
        "game_instance_id": instance_id,
        "run_id": run_id,
        "node_id": node_id,
        "owner": "run",
    }
    data["input_readiness"] = "selection" if selection_candidates is not None else "ready"
    data["state"]["screen"] = screen
    data["state"]["progress"]["floor"] = floor
    data["state"]["progress"]["room_type"] = room_type
    data["state"]["player"]["hp"] = hp
    data["state"]["player"]["max_hp"] = 70
    data["state"]["player"]["gold"] = gold
    data["state"]["player"]["definition_id"] = "CHARACTER.SILENT"
    data["state"]["relics"] = [relic_ref]
    data["state"]["actions"] = [
        {"ref": action_ref, "label": "Proceed", "enabled": True},
    ]
    objects: dict[str, object] = {
        relic_ref: {
            "kind": "relic",
            "definition_id": "RELIC.RING_OF_THE_SNAKE",
            "name": "Ring of the Snake",
            "counter": None,
            "status": relic_status,
        }
    }
    descriptions: dict[str, str | None] = {relic_ref: "Draw 2 extra cards."}
    if offer_ref is not None and card_refs is not None:
        data["state"]["offers"] = [
            {
                "ref": offer_ref,
                "kind": "card",
                "contents": card_refs,
                "can_reroll": False,
                "requires_selection": True,
                "actions": [action_ref],
            }
        ]
        objects[offer_ref] = {
            "kind": "offer",
            "name": "Card Reward",
        }
        for idx, cref in enumerate(card_refs):
            objects[cref] = {
                "kind": "card",
                "definition_id": f"CARD.TEST_{idx}",
                "name": f"Test Card {idx}",
                "upgrades": 0,
                "card_type": "attack",
                "card_pool": None,
                "rarity": None,
                "is_upgradable": True,
                "is_removable": None,
                "keywords": [],
                "should_retain_this_turn": False,
                "exhaust_on_next_play": False,
                "has_turn_end_in_hand_effect": None,
                "enchantment": None,
                "affliction": None,
                "cost": {"energy": 1, "stars": "none"},
                "playable": None,
                "previews": [],
            }
            descriptions[cref] = "Deal 6 damage."
    if selection_candidates is not None:
        selection_payload: dict[str, object] = {
            "prompt": "Choose a card",
            "source": None,
            "min": 0,
            "max": 1,
            "candidates": selection_candidates,
            "selected": [],
        }
        if offer_ref is not None:
            selection_payload["offer_ref"] = offer_ref
        data["state"]["selection"] = selection_payload
    data["objects"] = objects
    data["descriptions"] = descriptions
    return native.Observation.model_validate_json(json.dumps(data))


def _make_bootstrap(
    *,
    instance_id: str = "gui-1",
    run_id: str = "run-1",
    act: int = 1,
    floor: int = 0,
    save_idle: bool = True,
    action_queue_empty: bool = True,
    has_run_save: bool = False,
    current_run_save_path: str | None = None,
) -> native.RunBootstrap:
    return native.RunBootstrap(
        game_instance_id=instance_id,
        run_id=run_id,
        canonical_seed="SEED1234",
        game_mode="standard",
        is_custom_game=False,
        character="SILENT",
        ascension=0,
        act=act,
        floor=floor,
        executable_path="/Applications/SlayTheSpire2.app/Contents/MacOS/SlayTheSpire2",
        profile_files=native.ProfileFiles(
            settings_path="/tmp/settings.save",
            progress_path="/tmp/progress.save",
            prefs_path="/tmp/prefs.save",
            current_run_save_path=current_run_save_path,
        ),
        save_idle=save_idle,
        action_queue_empty=action_queue_empty,
        has_run_save=has_run_save,
    )


class _FakeModServer:
    """In-memory Mod server supporting status/state/action/control/present/display/bootstrap."""

    def __init__(
        self,
        observations: list[native.Observation],
        *,
        bootstrap: native.RunBootstrap | None = None,
        control: native.ControlIntent = native.ControlIntent.RUNNING,
        action_gate: asyncio.Event | None = None,
        reject_pause_once: bool = False,
        terminal_on_last: bool = False,
    ) -> None:
        self.observations = list(observations)
        self.index = 0
        self.bootstrap = bootstrap
        self.control = control
        self.action_gate = action_gate
        self.reject_pause_once = reject_pause_once
        self.terminal_on_last = terminal_on_last
        self.actions: list[native.StepRequest] = []
        self.displays: list[str] = []
        self.presentations: list[native.PresentRequest] = []
        self.status_queries: list[str] = []
        self.last_receipt: native.StepReceipt | None = None
        self.last_presentation: native.Presentation | None = None
        self.action_entered = asyncio.Event()
        self.action_finished = asyncio.Event()

    @property
    def current(self) -> native.Observation:
        return self.observations[min(self.index, len(self.observations) - 1)]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/status":
            self.status_queries.append(str(request.url.query))
            readiness = self.current.input_readiness
            if (
                self.last_presentation is not None
                and self.last_presentation.phase is native.PresentationPhase.SETTLED_UNVERIFIED
            ):
                readiness = native.InputReadiness.UNAVAILABLE
            return httpx.Response(
                200,
                content=native.Status(
                    presentation=self.last_presentation,
                    location=self.current.location,
                    control_intent=self.control,
                    input_readiness=readiness,
                    receipt=self.last_receipt,
                ).to_json(),
            )
        if path == "/state":
            return httpx.Response(
                200,
                content=native.StateCompleted(
                    status=native.ResultStatus.COMPLETED, observation=self.current
                ).to_json(),
            )
        if path == "/run/bootstrap":
            if self.bootstrap is None:
                return httpx.Response(
                    400,
                    json={
                        "status": "rejected",
                        "error": {
                            "code": "invalid_request",
                            "message": "Unknown route.",
                            "fields": ["route"],
                        },
                    },
                )
            return httpx.Response(
                200,
                content=native.RunBootstrapCompleted(
                    status=native.ResultStatus.COMPLETED, bootstrap=self.bootstrap
                ).to_json(),
            )
        if path == "/control":
            body = json.loads(request.content)
            self.control = native.ControlIntent(body["mode"])
            return httpx.Response(200, json={"mode": self.control.value})
        if path == "/display":
            body = json.loads(request.content)
            self.displays.append(body["reason"])
            return httpx.Response(200, json={"status": "shown"})
        if path == "/map/present":
            req = native.PresentRequest.model_validate_json(request.content)
            self.presentations.append(req)
            self.last_presentation = native.Presentation(
                operation_id=req.operation_id,
                phase=native.PresentationPhase.RESTORED,
                drawing=native.PresentationDrawing.SHOWN,
                restoration=native.PresentationRestoration.RESTORED,
                gate=native.PresentationGate.OPEN,
            )
            return httpx.Response(
                200,
                json={
                    "operation_id": req.operation_id,
                    "status": "completed",
                    "drawing": "shown",
                    "restoration": "restored",
                    "gate": "open",
                },
            )
        if path == "/action":
            req = native.StepRequest.model_validate_json(request.content)
            if self.reject_pause_once:
                self.reject_pause_once = False
                self.control = native.ControlIntent.PAUSED
                receipt = native.ReceiptRejected.model_validate(
                    {
                        "operation_id": req.operation_id,
                        "status": "rejected",
                        "error": {
                            "code": "action_unavailable",
                            "message": "Agent control is paused.",
                        },
                    }
                )
                self.last_receipt = receipt
                return httpx.Response(200, content=receipt.to_json())
            self.action_entered.set()
            if self.action_gate is not None:
                await self.action_gate.wait()
            self.actions.append(req)
            if self.index + 1 < len(self.observations):
                self.index += 1
            readiness = self.current.input_readiness
            boundary: Literal[
                native.InputReadiness.READY,
                native.InputReadiness.SELECTION,
                native.InputReadiness.TERMINAL,
            ]
            if (
                self.terminal_on_last
                and self.index == len(self.observations) - 1
                and readiness is native.InputReadiness.TERMINAL
            ):
                boundary = native.InputReadiness.TERMINAL
            elif readiness is native.InputReadiness.SELECTION:
                boundary = native.InputReadiness.SELECTION
            else:
                boundary = native.InputReadiness.READY
            completed = native.ReceiptCompleted(
                operation_id=req.operation_id,
                status=native.ResultStatus.COMPLETED,
                boundary=boundary,
            )
            self.last_receipt = completed
            self.action_finished.set()
            return httpx.Response(200, content=completed.to_json())
        raise AssertionError(f"Unexpected path: {path}")


class _FakeShadowHandle:
    def __init__(self, server: _FakeModServer) -> None:
        self.server = server
        self._client = ModClient("http://shadow.test", transport=httpx.MockTransport(server.handle))
        loc = server.current.location
        assert loc.run_id is not None
        self._live = LiveGame(
            self._client,
            namespace="shadow-test",
            game_instance_id=loc.game_instance_id,
            run_id=loc.run_id,
            wait_for_start=False,
            present_card_rewards=False,
            event_driven_settle=True,
        )
        self._opening = server.current
        self.closed = False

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
        self.closed = True
        await self._client.__aexit__(None, None, None)


class _FakeSpawner:
    def __init__(
        self,
        *,
        new_run_handles: list[_FakeShadowHandle] | None = None,
        continue_handles: list[_FakeShadowHandle] | None = None,
    ) -> None:
        self._new_runs = list(new_run_handles or [])
        self._continues = list(continue_handles or [])
        self.new_run_calls: list[native.RunBootstrap] = []
        self.continue_calls: list[native.RunBootstrap] = []

    async def spawn_new_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
        self.new_run_calls.append(bootstrap)
        return self._new_runs.pop(0) if self._new_runs else None

    async def spawn_continue_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
        self.continue_calls.append(bootstrap)
        return self._continues.pop(0) if self._continues else None


# ---- 1. Event-Driven Long-Poll Settle & Bootstrap Client Tests ----


def test_long_poll_status_settles_without_sleep_and_falls_back_on_old_mod() -> None:
    async def scenario() -> None:
        obs = _make_run_obs(instance_id="g1", run_id="r1", node_id="n1", seq=1)
        seen_queries: list[str] = []
        sleeps: list[float] = []
        old_mod_mode = False
        poll_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal poll_count
            if request.url.path == "/action":
                req = native.StepRequest.model_validate_json(request.content)
                return httpx.Response(
                    200, json={"operation_id": req.operation_id, "status": "pending"}
                )
            if request.url.path == "/status":
                query = request.url.query.decode("ascii")
                seen_queries.append(query)
                if old_mod_mode and query:
                    return httpx.Response(
                        400,
                        json={
                            "status": "rejected",
                            "error": {
                                "code": "invalid_request",
                                "message": "Unsupported query.",
                                "fields": ["query"],
                            },
                        },
                    )
                poll_count += 1
                receipt: native.StepReceipt = (
                    native.ReceiptCompleted(
                        operation_id="ns:1" if not old_mod_mode else "ns:2",
                        status=native.ResultStatus.COMPLETED,
                        boundary=native.InputReadiness.READY,
                    )
                    if (not old_mod_mode or poll_count >= 2)
                    else native.ReceiptPending(
                        operation_id="ns:2", status=native.ResultStatus.PENDING
                    )
                )
                return httpx.Response(
                    200,
                    content=native.Status(
                        presentation=None,
                        location=obs.location,
                        control_intent=native.ControlIntent.RUNNING,
                        input_readiness=(
                            native.InputReadiness.BUSY
                            if isinstance(receipt, native.ReceiptPending)
                            else native.InputReadiness.READY
                        ),
                        receipt=receipt,
                    ).to_json(),
                )
            raise AssertionError(request.url)

        async def record_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        async with ModClient("http://mod.test", transport=httpx.MockTransport(handler)) as client:
            live = LiveGame(
                client,
                namespace="ns",
                game_instance_id="g1",
                run_id="r1",
                wait=record_sleep,
                event_driven_settle=True,
            )
            route = native.RouteKey(
                game_instance_id="g1",
                run_id="r1",
                node_id="n1",
                owner=native.DecisionOwner.RUN,
            )
            step = native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")

            # New Mod: long-poll wait_op returns Completed on first call -> ZERO sleeps!
            res1 = unwrap(await live.settle(route, step))
            assert isinstance(res1.receipt, native.ReceiptCompleted)
            assert sleeps == []
            assert any("wait_op=ns%3A1" in q for q in seen_queries)

            # Simulate older Mod returning 400 on query params -> graceful fallback to plain poll.
            old_mod_mode = True
            poll_count = 0
            seen_queries.clear()
            res2 = unwrap(await live.settle(route, step))
            assert isinstance(res2.receipt, native.ReceiptCompleted)
            assert any("wait_op=ns%3A2" in q for q in seen_queries)
            assert "" in seen_queries
            assert sleeps == [0.1]

    asyncio.run(scenario())


# ---- 2. MirrorCorrespondence Tests ----


def test_mirror_correspondence_translates_shifted_refs_and_enforces_unloaded_room_rule() -> None:
    corr = MirrorCorrespondence()
    shadow = _make_run_obs(
        instance_id="sh-1",
        run_id="run-sh",
        node_id="node-1",
        action_ref="interaction:1:1",
        relic_ref="relic:1:2",
        room_type=None,
        relic_status="normal",
    )
    gui = _make_run_obs(
        instance_id="gui-1",
        run_id="run-gui",
        node_id="node-9",
        action_ref="interaction:1:7",
        relic_ref="relic:1:11",
        room_type="monster",
        relic_status="active",
    )

    # Without allow_unloaded_room, unloaded-room differences are caught as divergence.
    strict = corr.compare(shadow, gui, allow_unloaded_room=False)
    assert strict.status is CorrespondenceStatus.DIVERGED
    assert strict.field_path in ("state.progress.room_type", "objects.relic:1:11.status")

    # With allow_unloaded_room=True (Mode B recovery frame), room_type + relic status match!
    step = native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
    matched = corr.compare(shadow, gui, next_step=step, allow_unloaded_room=True)
    assert matched.matched
    assert matched.allowed_unloaded_room is True
    assert matched.ref_map["interaction:1:1"] == "interaction:1:7"
    assert matched.ref_map["relic:1:2"] == "relic:1:11"

    translated = translate_step(step, matched.ref_map)
    assert isinstance(translated, native.Interact)
    assert translated.action == "interaction:1:7"

    # HP mismatch is strictly caught as divergence.
    bad_gui = _make_run_obs(
        instance_id="gui-1",
        run_id="run-gui",
        node_id="node-9",
        action_ref="interaction:1:7",
        relic_ref="relic:1:11",
        hp=55,
    )
    mismatch = corr.compare(shadow, bad_gui)
    assert mismatch.status is CorrespondenceStatus.DIVERGED
    assert mismatch.field_path == "state.player.hp"

    assert is_transient_mismatch("objects.relic:1:11.counter") is True
    assert is_transient_mismatch("control.interact") is True
    assert is_transient_mismatch("state.player.hp") is False


# ---- 3. ShadowAheadGame: OVERLAP_1 Pipelining, Ref Translation, Foreground Hooks ----


def test_shadow_ahead_overlap1_pipelining_ref_translation_and_foreground_hooks(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        # Shadow uses interaction:1:1 -> interaction:2:1; GUI uses shifted ordinals 1:4 -> 2:9.
        sh_obs1 = _make_run_obs(
            instance_id="sh-1",
            run_id="run-s",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
            relic_ref="relic:1:2",
        )
        sh_obs2 = _make_run_obs(
            instance_id="sh-1",
            run_id="run-s",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
            relic_ref="relic:1:2",
        )
        sh_obs3 = _make_run_obs(
            instance_id="sh-1",
            run_id="run-s",
            node_id="n3",
            seq=3,
            floor=2,
            action_ref="interaction:3:1",
            relic_ref="relic:1:2",
        )

        gui_obs1 = _make_run_obs(
            instance_id="gui-1",
            run_id="run-g",
            node_id="g-n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:4",
            relic_ref="relic:1:8",
        )
        gui_obs2 = _make_run_obs(
            instance_id="gui-1",
            run_id="run-g",
            node_id="g-n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:9",
            relic_ref="relic:1:8",
        )
        gui_obs3 = _make_run_obs(
            instance_id="gui-1",
            run_id="run-g",
            node_id="g-n3",
            seq=3,
            floor=2,
            action_ref="interaction:3:5",
            relic_ref="relic:1:8",
        )

        gui_gate = asyncio.Event()
        gui_server = _FakeModServer(
            [gui_obs1, gui_obs2, gui_obs3],
            bootstrap=_make_bootstrap(instance_id="gui-1", run_id="run-g", act=1, floor=0),
            action_gate=gui_gate,
        )
        sh_server = _FakeModServer([sh_obs1, sh_obs2, sh_obs3])
        sh_handle = _FakeShadowHandle(sh_server)
        spawner = _FakeSpawner(new_run_handles=[sh_handle])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui-1",
                run_id="run-g",
                wait_for_start=True,
                present_card_rewards=True,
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
                # 1. Floor 0 admit attaches Shadow automatically!
                admit1 = await game.admit()
                assert isinstance(admit1.outcome, Admitted) and admit1.outcome.allowed
                assert game.mode is MirrorMode.SHADOW_AHEAD
                assert len(spawner.new_run_calls) == 1
                obs1 = admit1.observations[-1]
                # Identity is virtualized to Foreground GUI!
                assert obs1.location.game_instance_id == "gui-1"
                assert obs1.location.run_id == "run-g"
                assert obs1.location.node_id == "g-n1"

                # 2. Foreground-only present() and display_for_viewer() never hit Shadow!
                route1 = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="g-n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.display_for_viewer("Route reason 1")
                pres_reply = await game.present(
                    route1,
                    (native.PresentationEdge(**{"from": "0:0", "to": "1:0"}),),
                )
                assert isinstance(pres_reply.outcome, Presented)
                assert isinstance(pres_reply.outcome.receipt, native.PresentationCompleted)
                assert sh_server.presentations == []
                assert sh_server.displays == []

                # 3. Settle Batch 1 on Shadow while GUI gate is CLOSED (animating).
                await game.display_for_viewer("Step 1 reason")
                settle1 = unwrap(
                    await game.settle(
                        route1,
                        native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1"),
                    )
                )
                assert isinstance(settle1.receipt, native.ReceiptCompleted)
                await asyncio.wait_for(gui_server.action_entered.wait(), timeout=2.0)

                # GUI has NOT finished Batch 1 yet, AND display arrived right before GUI's step.
                assert gui_server.actions == []
                assert "Route reason 1" in gui_server.displays
                assert "Step 1 reason" in gui_server.displays
                assert len(gui_server.presentations) == 1

                # 4. OVERLAP_1: admit() for Batch 2 returns IMMEDIATELY while GUI animates Batch 1!
                admit2 = await asyncio.wait_for(game.admit(), timeout=1.0)
                assert isinstance(admit2.outcome, Admitted) and admit2.outcome.allowed
                obs2 = admit2.observations[-1]
                assert obs2.location.node_id == "shadow:n2"

                # 5. Submitting Batch 2 settle() gates until GUI finishes Batch 1!
                route2 = native.RouteKey(
                    game_instance_id="gui-1",
                    run_id="run-g",
                    node_id="shadow:n2",
                    owner=native.DecisionOwner.RUN,
                )
                settle2_task = asyncio.create_task(
                    game.settle(
                        route2,
                        native.Interact(kind=native.StepKind.INTERACT, action="interaction:2:1"),
                    )
                )
                await asyncio.sleep(0.05)
                assert not settle2_task.done()  # Blocked by OVERLAP_1 until GUI finishes Batch 1!

                # Release GUI gate -> GUI completes Batch 1 (interaction:1:4),
                # then Batch 2 settles on Shadow and plays on GUI (interaction:2:9).
                gui_gate.set()
                settle2 = unwrap(await asyncio.wait_for(settle2_task, timeout=2.0))
                assert isinstance(settle2.receipt, native.ReceiptCompleted)

                # Wait briefly for GUI mirror to play Batch 2.
                for _ in range(40):
                    if len(gui_server.actions) >= 2:
                        break
                    await asyncio.sleep(0.02)
                assert [cast(native.Interact, a.step).action for a in gui_server.actions] == [
                    "interaction:1:4",
                    "interaction:2:9",
                ]
            finally:
                await game.aclose()
                assert sh_handle.closed

    asyncio.run(scenario())


# ---- 4. Divergence Fallback to DIRECT_GUI + Artifact ----


def test_shadow_ahead_falls_back_to_direct_gui_on_canonical_digest_mismatch(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        sh1 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n1", seq=1, floor=0, hp=70)
        sh2 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n2", seq=2, floor=1, hp=70)
        sh3 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n3", seq=3, floor=2, hp=70)

        gui1 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0, hp=70)
        # Divergence on floor 1: GUI has HP 62 while Shadow has HP 70!
        gui2 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n2", seq=2, floor=1, hp=62)
        gui3 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n3", seq=3, floor=2, hp=62)

        gui_server = _FakeModServer(
            [gui1, gui2, gui3],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh1, sh2, sh3])
        sh_handle = _FakeShadowHandle(sh_server)
        spawner = _FakeSpawner(new_run_handles=[sh_handle])
        diagnostics = Diagnostics(None, directory=tmp_path)

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                diagnostics=diagnostics,
                output_directory=tmp_path,
            )
            try:
                assert unwrap(await game.admit()).allowed
                assert game.mode is MirrorMode.SHADOW_AHEAD

                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )

                # Wait for GUI mirror's post-step check to detect HP 62 vs 70 divergence!
                for _ in range(50):
                    if game.diverged_reason is not None:
                        break
                    await asyncio.sleep(0.02)
                assert game.diverged_reason == "state.player.hp"

                # Next admit() gracefully degrades to DIRECT_GUI and returns GUI's true state!
                fallback_admit = await game.admit()
                assert isinstance(fallback_admit.outcome, Admitted)
                assert game.mode is MirrorMode.DIRECT_GUI
                assert sh_handle.closed
                assert fallback_admit.observations[-1].state.player.hp == 62

                artifacts = list(tmp_path.glob("shadow-divergence-*.json"))
                assert len(artifacts) == 1
                assert json.loads(artifacts[0].read_text())["reason"] == "state.player.hp"
            finally:
                await game.aclose()
                diagnostics.close()

    asyncio.run(scenario())


# ---- 5. Pause/Resume Without Change vs Pause + Manual Click + Map Frontier Resync ----


def test_shadow_ahead_pause_resume_clean_and_manual_click_resync_at_room_entry(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        sh1 = _make_run_obs(instance_id="sh1", run_id="rs1", node_id="n1", seq=1, floor=0, hp=70)
        sh2 = _make_run_obs(instance_id="sh1", run_id="rs1", node_id="n2", seq=2, floor=1, hp=70)

        gui1 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0, hp=70)
        gui2 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n2", seq=2, floor=1, hp=70)
        # After manual click while paused, GUI sits on Map first (must NOT attach Mode B yet).
        gui_manual_map = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2-map",
            seq=3,
            floor=1,
            hp=65,
            screen="map",
            room_type="monster",
            relic_status="active",
        )
        # Upon entering a fresh Floor 2 Treasure room, STS2 writes a clean current_run.save.
        gui_room_entry = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n3-treasure",
            seq=4,
            floor=2,
            hp=65,
            screen="treasure",
            room_type="treasure",
        )
        sh_resync_obs = _make_run_obs(
            instance_id="sh2",
            run_id="rs2",
            node_id="n-cont",
            seq=1,
            floor=2,
            hp=65,
            screen="treasure",
            room_type="treasure",
        )

        # First action triggers a Pause race (reject_pause_once=True) -> must NOT diverge!
        clean_save = tmp_path / "current_run.save"
        clean_save.write_text(json.dumps({"pre_finished_room": None}), encoding="utf-8")
        gui_server = _FakeModServer(
            [gui1, gui2],
            bootstrap=_make_bootstrap(
                instance_id="gui",
                run_id="rg",
                act=1,
                floor=0,
                save_idle=True,
                action_queue_empty=True,
                has_run_save=True,
                current_run_save_path=str(clean_save),
            ),
            reject_pause_once=True,
        )
        sh1_handle = _FakeShadowHandle(_FakeModServer([sh1, sh2]))
        sh2_handle = _FakeShadowHandle(_FakeModServer([sh_resync_obs]))
        spawner = _FakeSpawner(new_run_handles=[sh1_handle], continue_handles=[sh2_handle])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                output_directory=tmp_path,
            )
            try:
                assert unwrap(await game.admit()).allowed
                assert game.mode is MirrorMode.SHADOW_AHEAD

                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )

                # Wait for GUI to hit the Pause race and pause cleanly without diverging.
                for _ in range(40):
                    if gui_server.control is native.ControlIntent.PAUSED:
                        break
                    await asyncio.sleep(0.02)
                assert gui_server.control is native.ControlIntent.PAUSED
                assert game.diverged_reason is None

                # User resumes WITHOUT modifying the game -> step replays cleanly!
                gui_server.control = native.ControlIntent.RUNNING
                for _ in range(40):
                    if len(gui_server.actions) == 1:
                        break
                    await asyncio.sleep(0.02)
                assert len(gui_server.actions) == 1
                assert game.mode is MirrorMode.SHADOW_AHEAD
                assert not sh1_handle.closed

                # Now user pauses AND manually changes GUI state (HP 70 -> 65) on Map!
                gui_server.control = native.ControlIntent.PAUSED
                gui_server.observations = [gui_manual_map]
                gui_server.index = 0
                gui_server.bootstrap = _make_bootstrap(
                    instance_id="gui",
                    run_id="rg",
                    act=1,
                    floor=1,
                    save_idle=True,
                    action_queue_empty=True,
                    has_run_save=True,
                    current_run_save_path=str(clean_save),
                )

                async def resume_soon() -> None:
                    await asyncio.sleep(0.05)
                    gui_server.control = native.ControlIntent.RUNNING

                resumer = asyncio.create_task(resume_soon())
                admit_after_manual = await game.admit()
                await resumer
                assert isinstance(admit_after_manual.outcome, Admitted)
                # Manual click forced fallback to DIRECT_GUI and closed Shadow #1!
                assert sh1_handle.closed
                assert game.mode is MirrorMode.DIRECT_GUI
                assert admit_after_manual.observations[-1].state.player.hp == 65

                # Sitting on RunScreen.MAP must NOT trigger Mode B (current_run.save is stale).
                admit_on_map = await game.admit()
                assert isinstance(admit_on_map.outcome, Admitted)
                assert spawner.continue_calls == []
                assert game.mode is MirrorMode.DIRECT_GUI

                # Entering a fresh Room Entry triggers Mode B continue_existing_run resync!
                gui_server.observations = [gui_room_entry]
                gui_server.index = 0
                gui_server.bootstrap = _make_bootstrap(
                    instance_id="gui",
                    run_id="rg",
                    act=1,
                    floor=2,
                    save_idle=True,
                    action_queue_empty=True,
                    has_run_save=True,
                    current_run_save_path=str(clean_save),
                )
                admit_resynced = await game.admit()
                assert isinstance(admit_resynced.outcome, Admitted)
                assert len(spawner.continue_calls) == 1
                assert game.mode is MirrorMode.SHADOW_AHEAD
                assert not sh2_handle.closed
                assert admit_resynced.observations[-1].location.node_id == "n3-treasure"
            finally:
                await game.aclose()
                assert sh2_handle.closed

    asyncio.run(scenario())


# ---- 6. Terminal GUI Drain + Card Reward Preview Idempotency ----


def test_shadow_ahead_drains_gui_until_terminal_and_handles_previewed_card_reward() -> None:
    async def scenario() -> None:
        # Part A: Terminal GUI drain invariant.
        sh1 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n1", seq=1, floor=0)
        sh_term = terminal(sh1)
        gui1 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0)
        gui_term = terminal(gui1)

        gui_gate = asyncio.Event()
        gui_server = _FakeModServer(
            [gui1, gui_term],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            action_gate=gui_gate,
            terminal_on_last=True,
        )
        sh_server = _FakeModServer([sh1, sh_term], terminal_on_last=True)
        sh_handle = _FakeShadowHandle(sh_server)
        spawner = _FakeSpawner(new_run_handles=[sh_handle])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client, gui_live, spawner, gui_instance_id="gui", gui_run_id="rg"
            )
            try:
                assert unwrap(await game.admit()).allowed
                assert game.mode is MirrorMode.SHADOW_AHEAD
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                settle_task = asyncio.create_task(
                    game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )
                await asyncio.wait_for(gui_server.action_entered.wait(), timeout=2.0)
                await asyncio.sleep(0.05)
                # Shadow already reached TERMINAL, but settle() MUST block until GUI finishes!
                assert not settle_task.done()
                assert not sh_handle.closed

                gui_gate.set()
                settled = unwrap(await asyncio.wait_for(settle_task, timeout=2.0))
                assert isinstance(settled.receipt, native.ReceiptCompleted)
                assert settled.receipt.boundary is native.InputReadiness.TERMINAL
                assert len(gui_server.actions) == 1
                assert gui_server.current.input_readiness is native.InputReadiness.TERMINAL
                assert sh_handle.closed
            finally:
                await game.aclose()

        # Part B: Card reward preview idempotency (GUI already open -> skips duplicate Interact).
        sh_rew_closed = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:1",
            offer_ref="offer:1:1",
            card_refs=["card:1:1", "card:1:2"],
        )
        sh_rew_open = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=2,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:1",
            offer_ref="offer:1:1",
            card_refs=["card:1:1", "card:1:2"],
            selection_candidates=["card:1:1", "card:1:2"],
        )
        sh_rew_done = _make_run_obs(
            instance_id="sh", run_id="rs", node_id="n2", seq=3, floor=0, screen="rewards"
        )
        gui_rew_closed = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:5",
            offer_ref="offer:1:3",
            card_refs=["card:1:8", "card:1:9"],
        )
        gui_rew_open = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=2,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:5",
            offer_ref="offer:1:3",
            card_refs=["card:1:8", "card:1:9"],
            selection_candidates=["card:1:8", "card:1:9"],
        )
        gui_rew_done = _make_run_obs(
            instance_id="gui", run_id="rg", node_id="n2", seq=3, floor=0, screen="rewards"
        )

        gui_rew_server = _FakeModServer(
            [gui_rew_closed, gui_rew_done],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_rew_server = _FakeModServer([sh_rew_closed, sh_rew_open, sh_rew_done])
        sh_rew_handle = _FakeShadowHandle(sh_rew_server)
        rew_spawner = _FakeSpawner(new_run_handles=[sh_rew_handle])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_rew_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui",
                run_id="rg",
                present_card_rewards=True,
            )
            game = ShadowAheadGame(
                gui_client, gui_live, rew_spawner, gui_instance_id="gui", gui_run_id="rg"
            )
            try:
                assert unwrap(await game.admit()).allowed
                assert game.mode is MirrorMode.SHADOW_AHEAD
                # Simulate GUI preview opening the card reward panel before Mirror runs Interact!
                gui_rew_server.observations = [gui_rew_open, gui_rew_done]
                gui_rew_server.index = 0

                route = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        route,
                        native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1"),
                    )
                )
                unwrap(
                    await game.settle(
                        route,
                        native.Select(kind=native.StepKind.SELECT, refs=("card:1:1",)),
                    )
                )
                for _ in range(40):
                    if len(gui_rew_server.actions) >= 1 and game.gui_idle:
                        break
                    await asyncio.sleep(0.02)
                # GUI skipped the duplicate Interact(open) and ONLY executed Select(card:1:8)!
                assert len(gui_rew_server.actions) == 1
                assert isinstance(gui_rew_server.actions[0].step, native.Select)
                assert gui_rew_server.actions[0].step.refs == ("card:1:8",)
            finally:
                await game.aclose()

    asyncio.run(scenario())


# ---- 7. Config, CLI, and LocalShadowSpawner Guard Tests ----


def test_shadow_ahead_config_cli_and_spawner_graceful_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = tmp_path / ".env"
    defaults.write_text("LLM_MODEL=fake\nLLM_AUTH=none\n")
    # Default ON for builtin!
    assert load_configuration(defaults, {}, {}).shadow_ahead is True
    assert load_configuration(defaults, {"STS2_SHADOW_AHEAD": "false"}, {}).shadow_ahead is False
    assert (
        load_configuration(
            defaults, {"STS2_SHADOW_AHEAD": "false"}, {"STS2_SHADOW_AHEAD": "true"}
        ).shadow_ahead
        is True
    )
    with pytest.raises(ConfigurationError, match="STS2_SHADOW_AHEAD"):
        load_configuration(defaults, {"STS2_SHADOW_AHEAD": "maybe"}, {})

    ext = load_configuration(tmp_path / "missing.env", {"STS2_DRIVER": "external"}, {})
    assert ext.shadow_ahead is False
    with pytest.raises(ConfigurationError, match="Shadow-ahead mode requires builtin"):
        load_configuration(
            tmp_path / "missing.env",
            {"STS2_DRIVER": "external", "STS2_SHADOW_AHEAD": "true"},
            {},
        )

    seen_shadow: list[bool] = []

    async def fake_start(
        options: object,
        configuration: Configuration,
        tool_port: int,
        materials: object,
        input_port: int | None,
    ) -> None:
        del options, tool_port, materials, input_port
        seen_shadow.append(configuration.shadow_ahead)

    monkeypatch.setattr(cli, "_start", fake_start)
    assert cli.main(["start", "--env-file", str(defaults)]) == 0
    assert cli.main(["start", "--env-file", str(defaults), "--no-shadow-ahead"]) == 0
    assert seen_shadow == [True, False]

    # LocalShadowSpawner gracefully returns None when executable is missing or non-standard mode.
    async def check_spawner() -> None:
        spawner = LocalShadowSpawner(output_directory=tmp_path)
        missing_exec = _make_bootstrap().model_copy(
            update={"executable_path": str(tmp_path / "does-not-exist")}
        )
        assert await spawner.spawn_new_run(missing_exec) is None
        daily = _make_bootstrap().model_copy(update={"game_mode": "daily"})
        assert await spawner.spawn_new_run(daily) is None

    asyncio.run(check_spawner())


def test_local_shadow_spawner_supports_win32_and_linux_platforms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from sts2_harness import shadow_spawner

    exe = tmp_path / "SlayTheSpire2.exe"
    exe.write_bytes(b"exe")
    entered_platforms: list[str] = []

    class _RecordingInstance:
        def __init__(self, options: object, **kwargs: object) -> None:
            del options, kwargs

        async def __aenter__(self) -> object:
            entered_platforms.append(sys.platform)
            raise shadow_spawner.HeadlessError("fake failure after platform gate")

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(shadow_spawner, "OwnedHeadlessInstance", _RecordingInstance)

    async def scenario() -> None:
        spawner = LocalShadowSpawner(output_directory=tmp_path)
        bootstrap = _make_bootstrap().model_copy(update={"executable_path": str(exe)})
        for target_os in ("win32", "linux", "darwin", "freebsd14"):
            monkeypatch.setattr(sys, "platform", target_os)
            result = await spawner.spawn_new_run(bootstrap)
            assert result is None

    asyncio.run(scenario())
    assert entered_platforms == ["win32", "linux", "darwin"]


# ---- 8. Regression Tests for Review Findings (P1 Preview, P2 Drain, P2 Replay Step) ----


def test_shadow_ahead_prefetched_card_reward_records_cleanly_in_journal(tmp_path: Path) -> None:
    import sqlite3

    from sts2_harness.journal import Journal, Manifest, RecordedGame, SessionMaterials

    async def scenario() -> None:
        sh_obs = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:1",
            offer_ref="offer:1:1",
            card_refs=["card:1:1", "card:1:2"],
        )
        gui_obs = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:5",
            offer_ref="offer:1:3",
            card_refs=["card:1:8", "card:1:9"],
        )

        class _PreviewServer(_FakeModServer):
            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/rewards/open":
                    return httpx.Response(200, json={"status": "opened"})
                return await super().handle(request)

        gui_server = _PreviewServer(
            [gui_obs],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh_obs])
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        manifest = Manifest(
            materials=SessionMaterials(
                entry_documents_enabled=False, act_guidance={}, battle_guidance=()
            ),
            recording_id="rec-preview",
            core_version="test",
            game_instance_id="gui",
            run_id="rg",
            run_context_policy="act_local_v1",
            initial_notes="",
        )
        archive_path = tmp_path / "archive.sqlite"
        journal = Journal.create(archive_path, manifest)
        try:
            async with ModClient(
                "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
            ) as gui_client:
                gui_live = LiveGame(
                    gui_client,
                    namespace="gui",
                    audit=journal,
                    game_instance_id="gui",
                    run_id="rg",
                    present_card_rewards=True,
                )
                shadow = ShadowAheadGame(
                    gui_client,
                    gui_live,
                    spawner,
                    gui_instance_id="gui",
                    gui_run_id="rg",
                )
                recorded = RecordedGame(shadow, journal)
                try:
                    assert unwrap(await recorded.admit()).allowed
                    assert shadow.mode is MirrorMode.SHADOW_AHEAD
                    route = native.RouteKey(
                        game_instance_id="gui",
                        run_id="rg",
                        node_id="n1",
                        owner=native.DecisionOwner.RUN,
                    )
                    # Start background preview and let GUI finish BEFORE RecordedGame opens op.
                    recorded.start_open_card_reward(route, "offer:1:1")
                    await asyncio.sleep(0.05)
                    assert recorded.pending_card_reward_open() == (route, "offer:1:1")
                    # Consuming preview inside RecordedGame records cleanly with zero RuntimeError.
                    opened = unwrap(await recorded.open_card_reward(route, "offer:1:1"))
                    assert opened.result.status is native.RewardOpenStatus.OPENED
                finally:
                    await shadow.aclose()
        finally:
            journal.close()
        with sqlite3.connect(archive_path) as conn:
            rows = conn.execute(
                "SELECT count(*) FROM records WHERE kind = 'open_card_reward'"
            ).fetchone()
        assert rows == (1,)

    asyncio.run(scenario())


def test_shadow_admit_failure_drains_pending_gui_actions_before_fallback() -> None:
    async def scenario() -> None:
        sh_n1 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        sh_n2 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )
        gui_n1 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:44",
        )
        gui_n2 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:44",
        )

        gate = asyncio.Event()
        gui_server = _FakeModServer(
            [gui_n1, gui_n2],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            action_gate=gate,
        )

        class _FlakyShadowServer(_FakeModServer):
            fail_status = False

            async def handle(self, request: httpx.Request) -> httpx.Response:
                if self.fail_status and request.url.path == "/status":
                    raise httpx.ConnectError("shadow crashed")
                return await super().handle(request)

        sh_server = _FlakyShadowServer([sh_n1, sh_n2])
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client, gui_live, spawner, gui_instance_id="gui", gui_run_id="rg"
            )
            try:
                assert unwrap(await game.admit()).allowed
                assert game.mode is MirrorMode.SHADOW_AHEAD
                route = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                settled = unwrap(
                    await game.settle(
                        route,
                        native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1"),
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptCompleted)
                # Shadow now disconnects before next admit while GUI is still gated.
                sh_server.fail_status = True
                admit_task = asyncio.create_task(game.admit())
                await asyncio.sleep(0.05)
                gate.set()
                admitted = unwrap(await admit_task)
                assert admitted.allowed
                assert game.mode is MirrorMode.DIRECT_GUI
                # Pending GUI action MUST have drained before fallback (never dropped!).
                assert len(gui_server.actions) == 1
                assert isinstance(gui_server.actions[0].step, native.Interact)
                assert gui_server.actions[0].step.action == "interaction:1:44"
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_mid_decision_shadow_activation_preserves_caller_step_in_receipt() -> None:
    async def scenario() -> None:
        gui_n1 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:44",
        )
        gui_n2 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:44",
        )
        sh_n1 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        sh_n2 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )

        spawn_gate = asyncio.Event()

        class _DelayedSpawner(_FakeSpawner):
            async def spawn_new_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
                await spawn_gate.wait()
                return await super().spawn_new_run(bootstrap)

        gui_server = _FakeModServer(
            [gui_n1, gui_n2],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh_n1, sh_n2])
        spawner = _DelayedSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                attach_wait_seconds=0.01,
            )
            try:
                assert unwrap(await game.admit()).allowed
                assert game.mode is MirrorMode.DIRECT_GUI
                # Wait for background shadow spawn before caller submits interaction:1:44.
                spawn_gate.set()
                await asyncio.sleep(0.05)
                route = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                caller_step = native.Interact(
                    kind=native.StepKind.INTERACT, action="interaction:1:44"
                )
                settled = unwrap(await game.settle(route, caller_step))
                assert game.mode is MirrorMode.SHADOW_AHEAD
                # Shadow ran translated interaction:1:1; outward receipt preserves caller_step.
                assert len(sh_server.actions) == 1
                assert isinstance(sh_server.actions[0].step, native.Interact)
                assert sh_server.actions[0].step.action == "interaction:1:1"
                assert settled.request.step == caller_step
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_divergence_records_journal_gap_manifest_and_artifact_queue(tmp_path: Path) -> None:
    import json

    from sts2_harness.journal import GapCause, Journal, Manifest, RecordedGame, SessionMaterials

    async def scenario() -> None:
        sh_n1 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        sh_n2 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )
        # GUI diverges immediately (different gold on n1) when mirror executes the settled step.
        gui_n1 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
            gold=99,
        )
        gui_diverged = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=2,
            floor=0,
            action_ref="interaction:1:1",
            gold=555,
        )

        class _DivergingGuiServer(_FakeModServer):
            def __init__(self) -> None:
                super().__init__(
                    [gui_n1],
                    bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
                )
                self._state_reads = 0

            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/state":
                    self._state_reads += 1
                    if self._state_reads >= 3:
                        return httpx.Response(
                            200,
                            json={
                                "status": "completed",
                                "observation": gui_diverged.model_dump(mode="json"),
                            },
                        )
                return await super().handle(request)

        gui_server = _DivergingGuiServer()
        sh_server = _FakeModServer([sh_n1, sh_n2])
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        manifest = Manifest(
            materials=SessionMaterials(
                entry_documents_enabled=False, act_guidance={}, battle_guidance=()
            ),
            recording_id="rec-div",
            core_version="test",
            game_instance_id="gui",
            run_id="rg",
            shadow_ahead=True,
            lookahead_policy=LookaheadPolicy.BUFFER_1.value,
            run_context_policy="act_local_v1",
            initial_notes="",
        )
        archive_path = tmp_path / "archive.sqlite"
        journal = Journal.create(archive_path, manifest)
        try:
            async with ModClient(
                "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
            ) as gui_client:
                gui_live = LiveGame(
                    gui_client,
                    namespace="gui",
                    audit=journal,
                    game_instance_id="gui",
                    run_id="rg",
                )
                shadow = ShadowAheadGame(
                    gui_client,
                    gui_live,
                    spawner,
                    gui_instance_id="gui",
                    gui_run_id="rg",
                    policy=LookaheadPolicy.BUFFER_1,
                    output_directory=tmp_path,
                    on_divergence=lambda _reason, first_seq: journal.record_shadow_divergence(
                        first_sequence=first_seq
                    ),
                    sequence_provider=lambda: journal.current_sequence,
                    transient_settle_seconds=0.05,
                )
                recorded = RecordedGame(shadow, journal)
                try:
                    assert unwrap(await recorded.admit()).allowed
                    assert shadow.mode is MirrorMode.SHADOW_AHEAD
                    route = native.RouteKey(
                        game_instance_id="gui",
                        run_id="rg",
                        node_id="n1",
                        owner=native.DecisionOwner.RUN,
                    )
                    step = native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    unwrap(await recorded.settle(route, step))
                    diverged_seq = journal.current_sequence
                    # Wait for mirror task to detect divergence on GUI gold=555.
                    for _ in range(40):
                        if shadow.diverged_reason is not None:
                            break
                        await asyncio.sleep(0.02)
                    assert shadow.diverged_reason is not None
                finally:
                    await shadow.aclose()
        finally:
            journal.close()

        reopened = Journal.open(archive_path)
        try:
            assert reopened.manifest.shadow_ahead is True
            assert reopened.manifest.lookahead_policy == LookaheadPolicy.BUFFER_1.value
            div_gaps = [gap for gap in reopened.gaps if gap.cause is GapCause.SHADOW_DIVERGENCE]
            assert len(div_gaps) == 1
            assert div_gaps[0].first_sequence == diverged_seq
        finally:
            reopened.close()

        artifact = tmp_path / "shadow-divergence-1.json"
        assert artifact.exists()
        payload = json.loads(artifact.read_text(encoding="utf-8"))
        assert len(payload["unsynced_pending_steps"]) >= 1
        assert payload["unsynced_pending_steps"][0]["step_kind"] == "interact"
        assert payload["unsynced_pending_steps"][0]["journal_sequence"] == diverged_seq

    asyncio.run(scenario())


def test_shadow_card_reward_preview_waits_for_pending_auto_claim_then_opens(
    tmp_path: Path,
) -> None:
    """Post-combat auto-claim leaves GUI busy briefly; card preview waits then opens during LLM."""
    import sqlite3

    from sts2_harness.journal import Journal, Manifest, RecordedGame, SessionMaterials

    async def scenario() -> None:
        sh_before = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:1",
            offer_ref="offer:1:1",
            card_refs=["card:1:1", "card:1:2"],
        )
        sh_after = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=2,
            floor=0,
            gold=112,
            screen="rewards",
            action_ref="interaction:2:1",
            offer_ref="offer:2:1",
            card_refs=["card:2:1", "card:2:2"],
        )
        gui_before = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:5",
            offer_ref="offer:1:3",
            card_refs=["card:1:8", "card:1:9"],
        )
        gui_after = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=2,
            floor=0,
            gold=112,
            screen="rewards",
            action_ref="interaction:2:5",
            offer_ref="offer:2:9",
            card_refs=["card:2:8", "card:2:9"],
        )

        gui_claim_gate = asyncio.Event()
        opened_offers: list[str] = []

        class _GatedPreviewServer(_FakeModServer):
            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/action":
                    await gui_claim_gate.wait()
                if request.url.path == "/rewards/open":
                    payload = json.loads(request.content.decode("utf-8"))
                    opened_offers.append(payload["offer"])
                    return httpx.Response(200, json={"status": "opened"})
                return await super().handle(request)

        gui_server = _GatedPreviewServer(
            [gui_before, gui_after],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh_before, sh_after])
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        manifest = Manifest(
            materials=SessionMaterials(
                entry_documents_enabled=False, act_guidance={}, battle_guidance=()
            ),
            recording_id="rec-preview-wait",
            core_version="test",
            game_instance_id="gui",
            run_id="rg",
            run_context_policy="act_local_v1",
            initial_notes="",
        )
        archive_path = tmp_path / "archive.sqlite"
        journal = Journal.create(archive_path, manifest)
        try:
            async with ModClient(
                "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
            ) as gui_client:
                gui_live = LiveGame(
                    gui_client,
                    namespace="gui",
                    audit=journal,
                    game_instance_id="gui",
                    run_id="rg",
                    present_card_rewards=True,
                )
                shadow = ShadowAheadGame(
                    gui_client,
                    gui_live,
                    spawner,
                    gui_instance_id="gui",
                    gui_run_id="rg",
                )
                recorded = RecordedGame(shadow, journal)
                try:
                    assert unwrap(await recorded.admit()).allowed
                    assert shadow.mode is MirrorMode.SHADOW_AHEAD
                    route = native.RouteKey(
                        game_instance_id="gui",
                        run_id="rg",
                        node_id="n1",
                        owner=native.DecisionOwner.RUN,
                    )
                    # Auto-claim gold settles on Shadow while foreground GUI is still animating it.
                    step = native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    unwrap(await recorded.settle(route, step))
                    assert not shadow.gui_idle

                    # DeckRole immediately starts card-reward preview while GUI is still busy.
                    recorded.start_open_card_reward(route, "offer:2:1")
                    await asyncio.sleep(0.03)
                    assert opened_offers == []
                    assert recorded.pending_card_reward_open() is None

                    # Once GUI finishes claiming gold, preview opens automatically during LLM think.
                    gui_claim_gate.set()
                    for _ in range(50):
                        if opened_offers:
                            break
                        await asyncio.sleep(0.02)
                    assert opened_offers == ["offer:2:9"]
                    assert recorded.pending_card_reward_open() == (route, "offer:2:1")

                    opened = unwrap(await recorded.open_card_reward(route, "offer:2:1"))
                    assert opened.result.status is native.RewardOpenStatus.OPENED
                finally:
                    gui_claim_gate.set()
                    await shadow.aclose()
        finally:
            journal.close()
        with sqlite3.connect(archive_path) as conn:
            rows = conn.execute(
                "SELECT count(*) FROM records WHERE kind = 'open_card_reward'"
            ).fetchone()
        assert rows == (1,)

    asyncio.run(scenario())


def test_shadow_card_reward_preview_skips_cleanly_if_open_called_while_gui_still_busy(
    tmp_path: Path,
) -> None:
    """Fast LLM finishing before GUI drains pending auto-claims cancels waiter without blocking."""
    from sts2_harness.journal import Journal, Manifest, RecordedGame, SessionMaterials

    async def scenario() -> None:
        sh_before = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:1",
            offer_ref="offer:1:1",
            card_refs=["card:1:1", "card:1:2"],
        )
        sh_after = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=2,
            floor=0,
            gold=112,
            screen="rewards",
            action_ref="interaction:2:1",
            offer_ref="offer:2:1",
            card_refs=["card:2:1", "card:2:2"],
        )
        gui_before = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            screen="rewards",
            action_ref="interaction:1:5",
            offer_ref="offer:1:3",
            card_refs=["card:1:8", "card:1:9"],
        )
        gui_after = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=2,
            floor=0,
            gold=112,
            screen="rewards",
            action_ref="interaction:2:5",
            offer_ref="offer:2:9",
            card_refs=["card:2:8", "card:2:9"],
        )

        gui_claim_gate = asyncio.Event()
        opened_offers: list[str] = []

        class _GatedPreviewServer(_FakeModServer):
            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/action":
                    await gui_claim_gate.wait()
                if request.url.path == "/rewards/open":
                    payload = json.loads(request.content.decode("utf-8"))
                    opened_offers.append(payload["offer"])
                    return httpx.Response(200, json={"status": "opened"})
                return await super().handle(request)

        gui_server = _GatedPreviewServer(
            [gui_before, gui_after],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh_before, sh_after])
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        manifest = Manifest(
            materials=SessionMaterials(
                entry_documents_enabled=False, act_guidance={}, battle_guidance=()
            ),
            recording_id="rec-preview-skip",
            core_version="test",
            game_instance_id="gui",
            run_id="rg",
            run_context_policy="act_local_v1",
            initial_notes="",
        )
        archive_path = tmp_path / "archive.sqlite"
        journal = Journal.create(archive_path, manifest)
        try:
            async with ModClient(
                "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
            ) as gui_client:
                gui_live = LiveGame(
                    gui_client,
                    namespace="gui",
                    audit=journal,
                    game_instance_id="gui",
                    run_id="rg",
                    present_card_rewards=True,
                )
                shadow = ShadowAheadGame(
                    gui_client,
                    gui_live,
                    spawner,
                    gui_instance_id="gui",
                    gui_run_id="rg",
                )
                recorded = RecordedGame(shadow, journal)
                try:
                    assert unwrap(await recorded.admit()).allowed
                    route = native.RouteKey(
                        game_instance_id="gui",
                        run_id="rg",
                        node_id="n1",
                        owner=native.DecisionOwner.RUN,
                    )
                    step = native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    unwrap(await recorded.settle(route, step))
                    recorded.start_open_card_reward(route, "offer:2:1")
                    await asyncio.sleep(0.02)

                    # Fast decision finishes while GUI is busy -> returns SKIPPED immediately.
                    opened = await asyncio.wait_for(
                        recorded.open_card_reward(route, "offer:2:1"), timeout=0.5
                    )
                    assert unwrap(opened).result.status is native.RewardOpenStatus.SKIPPED
                    assert opened_offers == []
                finally:
                    gui_claim_gate.set()
                    await shadow.aclose()
        finally:
            journal.close()

    asyncio.run(scenario())


def test_ancient_event_random_greeting_matches_while_option_diff_diverges() -> None:
    """Ancient NPC greeting flavor text is ignored, while options/effects stay strict."""
    from sts2_harness.mirror_correspondence import canonical_digest

    def make_event_obs(
        *,
        instance_id: str,
        node_id: str,
        epoch: int,
        ancient: bool,
        greeting: str,
        option_desc: str = "Gain Pael's Tears.",
        option_enabled: bool = True,
    ) -> native.Observation:
        base = _make_run_obs(
            instance_id=instance_id,
            run_id="run-1",
            node_id=node_id,
            seq=1,
            floor=1,
            screen="event",
            action_ref=f"interaction:{epoch}:31",
            relic_ref=f"relic:{epoch}:2",
        )
        assert isinstance(base.state, native.RunState)
        ev_ref = f"event:{epoch}:26"
        opt_ref = f"option:{epoch}:27"
        return base.model_copy(
            update={
                "state": base.state.model_copy(
                    update={
                        "event": native.EventState(
                            ref=ev_ref,
                            name="Pael",
                            ancient=ancient,
                            definition_id="EVENT.PAEL",
                        ),
                        "actions": (
                            native.Action(
                                ref=f"interaction:{epoch}:31",
                                label="Pael's Tears",
                                enabled=option_enabled,
                                subject=opt_ref,
                            ),
                        ),
                    }
                ),
                "objects": {
                    **base.objects,
                    ev_ref: native.EventEntry(
                        kind=native.ObjectKind.EVENT,
                        name="Pael",
                        ancient=ancient,
                        definition_id="EVENT.PAEL",
                    ),
                    opt_ref: native.OptionEntry(
                        kind=native.ObjectKind.OPTION,
                        name="Pael's Tears",
                        definition_id="RELIC.PAELS_TEARS",
                    ),
                },
                "descriptions": {
                    **base.descriptions,
                    ev_ref: greeting,
                    opt_ref: option_desc,
                },
            }
        )

    sh_pael = make_event_obs(
        instance_id="sh", node_id="node-8", epoch=8, ancient=True, greeting="Welcome back, friend."
    )
    gui_pael = make_event_obs(
        instance_id="gui",
        node_id="node-20",
        epoch=20,
        ancient=True,
        greeting="Do you remember what it feels like to dream?",
    )
    assert MirrorCorrespondence().compare(sh_pael, gui_pael).matched
    assert canonical_digest(sh_pael) == canonical_digest(gui_pael)

    # Changing option effect or enabled flag still strictly diverges.
    gui_bad_option = make_event_obs(
        instance_id="gui",
        node_id="node-20",
        epoch=20,
        ancient=True,
        greeting="Do you remember what it feels like to dream?",
        option_desc="Different effect text.",
    )
    assert MirrorCorrespondence().compare(sh_pael, gui_bad_option).diverged

    gui_disabled_option = make_event_obs(
        instance_id="gui",
        node_id="node-20",
        epoch=20,
        ancient=True,
        greeting="Do you remember what it feels like to dream?",
        option_enabled=False,
    )
    assert MirrorCorrespondence().compare(sh_pael, gui_disabled_option).diverged

    # Non-ancient events still strictly compare event description text.
    sh_non_ancient = make_event_obs(
        instance_id="sh", node_id="node-8", epoch=8, ancient=False, greeting="Line A"
    )
    gui_non_ancient = make_event_obs(
        instance_id="gui", node_id="node-20", epoch=20, ancient=False, greeting="Line B"
    )
    assert MirrorCorrespondence().compare(sh_non_ancient, gui_non_ancient).diverged


def test_treasure_chest_post_state_ignores_delayed_proceed_enabled_until_proceed_clicked() -> None:
    """After open_chest, delayed GUI Proceed enable does not diverge post-state or relic pickup."""

    def make_treasure_obs(
        *,
        instance_id: str,
        node_id: str,
        epoch: int,
        proceed_enabled: bool,
        proceed_label: str,
    ) -> native.Observation:
        base = _make_run_obs(
            instance_id=instance_id,
            run_id="run-1",
            node_id=node_id,
            seq=2,
            floor=9,
            screen="treasure",
            action_ref=f"interaction:{epoch}:319",
            relic_ref=f"relic:{epoch}:320",
        )
        assert isinstance(base.state, native.RunState)
        return base.model_copy(
            update={
                "state": base.state.model_copy(
                    update={
                        "actions": (
                            native.Action(
                                ref=f"interaction:{epoch}:319",
                                label="Blood Vial",
                                enabled=True,
                                subject=f"relic:{epoch}:320",
                            ),
                            native.Action(
                                ref=f"interaction:{epoch}:22",
                                label="Open Chest",
                                enabled=False,
                                operation=native.ActionOperation.OPEN_CHEST,
                            ),
                            native.Action(
                                ref=f"interaction:{epoch}:23",
                                label=proceed_label,
                                enabled=proceed_enabled,
                                operation=native.ActionOperation.PROCEED,
                            ),
                        ),
                    }
                )
            }
        )

    sh = make_treasure_obs(
        instance_id="sh",
        node_id="node-8",
        epoch=8,
        proceed_enabled=True,
        proceed_label="Skip",
    )
    gui_animating = make_treasure_obs(
        instance_id="gui",
        node_id="node-11",
        epoch=11,
        proceed_enabled=False,
        proceed_label="Proceed",
    )
    # Post-state verification (next_step=None) matches immediately despite delayed Proceed button.
    assert MirrorCorrespondence().compare(sh, gui_animating, next_step=None).matched
    # Claiming the relic matches immediately too.
    claim = native.Interact(kind=native.StepKind.INTERACT, action="interaction:8:319")
    assert MirrorCorrespondence().compare(sh, gui_animating, next_step=claim).matched
    # Actually clicking Proceed still requires GUI Proceed to become enabled.
    proceed = native.Interact(kind=native.StepKind.INTERACT, action="interaction:8:23")
    mismatch = MirrorCorrespondence().compare(sh, gui_animating, next_step=proceed)
    assert mismatch.diverged
    assert mismatch.field_path == "state.actions[2].enabled"


def test_settle_waits_briefly_for_nearly_ready_pending_spawn_and_attaches() -> None:
    """When Shadow is nearly done booting at settle(), waiting briefly attaches on the spot."""

    async def scenario() -> None:
        sh_n1 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        sh_n2 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )
        gui_n1 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:44",
        )
        gui_n2 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:44",
        )

        class _SlowBootSpawner(_FakeSpawner):
            async def spawn_new_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
                await asyncio.sleep(0.08)
                return await super().spawn_new_run(bootstrap)

        gui_server = _FakeModServer(
            [gui_n1, gui_n2],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh_n1, sh_n2])
        spawner = _SlowBootSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                attach_wait_seconds=0.01,
                settle_attach_wait_seconds=0.5,
                settle_attach_min_elapsed_seconds=0.0,
            )
            try:
                assert unwrap(await game.admit()).allowed
                # Not ready during initial 10ms admit window.
                assert game.mode is MirrorMode.DIRECT_GUI
                route = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                step = native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:44")
                settled = unwrap(await game.settle(route, step))
                # Settle waited ~70ms, harvested the worker, and ran the step on Shadow!
                assert game.mode is MirrorMode.SHADOW_AHEAD
                assert len(sh_server.actions) == 1
                assert settled.request.step == step
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_buffer1_overlaps_next_admit_while_queue_full_and_gates_settle() -> None:
    """BUFFER_1 allows Batch 3 admit() while 2 batches are inflight, gating at settle()."""

    async def scenario() -> None:
        sh_states = [
            _make_run_obs(
                instance_id="sh",
                run_id="rs",
                node_id=f"n{i}",
                seq=i,
                floor=i - 1,
                action_ref=f"interaction:{i}:1",
            )
            for i in range(1, 5)
        ]
        gui_states = [
            _make_run_obs(
                instance_id="gui",
                run_id="rg",
                node_id=f"n{i}",
                seq=i,
                floor=i - 1,
                action_ref=f"interaction:{i}:40",
            )
            for i in range(1, 5)
        ]

        gui_gate = asyncio.Event()
        gui_server = _FakeModServer(
            gui_states,
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            action_gate=gui_gate,
        )
        sh_server = _FakeModServer(sh_states)
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                policy=LookaheadPolicy.BUFFER_1,
            )
            try:
                # Batch 1: attach & settle while GUI is gated on Batch 1.
                admit1 = unwrap(await game.admit())
                assert admit1.allowed and game.mode is MirrorMode.SHADOW_AHEAD
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )
                await asyncio.wait_for(gui_server.action_entered.wait(), timeout=2.0)

                # Batch 2: admit & settle immediately into buffer slot (inflight == 2).
                admit2 = await asyncio.wait_for(game.admit(), timeout=1.0)
                assert unwrap(admit2).allowed
                r2 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id=admit2.observations[-1].location.node_id or "",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r2, native.Interact(kind=native.StepKind.INTERACT, action="interaction:2:1")
                    )
                )

                # Batch 3: admit() MUST NOT block even though 2 batches are inflight!
                admit3 = await asyncio.wait_for(game.admit(), timeout=1.0)
                assert unwrap(admit3).allowed
                r3 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id=admit3.observations[-1].location.node_id or "",
                    owner=native.DecisionOwner.RUN,
                )

                # Batch 3 settle() MUST gate until GUI finishes Batch 1 (queue depth stays <= 2).
                settle3_task = asyncio.create_task(
                    game.settle(
                        r3, native.Interact(kind=native.StepKind.INTERACT, action="interaction:3:1")
                    )
                )
                await asyncio.sleep(0.05)
                assert not settle3_task.done()

                # Release GUI gate -> Batch 1 finishes, Batch 3 settles cleanly.
                gui_gate.set()
                settled3 = unwrap(await asyncio.wait_for(settle3_task, timeout=2.0))
                assert isinstance(settled3.receipt, native.ReceiptCompleted)
            finally:
                gui_gate.set()
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_caches_state_reads_across_admit_and_settle() -> None:
    """Single-writer Shadow reuses cached observations across admit and settle."""

    async def scenario() -> None:
        sh_states = [
            _make_run_obs(
                instance_id="sh",
                run_id="rs",
                node_id=f"n{i}",
                seq=i,
                floor=i - 1,
                action_ref=f"interaction:{i}:1",
            )
            for i in range(1, 4)
        ]
        gui_states = [
            _make_run_obs(
                instance_id="gui",
                run_id="rg",
                node_id=f"n{i}",
                seq=i,
                floor=i - 1,
                action_ref=f"interaction:{i}:30",
            )
            for i in range(1, 4)
        ]

        class _CountingShadowServer(_FakeModServer):
            state_reads = 0

            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/state":
                    self.state_reads += 1
                return await super().handle(request)

        gui_server = _FakeModServer(
            gui_states,
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _CountingShadowServer(sh_states)
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                policy=LookaheadPolicy.BUFFER_1,
            )
            try:
                # Attach + admit1 uses handle.opening cached state (0 Shadow /state calls).
                admit1 = await game.admit()
                assert unwrap(admit1).allowed
                assert sh_server.state_reads == 0

                # Settle step 1: shadow_before uses cache (0 calls), shadow_after reads once (1).
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )
                assert sh_server.state_reads == 1

                # Next admit() reuses cached shadow_after (still 1 /state read total).
                admit2 = await game.admit()
                assert unwrap(admit2).allowed
                assert admit2.observations[-1].location.node_id == "shadow:n2"
                assert sh_server.state_reads == 1

                # Settle step 2: shadow_before uses cache, shadow_after reads once (total 2).
                r2 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="shadow:n2",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r2, native.Interact(kind=native.StepKind.INTERACT, action="interaction:2:1")
                    )
                )
                assert sh_server.state_reads == 2
                # Explicit observe() always reads live /state (total 3) so shadow /state faults
                # are surfaced immediately, while refreshing the cache for subsequent admit/settle.
                obs2 = unwrap(await game.observe()).observation
                assert obs2.location.node_id == "shadow:n3"
                assert sh_server.state_reads == 3
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_async_present_queues_fifo_and_emits_timing_diagnostics(tmp_path: Path) -> None:
    """QueuedPresentation returns immediately, runs FIFO before next step, and emits timing."""

    async def scenario() -> None:
        sh_n1 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        sh_n2 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )
        gui_n1 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:55",
        )
        gui_n2 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:55",
        )

        present_entered = asyncio.Event()
        present_gate = asyncio.Event()
        gui_order: list[str] = []

        class _GatedPresentServer(_FakeModServer):
            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/map/present":
                    gui_order.append("present_start")
                    present_entered.set()
                    await present_gate.wait()
                    gui_order.append("present_end")
                elif request.url.path == "/action":
                    gui_order.append("action")
                return await super().handle(request)

        gui_server = _GatedPresentServer(
            [gui_n1, gui_n2],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh_n1, sh_n2])
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])
        diagnostics = Diagnostics(None, directory=tmp_path)

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                policy=LookaheadPolicy.BUFFER_1,
                diagnostics=diagnostics,
            )
            try:
                assert unwrap(await game.admit()).allowed
                route1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.display_for_viewer("Route plan cue")
                # present() returns immediately while GUI map drawing is still blocked!
                pres = await asyncio.wait_for(
                    game.present(
                        route1, (native.PresentationEdge(**{"from": "0:0", "to": "1:0"}),)
                    ),
                    timeout=0.5,
                )
                assert isinstance(pres.outcome, Presented)
                assert isinstance(pres.outcome.receipt, native.PresentationCompleted)

                await asyncio.wait_for(present_entered.wait(), timeout=2.0)

                # Under BUFFER_1, next step also settles on Shadow and queues behind present!
                await game.display_for_viewer("Move cue")
                settled = await asyncio.wait_for(
                    game.settle(
                        route1,
                        native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1"),
                    ),
                    timeout=0.5,
                )
                assert isinstance(unwrap(settled).receipt, native.ReceiptCompleted)
                # GUI must NOT start the action before map presentation completes!
                await asyncio.sleep(0.05)
                assert gui_order == ["present_start"]

                # Release map presentation -> GUI finishes present, then runs the step FIFO!
                present_gate.set()
                for _ in range(50):
                    if len(gui_server.actions) >= 1 and game.gui_idle:
                        break
                    await asyncio.sleep(0.02)
                assert gui_order == ["present_start", "present_end", "action"]
                assert gui_server.displays == ["Route plan cue", "Move cue"]
                assert len(gui_server.presentations) == 1
            finally:
                present_gate.set()
                await game.aclose()

        diag_lines = [
            json.loads(line)
            for line in (tmp_path / "diagnostics.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        timing_phases = {row["phase"] for row in diag_lines if row.get("event") == "shadow_timing"}
        assert {"admit", "present", "settle", "mirror_present", "mirror_step"} <= timing_phases

    asyncio.run(scenario())


def test_buffer1_speculative_rejection_clears_pending_displays() -> None:
    """If GUI diverges during speculative Batch 3 inference, Batch 3 clears pending displays."""

    async def scenario() -> None:
        sh_states = [
            _make_run_obs(
                instance_id="sh",
                run_id="rs",
                node_id=f"n{i}",
                seq=i,
                floor=i - 1,
                action_ref=f"interaction:{i}:1",
            )
            for i in range(1, 5)
        ]
        gui_states = [
            _make_run_obs(
                instance_id="gui",
                run_id="rg",
                node_id="n1",
                seq=1,
                floor=0,
                action_ref="interaction:1:40",
            ),
            _make_run_obs(
                instance_id="gui",
                run_id="rg",
                node_id="n2",
                seq=2,
                floor=1,
                gold=777,
                action_ref="interaction:2:40",
            ),
        ]

        gui_gate = asyncio.Event()
        gui_server = _FakeModServer(
            gui_states,
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            action_gate=gui_gate,
        )
        sh_server = _FakeModServer(sh_states)
        spawner = _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_server)])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                policy=LookaheadPolicy.BUFFER_1,
                transient_settle_seconds=0.05,
            )
            try:
                assert unwrap(await game.admit()).allowed
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )
                await asyncio.wait_for(gui_server.action_entered.wait(), timeout=2.0)

                admit2 = await game.admit()
                assert unwrap(admit2).allowed
                r2 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id=admit2.observations[-1].location.node_id or "",
                    owner=native.DecisionOwner.RUN,
                )
                unwrap(
                    await game.settle(
                        r2, native.Interact(kind=native.StepKind.INTERACT, action="interaction:2:1")
                    )
                )

                # Speculative Batch 3 admit while queue is full.
                admit3 = await asyncio.wait_for(game.admit(), timeout=1.0)
                assert unwrap(admit3).allowed
                r3 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id=admit3.observations[-1].location.node_id or "",
                    owner=native.DecisionOwner.RUN,
                )
                # Release Batch 1 -> GUI post-state gold=777 diverges!
                gui_gate.set()
                for _ in range(40):
                    if game.diverged_reason is not None:
                        break
                    await asyncio.sleep(0.02)
                assert game.diverged_reason is not None

                # Submitting Batch 3 rejects with ROUTE_CHANGED and drops stale display cue.
                await game.display_for_viewer("Stale Batch 3 reason")
                rejected = unwrap(
                    await game.settle(
                        r3, native.Interact(kind=native.StepKind.INTERACT, action="interaction:3:1")
                    )
                )
                assert isinstance(rejected.receipt, native.ReceiptRejected)
                assert rejected.receipt.error.code is native.ErrorCode.ROUTE_CHANGED
                assert game.mode is MirrorMode.DIRECT_GUI
                assert "Stale Batch 3 reason" not in gui_server.displays
            finally:
                gui_gate.set()
                await game.aclose()

    asyncio.run(scenario())


def test_shadow_present_accepts_not_needed_restoration_and_diverges_on_failed_drawing() -> None:
    """Already-open map returns restoration=not_needed (valid), while drawing=failed diverges."""

    async def scenario() -> None:
        sh_n1 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        sh_n2 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )
        gui_n1 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:55",
        )
        gui_n2 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:55",
        )

        class _CustomPresentServer(_FakeModServer):
            def __init__(self, states: list[native.Observation], drawing: str, rest: str) -> None:
                super().__init__(
                    states,
                    bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
                )
                self._drawing = drawing
                self._rest = rest

            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/map/present":
                    payload = json.loads(request.content.decode("utf-8"))
                    self.presentations.append(payload)
                    op_id = payload["operation_id"]
                    self.last_presentation = native.Presentation(
                        operation_id=op_id,
                        phase=native.PresentationPhase.RESTORED,
                        drawing=native.PresentationDrawing(self._drawing),
                        restoration=native.PresentationRestoration(self._rest),
                        gate=native.PresentationGate.OPEN,
                    )
                    return httpx.Response(
                        200,
                        json={
                            "operation_id": op_id,
                            "status": "completed",
                            "drawing": self._drawing,
                            "restoration": self._rest,
                            "gate": "open",
                        },
                    )
                return await super().handle(request)

        # Case 1: already-open map -> drawing=shown, restoration=not_needed, gate=open -> OK!
        gui_ok = _CustomPresentServer([gui_n1, gui_n2], "shown", "not_needed")
        sh_ok = _FakeModServer([sh_n1, sh_n2])
        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_ok.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_ok)]),
                gui_instance_id="gui",
                gui_run_id="rg",
                policy=LookaheadPolicy.BUFFER_1,
            )
            try:
                assert unwrap(await game.admit()).allowed
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present(r1, (native.PresentationEdge(**{"from": "0:0", "to": "1:0"}),))
                unwrap(
                    await game.settle(
                        r1,
                        native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1"),
                    )
                )
                for _ in range(50):
                    if len(gui_ok.actions) >= 1 and game.gui_idle:
                        break
                    await asyncio.sleep(0.02)
                assert game.diverged_reason is None
                assert len(gui_ok.presentations) == 1
                assert len(gui_ok.actions) == 1
            finally:
                await game.aclose()

        # Case 2: drawing=failed, restoration=restored, gate=open -> triggers divergence!
        gui_bad = _CustomPresentServer([gui_n1, gui_n2], "failed", "restored")
        sh_bad = _FakeModServer([sh_n1, sh_n2])
        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_bad.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_bad)]),
                gui_instance_id="gui",
                gui_run_id="rg",
                policy=LookaheadPolicy.BUFFER_1,
            )
            try:
                assert unwrap(await game.admit()).allowed
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                await game.present(r1, (native.PresentationEdge(**{"from": "0:0", "to": "1:0"}),))
                for _ in range(50):
                    if game.diverged_reason is not None:
                        break
                    await asyncio.sleep(0.02)
                assert game.diverged_reason == "present_unconfirmed:failed:restored:open"
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_viewer_reason_delayed_until_gui_executes_step() -> None:
    """In SHADOW_AHEAD mode, viewer_reason must fire with GUI display, not ahead on shadow."""
    from sts2_harness.execution.reason_display import ViewerReason, ViewerReasonKind

    async def scenario() -> None:
        gui_n1 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        gui_n2 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )
        gui_n3 = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n3",
            seq=3,
            floor=2,
            action_ref="interaction:3:1",
        )
        sh_n1 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n1",
            seq=1,
            floor=0,
            action_ref="interaction:1:1",
        )
        sh_n2 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n2",
            seq=2,
            floor=1,
            action_ref="interaction:2:1",
        )
        sh_n3 = _make_run_obs(
            instance_id="sh",
            run_id="rs",
            node_id="n3",
            seq=3,
            floor=2,
            action_ref="interaction:3:1",
        )

        release_first_gui_step = asyncio.Event()
        first_gui_started = asyncio.Event()
        timeline: list[tuple[str, str]] = []

        class _GateFirstStepServer(_FakeModServer):
            def __init__(self, states: list[native.Observation]) -> None:
                super().__init__(
                    states,
                    bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
                )
                self._step_calls = 0

            async def handle(self, request: httpx.Request) -> httpx.Response:
                if request.url.path == "/display":
                    body = json.loads(request.content.decode("utf-8"))
                    timeline.append(("display", str(body.get("reason", ""))))
                if request.url.path == "/action":
                    self._step_calls += 1
                    if self._step_calls == 1:
                        first_gui_started.set()
                        await release_first_gui_step.wait()
                return await super().handle(request)

        gui_srv = _GateFirstStepServer([gui_n1, gui_n2, gui_n3])
        sh_srv = _FakeModServer([sh_n1, sh_n2, sh_n3])

        def on_viewer_reason(vr: ViewerReason) -> None:
            timeline.append(("viewer_reason", vr.display_reason))

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_srv.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                _FakeSpawner(new_run_handles=[_FakeShadowHandle(sh_srv)]),
                gui_instance_id="gui",
                gui_run_id="rg",
                policy=LookaheadPolicy.BUFFER_1,
                on_viewer_reason=on_viewer_reason,
            )
            try:
                assert unwrap(await game.admit()).allowed
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                # Batch 1: shadow settles while GUI blocks inside step 1
                await game.display_for_viewer("turn-1-reason")
                game.viewer_reason_for_viewer(
                    ViewerReason(
                        kind=ViewerReasonKind.ACTION,
                        display_reason="turn-1-reason",
                        game_language="zhs",
                    )
                )
                unwrap(
                    await game.settle(
                        r1,
                        native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1"),
                    )
                )
                await asyncio.wait_for(first_gui_started.wait(), timeout=2.0)
                assert ("display", "turn-1-reason") in timeline
                assert ("viewer_reason", "turn-1-reason") in timeline

                # Batch 2: shadow advances ahead while GUI is STILL busy on step 1
                assert unwrap(await game.admit()).allowed
                obs2 = unwrap(await game.observe()).observation
                assert obs2.location.run_id is not None
                assert obs2.location.node_id is not None
                assert obs2.location.owner is not None
                r2_live = native.RouteKey(
                    game_instance_id=obs2.location.game_instance_id,
                    run_id=obs2.location.run_id,
                    node_id=obs2.location.node_id,
                    owner=obs2.location.owner,
                )
                assert isinstance(obs2.state, native.RunState)
                await game.display_for_viewer("turn-2-reason")
                game.viewer_reason_for_viewer(
                    ViewerReason(
                        kind=ViewerReasonKind.ACTION,
                        display_reason="turn-2-reason",
                        game_language="zhs",
                    )
                )
                settle2 = unwrap(
                    await game.settle(
                        r2_live,
                        native.Interact(
                            kind=native.StepKind.INTERACT, action=obs2.state.actions[0].ref
                        ),
                    )
                )
                assert settle2.receipt is not None
                assert settle2.receipt.status is native.ResultStatus.COMPLETED
                await asyncio.sleep(0.05)
                # Turn 2 viewer_reason must not fire while GUI is still on Turn 1
                assert ("viewer_reason", "turn-2-reason") not in timeline
                assert ("display", "turn-2-reason") not in timeline

                # Release GUI step 1 -> GUI advances to n2 and emits turn-2 display & reason
                release_first_gui_step.set()
                for _ in range(50):
                    if len(gui_srv.actions) >= 2 and game.gui_idle:
                        break
                    await asyncio.sleep(0.02)
                assert game.diverged_reason is None
                assert timeline == [
                    ("display", "turn-1-reason"),
                    ("viewer_reason", "turn-1-reason"),
                    ("display", "turn-2-reason"),
                    ("viewer_reason", "turn-2-reason"),
                ]

                # Stale present must discard pending viewer_reason without emitting
                stale_route = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="stale",
                    owner=native.DecisionOwner.RUN,
                )
                game.viewer_reason_for_viewer(
                    ViewerReason(
                        kind=ViewerReasonKind.ACTION,
                        display_reason="discarded-reason",
                        game_language="zhs",
                    )
                )
                await game.present(
                    stale_route, (native.PresentationEdge(**{"from": "0:0", "to": "1:0"}),)
                )
                assert ("viewer_reason", "discarded-reason") not in timeline
            finally:
                await game.aclose()

    asyncio.run(scenario())
