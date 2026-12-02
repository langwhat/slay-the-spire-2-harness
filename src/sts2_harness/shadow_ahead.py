"""Shadow-Ahead GameIO seam: headless instant worker + foreground native-speed GUI mirror."""

import asyncio
import json
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from sts2_harness.client import ClientUnavailable, DisplayResult, ModClient
from sts2_harness.client import models as native
from sts2_harness.deck import card_rewards
from sts2_harness.diagnostics import Diagnostics, Event, EventKind
from sts2_harness.game import (
    Admitted,
    CardRewardClosed,
    CardRewardOpened,
    Cataloged,
    GameFailure,
    GameLifetimeEnded,
    GameReadError,
    GameReply,
    Inspected,
    IOFailure,
    LifetimeEnded,
    LiveGame,
    Observed,
    Presented,
    ReadFailure,
    Resumed,
    SessionStopped,
    Settlement,
)
from sts2_harness.mirror_correspondence import (
    CorrespondenceMatch,
    MirrorCorrespondence,
    canonical_digest,
    is_transient_mismatch,
    translate_step,
)
from sts2_harness.results import Reason


class MirrorMode(StrEnum):
    DIRECT_GUI = "direct_gui"
    SHADOW_AHEAD = "shadow_ahead"


class LookaheadPolicy(StrEnum):
    OVERLAP_1 = "overlap_1"
    BUFFER_1 = "buffer_1"


@dataclass(frozen=True, slots=True)
class QueuedDisplay:
    text: str


@dataclass(frozen=True, slots=True)
class QueuedPresentation:
    shadow_before: native.Observation
    edges: tuple[native.PresentationEdge, ...]
    displays_before: tuple[QueuedDisplay, ...] = ()


@dataclass(frozen=True, slots=True)
class QueuedStep:
    batch_id: int
    shadow_before: native.Observation
    step: native.NativeStep
    shadow_boundary: native.InputReadiness
    displays_before: tuple[QueuedDisplay, ...] = ()


type MirrorItem = QueuedStep | QueuedPresentation


class ShadowHandle(Protocol):
    @property
    def live(self) -> LiveGame: ...

    @property
    def client(self) -> ModClient: ...

    @property
    def opening(self) -> native.Observation: ...

    async def aclose(self) -> None: ...


class ShadowSpawner(Protocol):
    async def spawn_new_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None: ...

    async def spawn_continue_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None: ...


def _synthetic_presented_ok(
    route: native.RouteKey, edges: tuple[native.PresentationEdge, ...], number: int
) -> GameReply[Presented]:
    operation_id = f"shadow-present:{number}"
    request = native.PresentRequest(operation_id=operation_id, expected_route=route, edges=edges)
    receipt = native.PresentationCompleted(
        operation_id=operation_id,
        status=native.ResultStatus.COMPLETED,
        drawing=native.PresentationDrawing.SHOWN,
        restoration=native.PresentationRestoration.RESTORED,
        gate=native.PresentationGate.OPEN,
    )
    return GameReply[Presented](outcome=Presented(request=request, receipt=receipt))


def _rejected_route_changed(
    route: native.RouteKey, step: native.NativeStep, number: int
) -> GameReply[Settlement]:
    operation_id = f"shadow-rejected:{number}"
    request = native.StepRequest(operation_id=operation_id, expected_route=route, step=step)
    receipt = native.ReceiptRejected(
        operation_id=operation_id,
        status=native.ResultStatus.REJECTED,
        error=native.RouteChanged(
            code=native.ErrorCode.ROUTE_CHANGED,
            message="Foreground GUI state changed before step admission; re-read GUI state.",
            actual_location=native.Location(
                game_instance_id=route.game_instance_id,
                run_id=route.run_id,
                node_id=route.node_id,
                owner=route.owner,
            ),
        ),
    )
    return GameReply[Settlement](outcome=Settlement(request=request, receipt=receipt))


def _is_already_preview_opened_reward(
    item: QueuedStep, gui_obs: native.Observation, corr: MirrorCorrespondence
) -> bool:
    """Return True if GUI already preview-opened the exact card reward this Interact opens."""
    if not isinstance(item.step, native.Interact):
        return False
    shadow_state = item.shadow_before.state
    gui_state = gui_obs.state
    if (
        not isinstance(shadow_state, native.RunState)
        or shadow_state.selection is not None
        or not isinstance(gui_state, native.RunState)
        or gui_state.selection is None
    ):
        return False
    shadow_offers, _ = card_rewards(item.shadow_before)
    opening_offer = next(
        (offer for offer in shadow_offers if item.step.action in offer.actions),
        None,
    )
    if opening_offer is None:
        return False
    _, gui_active = card_rewards(gui_obs)
    if gui_active is None:
        return False
    mapped_offer = corr.translate_ref(opening_offer.ref)
    if mapped_offer is not None and gui_active.ref == mapped_offer:
        return True
    shadow_cards = tuple(
        entry.definition_id
        for ref in opening_offer.contents
        if isinstance((entry := item.shadow_before.objects.get(ref)), native.CardEntry)
    )
    gui_cards = tuple(
        entry.definition_id
        for ref in gui_active.contents
        if isinstance((entry := gui_obs.objects.get(ref)), native.CardEntry)
    )
    return bool(shadow_cards) and shadow_cards == gui_cards


class ShadowAheadGame:
    """GameIO seam composing a Shadow Headless Instant worker and Foreground GUI mirror."""

    def __init__(
        self,
        gui_client: ModClient,
        gui_live: LiveGame,
        shadow_spawner: ShadowSpawner,
        *,
        gui_instance_id: str,
        gui_run_id: str,
        policy: LookaheadPolicy = LookaheadPolicy.OVERLAP_1,
        diagnostics: Diagnostics | None = None,
        output_directory: Path | None = None,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
        stop_requested: Callable[[], bool] | None = None,
        transient_settle_seconds: float = 0.35,
    ) -> None:
        self._gui_client = gui_client
        self._gui = gui_live
        self._spawner = shadow_spawner
        self._gui_instance_id = gui_instance_id
        self._gui_run_id = gui_run_id
        self._policy = policy
        self._diagnostics = diagnostics
        self._output_directory = output_directory
        self._wait = wait
        self._stop_requested = stop_requested
        self._transient_settle_seconds = transient_settle_seconds

        self._mode: MirrorMode = MirrorMode.DIRECT_GUI
        self._shadow: ShadowHandle | None = None
        self._corr: MirrorCorrespondence | None = None
        self._bootstrap_supported: bool = True
        self._attempted_frontiers: set[str] = set()
        self._allow_unloaded_room_once: bool = False

        self._shadow_to_virtual_node: dict[str, str] = {}
        self._virtual_to_shadow_node: dict[str, str] = {}
        self._last_gui_location: native.Location | None = None

        self._pending_items: deque[MirrorItem] = deque()
        self._active_item: MirrorItem | None = None
        self._queue_nonempty = asyncio.Event()
        self._gui_idle = asyncio.Event()
        self._gui_idle.set()
        self._mirror_state_changed = asyncio.Event()
        self._mirror_task: asyncio.Task[None] | None = None

        self._pending_displays: list[QueuedDisplay] = []
        self._active_batch_id: int = 0
        self._gui_completed_batch_id: int = 0
        self._settled_in_current_batch: bool = False
        self._batch_gate_pending: bool = False
        self._last_settled_step: native.NativeStep | None = None

        self._synthetic_counter: int = 0
        self._divergence_counter: int = 0
        self._diverged_reason: str | None = None
        self._gui_lifetime_ended: native.Location | None = None
        self._gui_paused_in_mirror: bool = False

    @property
    def mode(self) -> MirrorMode:
        return self._mode

    @property
    def policy(self) -> LookaheadPolicy:
        return self._policy

    @property
    def diverged_reason(self) -> str | None:
        return self._diverged_reason

    @property
    def gui_idle(self) -> bool:
        return self._gui_idle.is_set()

    @property
    def card_reward_preview_enabled(self) -> bool:
        return self._gui.card_reward_preview_enabled

    def pending_card_reward_open(self) -> tuple[native.RouteKey, str] | None:
        if self._mode is MirrorMode.DIRECT_GUI:
            return self._gui.pending_card_reward_open()
        return None

    def start_open_card_reward(self, route: native.RouteKey, offer: str) -> None:
        if self._mode is MirrorMode.DIRECT_GUI:
            self._gui.start_open_card_reward(route, offer)
            return
        if not self._gui.card_reward_preview_enabled or not self._gui_idle.is_set():
            return
        translated = self._translate_preview_target(route, offer)
        if translated is not None:
            gui_route, gui_offer = translated
            self._gui.start_open_card_reward(gui_route, gui_offer)

    async def cancel_open_card_reward(self) -> None:
        await self._gui.cancel_open_card_reward()

    async def open_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardOpened]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.open_card_reward(route, offer)
        if not self._gui.card_reward_preview_enabled or not self._gui_idle.is_set():
            return GameReply[CardRewardOpened](
                outcome=CardRewardOpened(
                    result=native.RewardOpenReply(status=native.RewardOpenStatus.SKIPPED)
                )
            )
        translated = self._translate_preview_target(route, offer)
        if translated is None:
            return GameReply[CardRewardOpened](
                outcome=CardRewardOpened(
                    result=native.RewardOpenReply(status=native.RewardOpenStatus.SKIPPED)
                )
            )
        gui_route, gui_offer = translated
        return await self._gui.open_card_reward(gui_route, gui_offer)

    async def close_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardClosed]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.close_card_reward(route, offer)
        if not self._gui.card_reward_preview_enabled or not self._gui_idle.is_set():
            return GameReply[CardRewardClosed](
                outcome=CardRewardClosed(
                    result=native.RewardCloseReply(status=native.RewardCloseStatus.SKIPPED)
                )
            )
        translated = self._translate_preview_target(route, offer)
        if translated is None:
            return GameReply[CardRewardClosed](
                outcome=CardRewardClosed(
                    result=native.RewardCloseReply(status=native.RewardCloseStatus.SKIPPED)
                )
            )
        gui_route, gui_offer = translated
        return await self._gui.close_card_reward(gui_route, gui_offer)

    async def display_for_viewer(self, reason: str) -> DisplayResult:
        """SessionDependencies.display hook; delays display until GUI plays the step."""
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui_client.display(reason)
        self._pending_displays.append(QueuedDisplay(reason))
        return native.DisplayReply(status=native.DisplayStatus.SHOWN)

    async def present(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> GameReply[Presented]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.present(route, edges)
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)
            return await self._gui.present(route, edges)
        assert self._shadow is not None
        shadow_obs_reply = await self._shadow.live.observe()
        if not isinstance(shadow_obs_reply.outcome, Observed):
            await self._fallback_to_direct_gui("shadow_observe_failed_before_present")
            return await self._gui.present(route, edges)
        displays = tuple(self._pending_displays)
        self._pending_displays.clear()
        self._enqueue_mirror_item(
            QueuedPresentation(
                shadow_before=shadow_obs_reply.outcome.observation,
                edges=edges,
                displays_before=displays,
            )
        )
        self._synthetic_counter += 1
        return _synthetic_presented_ok(route, edges, self._synthetic_counter)

    async def admit(self) -> GameReply[Admitted]:
        if self._gui_lifetime_ended is not None:
            loc = self._gui_lifetime_ended
            await self._close_shadow()
            return GameReply[Admitted](outcome=LifetimeEnded(location=loc))
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)

        gui_status = await self._read_gui_status()
        if isinstance(gui_status, GameReply):
            return gui_status

        if gui_status.location.run_id is None or not self._same_gui_run(gui_status.location):
            await self._close_shadow()
            return await self._gui.admit()

        if gui_status.input_readiness is native.InputReadiness.TERMINAL:
            await self._close_shadow()
            return await self._gui.admit()

        if gui_status.control_intent is native.ControlIntent.PAUSED:
            return await self._handle_gui_pause_during_admit()

        if self._mode is MirrorMode.DIRECT_GUI:
            await self._try_attach_shadow_at_boundary(gui_status)

        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.admit()

        if self._policy is LookaheadPolicy.BUFFER_1:
            while self._inflight_batch_count() >= 2:
                await self._wait_mirror_progress()
                if self._diverged_reason is not None:
                    await self._fallback_to_direct_gui(self._diverged_reason)
                    return await self._gui.admit()
                if self._gui_lifetime_ended is not None:
                    loc = self._gui_lifetime_ended
                    await self._close_shadow()
                    return GameReply[Admitted](outcome=LifetimeEnded(location=loc))
                if self._gui_paused_in_mirror:
                    return await self._handle_gui_pause_during_admit()

        assert self._shadow is not None
        reply = await self._shadow.live.admit()
        if not isinstance(reply.outcome, Admitted):
            await self._fallback_to_direct_gui("shadow_admit_failed")
            return await self._gui.admit()

        if reply.outcome.allowed and reply.observations:
            latest = reply.observations[-1]
            if self._settled_in_current_batch:
                intra_reward_select = (
                    isinstance(self._last_settled_step, native.Interact)
                    and isinstance(latest.state, native.RunState)
                    and latest.state.selection is not None
                )
                if not intra_reward_select:
                    self._batch_gate_pending = True
                    self._settled_in_current_batch = False

        return self._virtualize_admitted(reply)

    async def observe(self) -> GameReply[Observed]:
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.observe()
        assert self._shadow is not None
        reply = await self._shadow.live.observe()
        if not isinstance(reply.outcome, Observed):
            await self._fallback_to_direct_gui("shadow_observe_failed")
            return await self._gui.observe()
        return self._virtualize_observed(reply)

    async def inspect(self, query: native.InspectQuery) -> GameReply[Inspected]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.inspect(query)
        assert self._shadow is not None
        reply = await self._shadow.live.inspect(query)
        return self._virtualize_inspected(reply)

    async def catalog(self, request: native.CatalogRequest) -> GameReply[Cataloged]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.catalog(request)
        assert self._shadow is not None
        return await self._shadow.live.catalog(request)

    async def settle(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> GameReply[Settlement]:
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)
            self._synthetic_counter += 1
            return _rejected_route_changed(route, step, self._synthetic_counter)
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.settle(route, step)

        if self._batch_gate_pending:
            if self._policy is LookaheadPolicy.OVERLAP_1:
                await self._wait_gui_idle_or_pause_or_diverge()
            else:
                while self._inflight_batch_count() >= 2:
                    await self._wait_mirror_progress()
                    if (
                        self._diverged_reason is not None
                        or self._gui_lifetime_ended is not None
                        or self._gui_paused_in_mirror
                    ):
                        break
            if self._gui_lifetime_ended is not None:
                loc = self._gui_lifetime_ended
                await self._close_shadow()
                return GameReply[Settlement](outcome=LifetimeEnded(location=loc))
            if self._diverged_reason is not None:
                await self._fallback_to_direct_gui(self._diverged_reason)
                self._synthetic_counter += 1
                return _rejected_route_changed(route, step, self._synthetic_counter)
            if self._gui_paused_in_mirror:
                resumed = await self._wait_pause_resume_and_reconcile()
                if not resumed or self.mode is MirrorMode.DIRECT_GUI:
                    self._synthetic_counter += 1
                    return _rejected_route_changed(route, step, self._synthetic_counter)
                # After clean resume without manual changes, ensure GUI finishes prior batch.
                if self._policy is LookaheadPolicy.OVERLAP_1:
                    await self._wait_gui_idle_or_pause_or_diverge()
                    if self._diverged_reason is not None:
                        await self._fallback_to_direct_gui(self._diverged_reason)
                        self._synthetic_counter += 1
                        return _rejected_route_changed(route, step, self._synthetic_counter)
            self._active_batch_id += 1
            self._batch_gate_pending = False

        assert self._shadow is not None
        shadow_route = self._to_shadow_route(route)
        if shadow_route is None:
            self._synthetic_counter += 1
            return _rejected_route_changed(route, step, self._synthetic_counter)

        before_reply = await self._shadow.live.observe()
        if not isinstance(before_reply.outcome, Observed):
            await self._fallback_to_direct_gui("shadow_observe_failed_before_settle")
            self._synthetic_counter += 1
            return _rejected_route_changed(route, step, self._synthetic_counter)
        shadow_before = before_reply.outcome.observation

        reply = await self._shadow.live.settle(shadow_route, step)
        if isinstance(reply.outcome, Settlement) and isinstance(
            reply.outcome.receipt, native.ReceiptCompleted
        ):
            self._settled_in_current_batch = True
            self._last_settled_step = step
            displays = tuple(self._pending_displays)
            self._pending_displays.clear()
            batch_id = self._active_batch_id if self._active_batch_id > 0 else 1
            if self._active_batch_id == 0:
                self._active_batch_id = 1
            self._enqueue_mirror_item(
                QueuedStep(
                    batch_id=batch_id,
                    shadow_before=shadow_before,
                    step=step,
                    shadow_boundary=reply.outcome.receipt.boundary,
                    displays_before=displays,
                )
            )
            if reply.outcome.receipt.boundary is native.InputReadiness.TERMINAL:
                await self._drain_gui_until_terminal()
                await self._close_shadow()
        return self._virtualize_settlement(reply)

    async def pause_until_resumed(self, reason: Reason | None) -> GameReply[Resumed]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.pause_until_resumed(reason)
        reply = await self._gui.pause_until_resumed(reason)
        if not isinstance(reply.outcome, Resumed):
            await self._close_shadow()
            return reply
        gui_obs = reply.outcome.observation
        if await self._reconcile_after_gui_resume(gui_obs):
            assert self._shadow is not None
            shadow_obs = await self._shadow.live.observe()
            if isinstance(shadow_obs.outcome, Observed):
                virtualized = self._virtualize_observation(shadow_obs.outcome.observation)
                return GameReply[Resumed](
                    outcome=Resumed(observation=virtualized),
                    observations=(virtualized,),
                )
        await self._fallback_to_direct_gui("manual_change_during_pause")
        return reply

    async def aclose(self) -> None:
        await self._close_shadow()

    # ---- Bootstrap & Attachment ----

    async def _try_attach_shadow_at_boundary(self, gui_status: native.Status) -> None:
        if (
            not self._bootstrap_supported
            or gui_status.control_intent is not native.ControlIntent.RUNNING
            or gui_status.input_readiness is not native.InputReadiness.READY
        ):
            return
        try:
            bootstrap_reply = await self._gui_client.run_bootstrap()
        except ClientUnavailable:
            return
        if isinstance(bootstrap_reply, (native.InvalidRequestReply, native.TechnicalError)):
            self._bootstrap_supported = False
            return
        if not isinstance(bootstrap_reply, native.RunBootstrapCompleted):
            return
        bootstrap = bootstrap_reply.bootstrap
        if (
            bootstrap.game_mode != "standard"
            or bootstrap.is_custom_game
            or bootstrap.game_instance_id != self._gui_instance_id
            or bootstrap.run_id != self._gui_run_id
        ):
            return

        obs_reply = await self._gui.observe()
        if not isinstance(obs_reply.outcome, Observed):
            return
        gui_obs = obs_reply.outcome.observation
        if (
            not isinstance(gui_obs.state, native.RunState)
            or gui_obs.input_readiness is not native.InputReadiness.READY
        ):
            return

        # Mode A: Floor 0 new standard run (seed + read-only profile copy, no current_run.save).
        if (
            bootstrap.act == 1
            and bootstrap.floor == 0
            and "floor0" not in self._attempted_frontiers
        ):
            self._attempted_frontiers.add("floor0")
            handle = await self._spawner.spawn_new_run(bootstrap)
            if handle is not None:
                await self._activate_shadow_if_matched(
                    handle, gui_obs, allow_unloaded_room=False, mode_label="floor0"
                )
            return

        # Mode B: Map Frontier read-only current_run.save continue (mid-run attach or resync).
        if (
            gui_obs.state.screen is native.RunScreen.MAP
            and bootstrap.save_idle
            and bootstrap.action_queue_empty
            and bootstrap.has_run_save
            and bootstrap.profile_files.current_run_save_path is not None
        ):
            frontier_key = f"map:{bootstrap.act}:{bootstrap.floor}:{gui_obs.location.node_id}"
            if frontier_key in self._attempted_frontiers:
                return
            self._attempted_frontiers.add(frontier_key)
            handle = await self._spawner.spawn_continue_run(bootstrap)
            if handle is not None:
                await self._activate_shadow_if_matched(
                    handle, gui_obs, allow_unloaded_room=True, mode_label="map_frontier"
                )

    async def _activate_shadow_if_matched(
        self,
        handle: ShadowHandle,
        gui_obs: native.Observation,
        *,
        allow_unloaded_room: bool,
        mode_label: str,
    ) -> bool:
        corr = MirrorCorrespondence()
        match = corr.compare(
            handle.opening, gui_obs, allow_unloaded_room=allow_unloaded_room, commit=True
        )
        if not match.matched:
            self._record_divergence_artifact(
                f"bootstrap_{mode_label}:{match.field_path}", handle.opening, gui_obs
            )
            await handle.aclose()
            if self._diagnostics is not None:
                self._diagnostics.emit(
                    Event(
                        event=EventKind.SHADOW_FALLBACK,
                        result=f"bootstrap_mismatch:{mode_label}",
                        error=match.field_path,
                    )
                )
            return False

        self._shadow = handle
        self._corr = corr
        self._mode = MirrorMode.SHADOW_AHEAD
        self._diverged_reason = None
        self._gui_lifetime_ended = None
        self._gui_paused_in_mirror = False
        self._allow_unloaded_room_once = match.allowed_unloaded_room
        self._pending_items.clear()
        self._active_item = None
        self._pending_displays.clear()
        self._active_batch_id = 0
        self._gui_completed_batch_id = 0
        self._settled_in_current_batch = False
        self._batch_gate_pending = False
        self._last_settled_step = None
        self._queue_nonempty.clear()
        self._gui_idle.set()
        self._mirror_state_changed.clear()
        self._shadow_to_virtual_node.clear()
        self._virtual_to_shadow_node.clear()
        self._last_gui_location = gui_obs.location

        if handle.opening.location.node_id is not None and gui_obs.location.node_id is not None:
            self._shadow_to_virtual_node[handle.opening.location.node_id] = gui_obs.location.node_id
            self._virtual_to_shadow_node[gui_obs.location.node_id] = handle.opening.location.node_id

        self._mirror_task = asyncio.create_task(self._mirror_loop())
        if self._diagnostics is not None:
            self._diagnostics.emit(
                Event(event=EventKind.SHADOW_ATTACHED, result=mode_label)
            )
        return True

    # ---- Background Foreground GUI Mirror Runner ----

    def _enqueue_mirror_item(self, item: MirrorItem) -> None:
        self._gui_idle.clear()
        self._pending_items.append(item)
        self._queue_nonempty.set()
        self._notify_mirror_state()

    def _notify_mirror_state(self) -> None:
        self._mirror_state_changed.set()
        self._mirror_state_changed.clear()

    def _inflight_batch_count(self) -> int:
        batches: set[int] = set()
        if isinstance(self._active_item, QueuedStep):
            batches.add(self._active_item.batch_id)
        for item in self._pending_items:
            if isinstance(item, QueuedStep):
                batches.add(item.batch_id)
        return len(batches)

    async def _mirror_loop(self) -> None:
        try:
            while True:
                if not self._pending_items:
                    self._active_item = None
                    self._gui_idle.set()
                    self._notify_mirror_state()
                    await self._queue_nonempty.wait()
                    self._queue_nonempty.clear()
                    continue

                item = self._pending_items[0]
                ready_obs = await self._wait_gui_ready_for_mirror(item)
                if ready_obs is None:
                    return

                # Pop only once GUI is confirmed RUNNING and ready to accept the step.
                self._pending_items.popleft()
                self._active_item = item
                self._gui_idle.clear()
                self._notify_mirror_state()

                if isinstance(item, QueuedPresentation):
                    await self._execute_mirrored_presentation(item, ready_obs)
                else:
                    requeue = await self._execute_mirrored_step(item, ready_obs)
                    if requeue:
                        self._pending_items.appendleft(item)
                        self._active_item = None
                        self._notify_mirror_state()
                        continue
                    if self._diverged_reason is not None or self._gui_lifetime_ended is not None:
                        self._active_item = None
                        self._gui_idle.set()
                        self._notify_mirror_state()
                        return
                    if not any(
                        isinstance(queued, QueuedStep) and queued.batch_id == item.batch_id
                        for queued in self._pending_items
                    ):
                        self._gui_completed_batch_id = max(
                            self._gui_completed_batch_id, item.batch_id
                        )
                self._active_item = None
                if not self._pending_items:
                    self._gui_idle.set()
                self._notify_mirror_state()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._trigger_divergence(f"mirror_error:{type(error).__name__}", None, None)

    async def _wait_gui_ready_for_mirror(self, item: MirrorItem) -> native.Observation | None:
        while True:
            if self._stop_requested is not None and self._stop_requested():
                return None
            if self._diverged_reason is not None or self._gui_lifetime_ended is not None:
                return None
            try:
                status = await self._gui_client.status(wait_ready_after=-1, timeout_ms=500)
                if isinstance(status, native.InvalidRequestReply):
                    status = await self._gui_client.status()
            except ClientUnavailable:
                self._trigger_divergence("gui_status_unavailable", item, None)
                return None
            if not isinstance(status, native.Status):
                self._trigger_divergence("gui_status_error", item, None)
                return None
            if status.location.run_id is None or not self._same_gui_run(status.location):
                self._gui_lifetime_ended = status.location
                self._gui_idle.set()
                self._notify_mirror_state()
                return None
            if status.input_readiness is native.InputReadiness.TERMINAL:
                self._gui_lifetime_ended = status.location
                self._gui_idle.set()
                self._notify_mirror_state()
                return None
            if status.control_intent is native.ControlIntent.PAUSED:
                self._gui_paused_in_mirror = True
                self._notify_mirror_state()
                await self._wait(0.1)
                continue
            if self._gui_paused_in_mirror:
                self._gui_paused_in_mirror = False
                self._notify_mirror_state()
            if status.input_readiness not in (
                native.InputReadiness.READY,
                native.InputReadiness.SELECTION,
            ):
                await self._wait(0.05)
                continue
            try:
                state_reply = await self._gui_client.state()
            except ClientUnavailable:
                self._trigger_divergence("gui_state_unavailable", item, None)
                return None
            if isinstance(state_reply, native.ReadError) and (
                state_reply.error.code is native.ErrorCode.NO_RUN
            ):
                self._gui_lifetime_ended = None
                self._gui_idle.set()
                self._notify_mirror_state()
                return None
            if not isinstance(state_reply, native.StateCompleted):
                await self._wait(0.05)
                continue
            obs = state_reply.observation
            if obs.input_readiness not in (
                native.InputReadiness.READY,
                native.InputReadiness.SELECTION,
            ):
                await self._wait(0.05)
                continue
            self._last_gui_location = obs.location
            return obs

    async def _execute_mirrored_presentation(
        self, item: QueuedPresentation, gui_obs: native.Observation
    ) -> None:
        for cue in item.displays_before:
            with suppress(ClientUnavailable):
                await self._gui_client.display(cue.text)
        loc = gui_obs.location
        if (
            loc.run_id is None
            or loc.node_id is None
            or loc.owner is not native.DecisionOwner.RUN
            or not isinstance(gui_obs.state, native.RunState)
        ):
            return
        gui_route = native.RouteKey(
            game_instance_id=loc.game_instance_id,
            run_id=loc.run_id,
            node_id=loc.node_id,
            owner=loc.owner,
        )
        with suppress(ClientUnavailable, GameReadError, GameLifetimeEnded, SessionStopped):
            await self._gui.present(gui_route, item.edges)

    async def _execute_mirrored_step(
        self, item: QueuedStep, gui_obs: native.Observation
    ) -> bool:
        """Execute one mirrored step on GUI. Returns True if step must be re-queued after Pause."""
        assert self._corr is not None
        if _is_already_preview_opened_reward(item, gui_obs, self._corr):
            for cue in item.displays_before:
                with suppress(ClientUnavailable):
                    await self._gui_client.display(cue.text)
            return False

        allow_unloaded = self._allow_unloaded_room_once
        match, current_gui_obs = await self._match_with_transient_settle(
            item, gui_obs, allow_unloaded_room=allow_unloaded
        )
        if not match.matched:
            self._trigger_divergence(match.field_path or "state_mismatch", item, current_gui_obs)
            return False
        self._allow_unloaded_room_once = False

        for cue in item.displays_before:
            with suppress(ClientUnavailable):
                await self._gui_client.display(cue.text)

        gui_step = translate_step(item.step, match.ref_map)
        if gui_step is None:
            self._trigger_divergence("step.ref_translation_failed", item, current_gui_obs)
            return False
        loc = current_gui_obs.location
        if loc.run_id is None or loc.node_id is None or loc.owner is None:
            self._trigger_divergence("gui.location_incomplete", item, current_gui_obs)
            return False
        gui_route = native.RouteKey(
            game_instance_id=loc.game_instance_id,
            run_id=loc.run_id,
            node_id=loc.node_id,
            owner=loc.owner,
        )

        reply = await self._gui.settle(gui_route, gui_step)
        if isinstance(reply.outcome, LifetimeEnded):
            self._gui_lifetime_ended = reply.outcome.location
            return False
        if not isinstance(reply.outcome, Settlement):
            self._trigger_divergence(
                f"gui_settle_failure:{reply.outcome.kind}", item, current_gui_obs
            )
            return False

        receipt = reply.outcome.receipt
        if (
            isinstance(receipt, native.ReceiptRejected)
            and receipt.error.code is native.ErrorCode.ACTION_UNAVAILABLE
        ):
            # If user paused right as the step was sent, re-queue cleanly instead of diverging!
            with suppress(ClientUnavailable):
                post_status = await self._gui_client.status()
                if (
                    isinstance(post_status, native.Status)
                    and post_status.control_intent is native.ControlIntent.PAUSED
                ):
                    self._gui_paused_in_mirror = True
                    return True

        if (
            not isinstance(receipt, native.ReceiptCompleted)
            or receipt.boundary is not item.shadow_boundary
        ):
            self._trigger_divergence("receipt.boundary", item, current_gui_obs)
            return False

        return False

    async def _match_with_transient_settle(
        self,
        item: QueuedStep,
        gui_obs: native.Observation,
        *,
        allow_unloaded_room: bool,
    ) -> tuple[CorrespondenceMatch, native.Observation]:
        assert self._corr is not None
        clock = asyncio.get_running_loop().time
        deadline = clock() + self._transient_settle_seconds
        current = gui_obs
        while True:
            match = self._corr.compare(
                item.shadow_before,
                current,
                next_step=item.step,
                allow_unloaded_room=allow_unloaded_room,
                commit=True,
            )
            if match.matched or not is_transient_mismatch(match.field_path) or clock() >= deadline:
                return match, current
            await self._wait(0.05)
            try:
                state_reply = await self._gui_client.state()
            except ClientUnavailable:
                return match, current
            if isinstance(state_reply, native.StateCompleted):
                current = state_reply.observation

    def _trigger_divergence(
        self,
        reason: str,
        item: MirrorItem | None,
        gui_obs: native.Observation | None,
    ) -> None:
        if self._diverged_reason is None:
            self._diverged_reason = reason
            shadow_obs = item.shadow_before if item is not None else None
            self._record_divergence_artifact(reason, shadow_obs, gui_obs)
            if self._diagnostics is not None:
                self._diagnostics.emit(
                    Event(
                        event=EventKind.SHADOW_DIVERGED,
                        error=reason,
                    )
                )
        self._gui_idle.set()
        self._notify_mirror_state()

    def _record_divergence_artifact(
        self,
        reason: str,
        shadow_obs: native.Observation | None,
        gui_obs: native.Observation | None,
    ) -> None:
        if self._output_directory is None:
            return
        self._divergence_counter += 1
        target = self._output_directory / f"shadow-divergence-{self._divergence_counter}.json"
        payload: dict[str, object] = {
            "reason": reason,
            "shadow_digest": canonical_digest(shadow_obs) if shadow_obs is not None else None,
            "gui_digest": canonical_digest(gui_obs) if gui_obs is not None else None,
            "shadow_location": (
                shadow_obs.location.model_dump() if shadow_obs is not None else None
            ),
            "gui_location": gui_obs.location.model_dump() if gui_obs is not None else None,
        }
        with suppress(OSError):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    # ---- Waiting, Pause Reconciliation, Terminal Drain & Fallback ----

    async def _wait_mirror_progress(self) -> None:
        waiter = asyncio.create_task(self._mirror_state_changed.wait())
        try:
            await asyncio.wait_for(waiter, timeout=0.2)
        except TimeoutError:
            pass
        finally:
            if not waiter.done():
                waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await waiter

    async def _wait_gui_idle_or_pause_or_diverge(self) -> None:
        while not self._gui_idle.is_set():
            if self._stop_requested is not None and self._stop_requested():
                raise SessionStopped
            if (
                self._diverged_reason is not None
                or self._gui_lifetime_ended is not None
                or self._gui_paused_in_mirror
            ):
                return
            await self._wait_mirror_progress()

    async def _handle_gui_pause_during_admit(self) -> GameReply[Admitted]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.admit()
        resumed = await self._wait_pause_resume_and_reconcile()
        if not resumed:
            return GameReply[Admitted](outcome=Admitted(allowed=False))
        if self.mode is MirrorMode.DIRECT_GUI:
            return await self._gui.admit()
        assert self._shadow is not None
        return self._virtualize_admitted(await self._shadow.live.admit())

    async def _wait_pause_resume_and_reconcile(self) -> bool:
        while True:
            if self._stop_requested is not None and self._stop_requested():
                raise SessionStopped
            gui_status = await self._read_gui_status()
            if isinstance(gui_status, GameReply):
                await self._fallback_to_direct_gui("gui_status_failed_during_pause")
                return True
            if (
                gui_status.location.run_id is None
                or not self._same_gui_run(gui_status.location)
                or gui_status.input_readiness is native.InputReadiness.TERMINAL
            ):
                await self._fallback_to_direct_gui("gui_ended_during_pause")
                return True
            if gui_status.control_intent is native.ControlIntent.PAUSED:
                await self._wait(0.2)
                continue
            # User clicked Start! Check whether GUI state still matches our expected frontier.
            obs_reply = await self._gui.observe()
            if not isinstance(obs_reply.outcome, Observed):
                await self._fallback_to_direct_gui("gui_observe_failed_after_resume")
                return True
            if await self._reconcile_after_gui_resume(obs_reply.outcome.observation):
                self._gui_paused_in_mirror = False
                self._notify_mirror_state()
                return True
            await self._fallback_to_direct_gui("manual_change_during_pause")
            return True

    async def _reconcile_after_gui_resume(self, gui_obs: native.Observation) -> bool:
        if self._shadow is None or self._corr is None:
            return False
        if self._pending_items:
            expected_shadow = self._pending_items[0].shadow_before
        else:
            shadow_obs_reply = await self._shadow.live.observe()
            if not isinstance(shadow_obs_reply.outcome, Observed):
                return False
            expected_shadow = shadow_obs_reply.outcome.observation
        check = self._corr.compare(
            expected_shadow,
            gui_obs,
            allow_unloaded_room=self._allow_unloaded_room_once,
            commit=False,
        )
        return check.matched

    async def _drain_gui_until_terminal(self) -> None:
        """Wait for Foreground GUI to play every queued step up to and including TERMINAL."""
        while (
            (
                not self._gui_idle.is_set()
                or bool(self._pending_items)
                or self._active_item is not None
            )
            and self._diverged_reason is None
            and self._gui_lifetime_ended is None
        ):
            if self._stop_requested is not None and self._stop_requested():
                break
            await self._wait_mirror_progress()

        # Wait briefly for GUI status to publish InputReadiness.TERMINAL after final step.
        clock = asyncio.get_running_loop().time
        deadline = clock() + 10.0
        while clock() < deadline:
            if self._stop_requested is not None and self._stop_requested():
                break
            try:
                status = await self._gui_client.status(wait_ready_after=-1, timeout_ms=500)
                if isinstance(status, native.InvalidRequestReply):
                    status = await self._gui_client.status()
            except ClientUnavailable:
                break
            if isinstance(status, native.Status) and (
                status.input_readiness is native.InputReadiness.TERMINAL
                or status.location.run_id is None
                or not self._same_gui_run(status.location)
            ):
                break
            await self._wait(0.05)

    async def _fallback_to_direct_gui(self, reason: str) -> None:
        if self._diagnostics is not None and self._mode is MirrorMode.SHADOW_AHEAD:
            self._diagnostics.emit(
                Event(
                    event=EventKind.SHADOW_FALLBACK,
                    result="direct_gui",
                    error=reason,
                )
            )
        await self._close_shadow()

    async def _close_shadow(self) -> None:
        task = self._mirror_task
        self._mirror_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._pending_items.clear()
        self._active_item = None
        self._pending_displays.clear()
        self._queue_nonempty.clear()
        self._gui_idle.set()
        self._diverged_reason = None
        self._gui_paused_in_mirror = False
        self._batch_gate_pending = False
        self._settled_in_current_batch = False
        self._last_settled_step = None
        self._allow_unloaded_room_once = False
        self._corr = None
        self._shadow_to_virtual_node.clear()
        self._virtual_to_shadow_node.clear()
        self._last_gui_location = None
        self._mode = MirrorMode.DIRECT_GUI
        shadow = self._shadow
        self._shadow = None
        if shadow is not None:
            await shadow.aclose()

    # ---- Helpers & Identity Virtualization ----

    async def _read_gui_status(self) -> native.Status | GameReply[Admitted]:
        try:
            result = await self._gui_client.status()
        except ClientUnavailable as error:
            return GameReply[Admitted](outcome=IOFailure(reason=error.reason))
        if not isinstance(result, native.Status):
            return GameReply[Admitted](outcome=ReadFailure(message=result.error.message))
        return result

    def _same_gui_run(self, location: native.Location) -> bool:
        return (
            location.game_instance_id == self._gui_instance_id
            and location.run_id == self._gui_run_id
        )

    def _virtual_node_id(self, shadow_node_id: str | None) -> str | None:
        if shadow_node_id is None:
            return None
        existing = self._shadow_to_virtual_node.get(shadow_node_id)
        if existing is not None:
            return existing
        virtual = f"shadow:{shadow_node_id}"
        self._shadow_to_virtual_node[shadow_node_id] = virtual
        self._virtual_to_shadow_node[virtual] = shadow_node_id
        return virtual

    def _to_shadow_route(self, route: native.RouteKey) -> native.RouteKey | None:
        if self._shadow is None:
            return None
        shadow_node_id = self._virtual_to_shadow_node.get(route.node_id)
        if shadow_node_id is None:
            return None
        opening_loc = self._shadow.opening.location
        if opening_loc.run_id is None:
            return None
        return native.RouteKey(
            game_instance_id=opening_loc.game_instance_id,
            run_id=opening_loc.run_id,
            node_id=shadow_node_id,
            owner=route.owner,
        )

    def _translate_preview_target(
        self, route: native.RouteKey, offer: str
    ) -> tuple[native.RouteKey, str] | None:
        if self._corr is None or self._last_gui_location is None:
            return None
        loc = self._last_gui_location
        if loc.run_id is None or loc.node_id is None or loc.owner is None:
            return None
        if loc.owner is not route.owner:
            return None
        gui_offer = self._corr.translate_ref(offer)
        if gui_offer is None:
            return None
        gui_route = native.RouteKey(
            game_instance_id=loc.game_instance_id,
            run_id=loc.run_id,
            node_id=loc.node_id,
            owner=loc.owner,
        )
        return gui_route, gui_offer

    def _virtualize_location(self, location: native.Location) -> native.Location:
        return native.Location(
            game_instance_id=self._gui_instance_id,
            run_id=self._gui_run_id if location.run_id is not None else None,
            node_id=self._virtual_node_id(location.node_id),
            owner=location.owner,
        )

    def _virtualize_observation(self, observation: native.Observation) -> native.Observation:
        return observation.model_copy(
            update={
                "location": self._virtualize_location(observation.location),
                "stamp": observation.stamp.model_copy(
                    update={"game_instance_id": self._gui_instance_id}
                ),
            }
        )

    def _virtualize_route(self, route: native.RouteKey) -> native.RouteKey:
        node_id = self._virtual_node_id(route.node_id)
        assert node_id is not None
        return native.RouteKey(
            game_instance_id=self._gui_instance_id,
            run_id=self._gui_run_id,
            node_id=node_id,
            owner=route.owner,
        )

    def _virtualize_failure(self, failure: GameFailure) -> GameFailure:
        if isinstance(failure, LifetimeEnded) and failure.location is not None:
            return LifetimeEnded(location=self._virtualize_location(failure.location))
        return failure

    def _virtualize_observations(
        self, observations: tuple[native.Observation, ...]
    ) -> tuple[native.Observation, ...]:
        return tuple(self._virtualize_observation(obs) for obs in observations)

    def _virtualize_admitted(self, reply: GameReply[Admitted]) -> GameReply[Admitted]:
        observations = self._virtualize_observations(reply.observations)
        if isinstance(reply.outcome, Admitted):
            return GameReply[Admitted](outcome=reply.outcome, observations=observations)
        return GameReply[Admitted](
            outcome=self._virtualize_failure(reply.outcome), observations=observations
        )

    def _virtualize_observed(self, reply: GameReply[Observed]) -> GameReply[Observed]:
        observations = self._virtualize_observations(reply.observations)
        if isinstance(reply.outcome, Observed):
            return GameReply[Observed](
                outcome=Observed(
                    observation=self._virtualize_observation(reply.outcome.observation)
                ),
                observations=observations,
            )
        return GameReply[Observed](
            outcome=self._virtualize_failure(reply.outcome), observations=observations
        )

    def _virtualize_inspected(self, reply: GameReply[Inspected]) -> GameReply[Inspected]:
        observations = self._virtualize_observations(reply.observations)
        if isinstance(reply.outcome, Inspected):
            result = reply.outcome.result
            if (
                isinstance(
                    result,
                    (native.InspectCompleted, native.InspectRejected, native.InspectFailed),
                )
                and result.observation is not None
            ):
                result = result.model_copy(
                    update={"observation": self._virtualize_observation(result.observation)}
                )
            return GameReply[Inspected](
                outcome=Inspected(result=result), observations=observations
            )
        return GameReply[Inspected](
            outcome=self._virtualize_failure(reply.outcome), observations=observations
        )

    def _virtualize_settlement(self, reply: GameReply[Settlement]) -> GameReply[Settlement]:
        observations = self._virtualize_observations(reply.observations)
        if isinstance(reply.outcome, Settlement):
            request = reply.outcome.request.model_copy(
                update={
                    "expected_route": self._virtualize_route(reply.outcome.request.expected_route)
                }
            )
            receipt = reply.outcome.receipt
            if isinstance(receipt, native.ReceiptRejected) and isinstance(
                receipt.error, native.RouteChanged
            ):
                receipt = receipt.model_copy(
                    update={
                        "error": receipt.error.model_copy(
                            update={
                                "actual_location": self._virtualize_location(
                                    receipt.error.actual_location
                                )
                            }
                        )
                    }
                )
            return GameReply[Settlement](
                outcome=Settlement(request=request, receipt=receipt),
                observations=observations,
            )
        return GameReply[Settlement](
            outcome=self._virtualize_failure(reply.outcome), observations=observations
        )
