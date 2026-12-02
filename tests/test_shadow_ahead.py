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
    RunEnded,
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
            return httpx.Response(
                200,
                content=native.Status(
                    presentation=self.last_presentation,
                    location=self.current.location,
                    control_intent=self.control,
                    input_readiness=self.current.input_readiness,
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
            instance_id="sh-1", run_id="run-s", node_id="n1", seq=1, floor=0,
            action_ref="interaction:1:1", relic_ref="relic:1:2",
        )
        sh_obs2 = _make_run_obs(
            instance_id="sh-1", run_id="run-s", node_id="n2", seq=2, floor=1,
            action_ref="interaction:2:1", relic_ref="relic:1:2",
        )
        sh_obs3 = _make_run_obs(
            instance_id="sh-1", run_id="run-s", node_id="n3", seq=3, floor=2,
            action_ref="interaction:3:1", relic_ref="relic:1:2",
        )

        gui_obs1 = _make_run_obs(
            instance_id="gui-1", run_id="run-g", node_id="g-n1", seq=1, floor=0,
            action_ref="interaction:1:4", relic_ref="relic:1:8",
        )
        gui_obs2 = _make_run_obs(
            instance_id="gui-1", run_id="run-g", node_id="g-n2", seq=2, floor=1,
            action_ref="interaction:2:9", relic_ref="relic:1:8",
        )
        gui_obs3 = _make_run_obs(
            instance_id="gui-1", run_id="run-g", node_id="g-n3", seq=3, floor=2,
            action_ref="interaction:3:5", relic_ref="relic:1:8",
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
            gui_live = LiveGame(
                gui_client, namespace="gui", game_instance_id="gui", run_id="rg"
            )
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


def test_shadow_ahead_pause_resume_clean_and_manual_click_resync_at_map_frontier(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        sh1 = _make_run_obs(instance_id="sh1", run_id="rs1", node_id="n1", seq=1, floor=0, hp=70)
        sh2 = _make_run_obs(instance_id="sh1", run_id="rs1", node_id="n2", seq=2, floor=1, hp=70)

        gui1 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0, hp=70)
        gui2 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n2", seq=2, floor=1, hp=70)
        # After manual click while paused, GUI is on floor 1 map frontier with HP 65.
        gui_manual_frontier = _make_run_obs(
            instance_id="gui",
            run_id="rg",
            node_id="n2-manual",
            seq=3,
            floor=1,
            hp=65,
            screen="map",
            room_type="monster",
            relic_status="active",
        )
        # Mode B continued Shadow loads from current_run.save (room_type=None, normal relic).
        sh_resync_obs = _make_run_obs(
            instance_id="sh2",
            run_id="rs2",
            node_id="n-cont",
            seq=1,
            floor=1,
            hp=65,
            screen="map",
            room_type=None,
            relic_status="normal",
        )

        # First action triggers a Pause race (reject_pause_once=True) -> must NOT diverge!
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
                current_run_save_path="/tmp/current_run.save",
            ),
            reject_pause_once=True,
        )
        sh1_handle = _FakeShadowHandle(_FakeModServer([sh1, sh2]))
        sh2_handle = _FakeShadowHandle(_FakeModServer([sh_resync_obs]))
        spawner = _FakeSpawner(new_run_handles=[sh1_handle], continue_handles=[sh2_handle])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client, namespace="gui", game_instance_id="gui", run_id="rg"
            )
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

                # Now user pauses AND manually changes GUI state (HP 70 -> 65) on a Map Frontier!
                gui_server.control = native.ControlIntent.PAUSED
                gui_server.observations = [gui_manual_frontier]
                gui_server.index = 0
                gui_server.bootstrap = _make_bootstrap(
                    instance_id="gui",
                    run_id="rg",
                    act=1,
                    floor=1,
                    save_idle=True,
                    action_queue_empty=True,
                    has_run_save=True,
                    current_run_save_path="/tmp/current_run.save",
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

                # Next admit() at the Map Frontier triggers Mode B continue_existing_run resync!
                admit_resynced = await game.admit()
                assert isinstance(admit_resynced.outcome, Admitted)
                assert len(spawner.continue_calls) == 1
                assert game.mode is MirrorMode.SHADOW_AHEAD
                assert not sh2_handle.closed
                assert admit_resynced.observations[-1].location.node_id == "n2-manual"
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
            gui_live = LiveGame(
                gui_client, namespace="gui", game_instance_id="gui", run_id="rg"
            )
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


# ---- 8. Regression Tests for Independent Review P0 & P1 Findings ----


def test_live_session_with_recorded_game_journal_and_shadow_ahead(tmp_path: Path) -> None:
    """P0-1: live_session + RecordedGame + real SQLite Journal mirrors cleanly to GUI."""
    from sts2_harness.decisions import ActionDecision, ActionKind, ActionProposal, ActionStep
    from sts2_harness.journal import (
        DeckContextPolicy,
        Journal,
        Manifest,
        SessionMaterials,
        current_core_identity,
    )
    from sts2_harness.live_session import live_session
    from sts2_harness.loop import RunFlow

    async def scenario() -> None:
        sh1 = _make_run_obs(
            instance_id="sh", run_id="rs", node_id="n1", seq=1, floor=0,
            action_ref="interaction:1:1", relic_ref="relic:1:2",
        )
        sh2 = terminal(sh1)
        gui1 = _make_run_obs(
            instance_id="gui", run_id="rg", node_id="g1", seq=1, floor=0,
            action_ref="interaction:1:6", relic_ref="relic:1:9",
        )
        gui2 = terminal(gui1)

        gui_server = _FakeModServer(
            [gui1, gui2],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            terminal_on_last=True,
        )
        sh_server = _FakeModServer([sh1, sh2], terminal_on_last=True)
        sh_handle = _FakeShadowHandle(sh_server)
        spawner = _FakeSpawner(new_run_handles=[sh_handle])

        archive = tmp_path / "run" / "archive.sqlite"
        manifest = Manifest(
            minimal=True,
            deck_context_policy=DeckContextPolicy.ACT_LOCAL_V1,
            materials=SessionMaterials(
                entry_documents_enabled=False, act_guidance={}, battle_guidance=()
            ),
            recording_id="rec-shadow-1",
            game_instance_id="gui",
            run_id="rg",
            initial_notes="",
            **current_core_identity(),
        )

        class _OneStepRun:
            route_plan = None

            async def decide(self, task: object, observation: native.Observation) -> ActionDecision:
                del task
                assert isinstance(observation.state, native.RunState)
                action_ref = observation.state.actions[0].ref
                return ActionDecision(
                    ActionProposal(
                        (ActionStep(ActionKind.INTERACT, action_ref),),
                        reason="Proceed through shadow.",
                    )
                )

            async def accept(self, outcome: object) -> None:
                del outcome

        class _SingleStepFlow(RunFlow):
            def __init__(self, execution: object, run_role: _OneStepRun) -> None:
                from sts2_harness.execution import Execution

                assert isinstance(execution, Execution)
                self._execution = execution
                self._run_role = run_role

            async def run(self) -> RunEnded:
                from sts2_harness.decisions import ActTask
                from sts2_harness.execution import Executed
                from sts2_harness.game import RunEndReason

                admitted = await self._execution.admit()
                assert isinstance(admitted, native.Observation)
                loc = admitted.location
                assert loc.run_id and loc.node_id and loc.owner
                route = native.RouteKey(
                    game_instance_id=loc.game_instance_id,
                    run_id=loc.run_id,
                    node_id=loc.node_id,
                    owner=loc.owner,
                )
                unit = await self._execution.run_unit(self._run_role, ActTask(route))
                assert isinstance(unit, Executed)
                assert unit.ended is not None and unit.ended.reason is RunEndReason.TERMINAL
                return RunEnded(RunEndReason.TERMINAL, None)

        client = ModClient("http://gui.test", transport=httpx.MockTransport(gui_server.handle))
        async with live_session(
            client,
            manifest,
            archive,
            run_factory=lambda exc, notes, rec: _OneStepRun(),  # type: ignore[return-value]
            combat_factory=lambda exc, rec, obs, notes: _OneStepRun(),  # type: ignore[return-value]
            flow_factory=lambda exc, rec, notes, run, combat: _SingleStepFlow(  # type: ignore[return-value]
                exc, cast(_OneStepRun, run)
            ),
            display_reasons=True,
            present_card_rewards=True,
            shadow_spawner=spawner,
        ) as session:
            await session.run()

        # GUI received the translated step and display reason with zero Journal RuntimeErrors!
        assert len(gui_server.actions) == 1
        assert cast(native.Interact, gui_server.actions[0].step).action == "interaction:1:6"
        assert gui_server.displays == ["Proceed through shadow."]
        assert sh_handle.closed
        # SQLite archive sealed cleanly and can be opened.
        reader = Journal.open(archive)
        assert reader.manifest.recording_id == "rec-shadow-1"

    asyncio.run(scenario())


def test_terminal_drain_rejects_false_terminal_on_gui_divergence_or_pause_timeout() -> None:
    """P0-2 / P1-3: Never return TERMINAL if Foreground GUI diverges or stays paused."""

    async def scenario() -> None:
        # Case A: Shadow settles TERMINAL, but GUI returns READY (diverged) -> must fall back!
        sh1 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n1", seq=1, floor=0)
        sh_term = terminal(sh1)
        gui1 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0)
        gui2_alive = _make_run_obs(instance_id="gui", run_id="rg", node_id="n2", seq=2, floor=1)

        gui_server = _FakeModServer(
            [gui1, gui2_alive],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            terminal_on_last=False,
        )
        sh_server = _FakeModServer([sh1, sh_term], terminal_on_last=True)
        sh_handle = _FakeShadowHandle(sh_server)
        spawner = _FakeSpawner(new_run_handles=[sh_handle])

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
                terminal_drain_timeout_seconds=0.3,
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
                settled = unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )
                # Must NOT falsely report TERMINAL while GUI is still alive!
                assert isinstance(settled.receipt, native.ReceiptRejected)
                assert settled.receipt.error.code is native.ErrorCode.ROUTE_CHANGED
                assert game.mode is MirrorMode.DIRECT_GUI
                assert sh_handle.closed
            finally:
                await game.aclose()

        # Case B: GUI paused indefinitely during terminal drain -> bounded timeout, no hang!
        sh_handle_b = _FakeShadowHandle(_FakeModServer([sh1, sh_term], terminal_on_last=True))
        gui_gate = asyncio.Event()
        gui_server_b = _FakeModServer(
            [gui1, gui2_alive],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            action_gate=gui_gate,
            reject_pause_once=True,
        )
        spawner_b = _FakeSpawner(new_run_handles=[sh_handle_b])
        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server_b.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner_b,
                gui_instance_id="gui",
                gui_run_id="rg",
                terminal_drain_timeout_seconds=0.25,
            )
            try:
                assert unwrap(await game.admit()).allowed
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                settled = unwrap(
                    await asyncio.wait_for(
                        game.settle(
                            r1,
                            native.Interact(
                                kind=native.StepKind.INTERACT, action="interaction:1:1"
                            ),
                        ),
                        timeout=2.0,
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptRejected)
                assert game.mode is MirrorMode.DIRECT_GUI
                assert sh_handle_b.closed
            finally:
                gui_gate.set()
                await game.aclose()

    asyncio.run(scenario())


def test_opening_node_fallback_never_forwards_untranslated_shadow_refs() -> None:
    """P0-3: After observe() fallback on opening node, settle/present reject Shadow refs."""

    async def scenario() -> None:
        sh1 = _make_run_obs(
            instance_id="sh", run_id="rs", node_id="n1", seq=1, floor=0,
            action_ref="interaction:1:1", relic_ref="relic:1:2",
        )
        gui1 = _make_run_obs(
            instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0,
            action_ref="interaction:1:9", relic_ref="relic:1:8",
        )
        gui_server = _FakeModServer(
            [gui1],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh1])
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

                # Trigger divergence while LLM is thinking on opening node, then call observe().
                await game._trigger_divergence("injected_divergence", None, gui1)  # type: ignore[reportPrivateUsage]
                unwrap(await game.observe())
                assert game.mode is MirrorMode.DIRECT_GUI

                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                # Must reject untranslated Shadow ref instead of forwarding to GUI!
                settled = unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptRejected)
                assert settled.receipt.error.code is native.ErrorCode.ROUTE_CHANGED
                assert gui_server.actions == []

                pres = unwrap(
                    await game.present(
                        r1, (native.PresentationEdge(**{"from": "0:0", "to": "1:0"}),)
                    )
                )
                assert isinstance(pres.receipt, native.PresentationRejected)
                assert gui_server.presentations == []
            finally:
                await game.aclose()

    asyncio.run(scenario())


def test_pause_until_resumed_while_gui_step_inflight_serializes_cleanly() -> None:
    """P0-2 / Sol P1-1: pause_until_resumed during active GUI step avoids _inflight RuntimeError."""

    async def scenario() -> None:
        sh1 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n1", seq=1, floor=0)
        sh2 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n2", seq=2, floor=1)
        gui1 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0)
        gui2 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n2", seq=2, floor=1)

        gui_gate = asyncio.Event()
        gui_server = _FakeModServer(
            [gui1, gui2],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
            action_gate=gui_gate,
        )
        sh_server = _FakeModServer([sh1, sh2])
        sh_handle = _FakeShadowHandle(sh_server)
        spawner = _FakeSpawner(new_run_handles=[sh_handle])

        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server.handle)
        ) as gui_client:
            gui_live = LiveGame(
                gui_client,
                namespace="gui",
                game_instance_id="gui",
                run_id="rg",
                wait=lambda _: asyncio.sleep(0.02),
            )
            game = ShadowAheadGame(
                gui_client,
                gui_live,
                spawner,
                gui_instance_id="gui",
                gui_run_id="rg",
                wait=lambda _: asyncio.sleep(0.02),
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

                # Call pause_until_resumed while mirror's GUI action is STILL in flight!
                pause_task = asyncio.create_task(game.pause_until_resumed(None))
                await asyncio.sleep(0.05)
                assert not pause_task.done()

                # Let the in-flight GUI step complete, then simulate user clicking Start.
                gui_gate.set()
                await asyncio.sleep(0.05)
                gui_server.control = native.ControlIntent.RUNNING

                resumed = unwrap(await asyncio.wait_for(pause_task, timeout=2.0))
                assert resumed.observation.location.game_instance_id == "gui"
                assert game.mode is MirrorMode.SHADOW_AHEAD
                assert not sh_handle.closed
            finally:
                gui_gate.set()
                await game.aclose()

    asyncio.run(scenario())


def test_profile2_snapshot_start_json_compat_and_eval_native_policy(tmp_path: Path) -> None:
    """P0-4 & Sol P1-6: Profile 2/3 paths, baseline start.json compat, and eval policy isolation."""
    from sts2_harness.headless import (
        CopiedProfileFiles,
        PresentationMode,
        StandardRunRecipe,
        restore_profile_snapshot,
        snapshot_profile_files,
    )
    from sts2_harness_eval.native import NativeLaunch

    src = tmp_path / "src"
    src.mkdir()
    for name in ("settings.save", "progress.save", "prefs.save", "current_run.save"):
        (src / name).write_text(f"content:{name}", encoding="utf-8")

    copied = CopiedProfileFiles(
        settings_path=src / "settings.save",
        progress_path=src / "progress.save",
        prefs_path=src / "prefs.save",
        current_run_save_path=src / "current_run.save",
        profile_id=2,
    )
    snapshot = tmp_path / "snap"
    user_dir = tmp_path / "user"
    snapshot_profile_files(copied, snapshot, include_run_save=True)
    restore_profile_snapshot(snapshot, user_dir)

    assert (user_dir / "default/1/settings.save").read_text() == "content:settings.save"
    assert (
        user_dir / "default/1/modded/profile2/saves/progress.save"
    ).read_text() == "content:progress.save"
    assert (
        user_dir / "default/1/modded/profile2/saves/prefs.save"
    ).read_text() == "content:prefs.save"
    assert (
        user_dir / "default/1/modded/profile2/saves/current_run.save"
    ).read_text() == "content:current_run.save"
    assert not (user_dir / "default/1/modded/profile1").exists()

    # Baseline Mod compatibility: ordinary RECIPE start.json excludes continue_existing_run.
    recipe = StandardRunRecipe()
    ordinary_json = json.loads(recipe.model_dump_json(exclude={"continue_existing_run"}))
    assert "continue_existing_run" not in ordinary_json

    # NativeLaunch selects its own presentation mode explicitly rather than inheriting INSTANT.
    normal_launch = NativeLaunch(tmp_path / "g", tmp_path / "t", tmp_path / "out")
    assert normal_launch.options(recipe).presentation is PresentationMode.NORMAL
    assert normal_launch.options(recipe).effective_max_fps == 30
    instant_launch = NativeLaunch(
        tmp_path / "g", tmp_path / "t", tmp_path / "out", instant_presentation=True
    )
    assert instant_launch.options(recipe).presentation is PresentationMode.INSTANT
    assert instant_launch.options(recipe).effective_max_fps == 60


def test_bundle_members_ref_translation_transient_enabled_and_strict_preview_shortcut() -> None:
    """Sol P1-4 / Neon P1-6: BundleEntry.members translation, actions[i].enabled, strict preview."""
    from sts2_harness.shadow_ahead import QueuedStep, is_already_preview_opened_reward

    assert is_transient_mismatch("state.actions[0].enabled") is True
    assert is_transient_mismatch("state.actions[12].enabled") is True
    assert is_transient_mismatch("state.actions[0].label") is False

    # BundleEntry.members must translate shifted card refs cleanly.
    sh = _make_run_obs(
        instance_id="sh", run_id="rs", node_id="n1",
        action_ref="interaction:1:1", relic_ref="relic:1:2",
        offer_ref="offer:1:1", card_refs=["card:1:1", "card:1:2"],
    )
    gui = _make_run_obs(
        instance_id="gui", run_id="rg", node_id="n1",
        action_ref="interaction:1:5", relic_ref="relic:1:6",
        offer_ref="offer:1:7", card_refs=["card:1:10", "card:1:11"],
    )
    sh_data = json.loads(sh.to_json())
    gui_data = json.loads(gui.to_json())
    sh_data["objects"]["bundle:1:1"] = {
        "kind": "bundle",
        "name": "Bundle",
        "members": ["card:1:1", "card:1:2"],
    }
    gui_data["objects"]["bundle:1:9"] = {
        "kind": "bundle",
        "name": "Bundle",
        "members": ["card:1:10", "card:1:11"],
    }
    sh_bundle = native.Observation.model_validate_json(json.dumps(sh_data))
    gui_bundle = native.Observation.model_validate_json(json.dumps(gui_data))
    corr = MirrorCorrespondence()
    match = corr.compare(sh_bundle, gui_bundle)
    assert match.matched
    assert match.ref_map["bundle:1:1"] == "bundle:1:9"
    assert match.ref_map["card:1:1"] == "card:1:10"

    # Strict preview shortcut must NOT skip when GUI has a different offer ref open!
    gui_wrong_offer_open = _make_run_obs(
        instance_id="gui", run_id="rg", node_id="n1", screen="rewards",
        action_ref="interaction:1:5", relic_ref="relic:1:6",
        offer_ref="offer:1:99", card_refs=["card:1:10", "card:1:11"],
        selection_candidates=["card:1:10", "card:1:11"],
    )
    sh_closed = _make_run_obs(
        instance_id="sh", run_id="rs", node_id="n1", screen="rewards",
        action_ref="interaction:1:1", relic_ref="relic:1:2",
        offer_ref="offer:1:1", card_refs=["card:1:1", "card:1:2"],
    )
    queued = QueuedStep(
        batch_id=1,
        shadow_before=sh_closed,
        shadow_after=None,
        step=native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1"),
        shadow_boundary=native.InputReadiness.SELECTION,
    )
    assert not is_already_preview_opened_reward(queued, gui_wrong_offer_open, corr)


def test_long_poll_percent_encodes_spaces_and_handle_cleanup_survives_cancellation(
    tmp_path: Path,
) -> None:
    """Sol P1-3 & P2: %20 encoding for wait_op and shielded OwnedShadowHandle cleanup."""
    from sts2_harness.headless import OwnedHeadlessInstance
    from sts2_harness.shadow_spawner import OwnedShadowHandle

    async def scenario() -> None:
        raw_urls: list[str] = []
        obs = _make_run_obs(instance_id="g1", run_id="r1", node_id="n1")

        def handler(request: httpx.Request) -> httpx.Response:
            raw_urls.append(str(request.url))
            return httpx.Response(
                200,
                content=native.Status(
                    presentation=None,
                    location=obs.location,
                    control_intent=native.ControlIntent.RUNNING,
                    input_readiness=native.InputReadiness.READY,
                    receipt=None,
                ).to_json(),
            )

        async with ModClient("http://mod.test", transport=httpx.MockTransport(handler)) as client:
            await client.status(wait_op="op with space", timeout_ms=500)
        assert raw_urls == ["http://mod.test/status?wait_op=op%20with%20space&timeout_ms=500"]

        # OwnedShadowHandle.aclose() still closes instance and removes dir if cancelled mid-close.
        cleanup_dir = tmp_path / "worker-dir"
        cleanup_dir.mkdir()
        (cleanup_dir / "file.txt").write_text("x")
        instance_closed = False

        class _SlowCancelClient(ModClient):
            async def __aexit__(
                self, exc_type: object, exc_value: object, traceback: object
            ) -> None:
                await asyncio.sleep(0.05)

        class _FakeInstance:
            opening = obs

            async def aclose(self) -> None:
                nonlocal instance_closed
                instance_closed = True

        slow_client = _SlowCancelClient("http://shadow.test")
        live = LiveGame(slow_client, namespace="sh", game_instance_id="g1", run_id="r1")
        handle = OwnedShadowHandle(
            cast(OwnedHeadlessInstance, _FakeInstance()),
            slow_client,
            live,
            cleanup_directory=cleanup_dir,
        )
        close_task = asyncio.create_task(handle.aclose())
        await asyncio.sleep(0.01)
        close_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await close_task
        assert instance_closed is True
        assert not cleanup_dir.exists()

    asyncio.run(scenario())


def test_post_step_mismatch_and_shadow_crash_fallback_preserve_live_gui() -> None:
    """Sol P1-5 & Neon P1-4: Post-step check catches silent drift; Shadow crash falls back."""

    async def scenario() -> None:
        # Part A: Both Shadow and GUI return READY, but post-step HP diverges -> caught immediately!
        sh1 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n1", seq=1, floor=0, hp=70)
        sh2 = _make_run_obs(instance_id="sh", run_id="rs", node_id="n2", seq=2, floor=1, hp=70)
        gui1 = _make_run_obs(instance_id="gui", run_id="rg", node_id="n1", seq=1, floor=0, hp=70)
        gui2_drift = _make_run_obs(
            instance_id="gui", run_id="rg", node_id="n2", seq=2, floor=1, hp=60
        )

        gui_server = _FakeModServer(
            [gui1, gui2_drift],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )
        sh_server = _FakeModServer([sh1, sh2])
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
                for _ in range(40):
                    if game.diverged_reason is not None:
                        break
                    await asyncio.sleep(0.02)
                assert game.diverged_reason == "state.player.hp"
            finally:
                await game.aclose()

        # Part B: Shadow crashes with connection error during settle -> falls back to DIRECT_GUI!
        gui_server_b = _FakeModServer(
            [gui1],
            bootstrap=_make_bootstrap(instance_id="gui", run_id="rg", act=1, floor=0),
        )

        async def crashing_shadow(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/action":
                raise httpx.ConnectError("shadow died", request=request)
            return await sh_server.handle(request)

        sh_server.index = 0
        crash_client = ModClient(
            "http://shadow.test", transport=httpx.MockTransport(crashing_shadow)
        )
        crash_live = LiveGame(
            crash_client, namespace="sh-crash", game_instance_id="sh", run_id="rs"
        )

        class _CrashHandle:
            live = crash_live
            client = crash_client
            opening = sh1
            closed = False

            async def aclose(self) -> None:
                self.closed = True
                await crash_client.__aexit__(None, None, None)

        crash_handle = _CrashHandle()
        spawner_b = _FakeSpawner(new_run_handles=[cast(_FakeShadowHandle, crash_handle)])
        async with ModClient(
            "http://gui.test", transport=httpx.MockTransport(gui_server_b.handle)
        ) as gui_client:
            gui_live = LiveGame(gui_client, namespace="gui", game_instance_id="gui", run_id="rg")
            game = ShadowAheadGame(
                gui_client, gui_live, spawner_b, gui_instance_id="gui", gui_run_id="rg"
            )
            try:
                assert unwrap(await game.admit()).allowed
                r1 = native.RouteKey(
                    game_instance_id="gui",
                    run_id="rg",
                    node_id="n1",
                    owner=native.DecisionOwner.RUN,
                )
                settled = unwrap(
                    await game.settle(
                        r1, native.Interact(kind=native.StepKind.INTERACT, action="interaction:1:1")
                    )
                )
                assert isinstance(settled.receipt, native.ReceiptRejected)
                assert game.mode is MirrorMode.DIRECT_GUI
                assert crash_handle.closed
            finally:
                await game.aclose()

    asyncio.run(scenario())
