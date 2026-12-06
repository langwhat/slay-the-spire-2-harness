"""Shadow-Ahead GameIO seam: headless instant worker + foreground native-speed GUI mirror."""

import asyncio
import json
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from sts2_harness.client import ClientUnavailable, DisplayResult, ModClient, PilePresentResult
from sts2_harness.client import models as native
from sts2_harness.deck import card_rewards
from sts2_harness.diagnostics import (
    Diagnostics,
    Event,
    EventKind,
    ShadowTiming,
    ShadowTimingPhase,
)
from sts2_harness.execution import wait_after_pile_showcase_unavailable
from sts2_harness.execution.reason_display import ViewerReason
from sts2_harness.game import (
    Admitted,
    CardRewardClosed,
    CardRewardOpened,
    Cataloged,
    GameFailure,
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
    Stopped,
)
from sts2_harness.mirror_correspondence import (
    CorrespondenceMatch,
    MirrorCorrespondence,
    canonical_digest,
    is_fresh_room_entry_run_save,
    is_transient_mismatch,
    translate_step,
)
from sts2_harness.results import Reason

_TERMINAL_DRAIN_TIMEOUT_SECONDS = 15.0
_SHADOW_CRASH_DRAIN_TIMEOUT_SECONDS = 5.0


class MirrorMode(StrEnum):
    DIRECT_GUI = "direct_gui"
    SHADOW_AHEAD = "shadow_ahead"


class LookaheadPolicy(StrEnum):
    OVERLAP_1 = "overlap_1"
    BUFFER_1 = "buffer_1"


class TerminalDrainOutcome(StrEnum):
    CONFIRMED_TERMINAL = "confirmed_terminal"
    DIVERGED = "diverged"
    LIFETIME_CHANGED = "lifetime_changed"
    PAUSED_OR_TIMEOUT = "paused_or_timeout"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class QueuedDisplay:
    text: str


@dataclass(frozen=True, slots=True)
class QueuedPileShowcase:
    pile: native.ShowcasePile
    cards: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QueuedStep:
    batch_id: int
    shadow_before: native.Observation
    shadow_after: native.Observation | None
    step: native.NativeStep
    shadow_boundary: native.InputReadiness
    displays_before: tuple[QueuedDisplay, ...] = ()
    viewer_reasons_before: tuple[ViewerReason, ...] = ()
    pile_showcases_before: tuple[QueuedPileShowcase, ...] = ()
    journal_sequence: int | None = None


@dataclass(frozen=True, slots=True)
class QueuedPresentation:
    shadow_before: native.Observation
    edges: tuple[native.PresentationEdge, ...]
    displays_before: tuple[QueuedDisplay, ...] = ()
    viewer_reasons_before: tuple[ViewerReason, ...] = ()
    journal_sequence: int | None = None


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


@dataclass(slots=True)
class _PendingShadowSpawn:
    task: asyncio.Task[ShadowHandle | None]
    mode_label: str
    allow_unloaded_room: bool
    target_location: native.Location
    target_digest: str
    started_at: float


def _rejected_presentation_route_changed(
    route: native.RouteKey, edges: tuple[native.PresentationEdge, ...], number: int
) -> GameReply[Presented]:
    operation_id = f"shadow-present-rejected:{number}"
    request = native.PresentRequest(operation_id=operation_id, expected_route=route, edges=edges)
    receipt = native.PresentationRejected(
        operation_id=operation_id,
        status=native.ResultStatus.REJECTED,
        error=native.RouteChanged(
            code=native.ErrorCode.ROUTE_CHANGED,
            message="Foreground GUI state changed; re-read GUI state before map presentation.",
            actual_location=native.Location(
                game_instance_id=route.game_instance_id,
                run_id=route.run_id,
                node_id=route.node_id,
                owner=route.owner,
            ),
        ),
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


def is_already_preview_opened_reward(
    item: QueuedStep, gui_obs: native.Observation, corr: MirrorCorrespondence
) -> bool:
    """Return True iff GUI already preview-opened the exact mapped offer matching shadow_after."""
    if not isinstance(item.step, native.Interact) or item.shadow_after is None:
        return False
    shadow_state = item.shadow_before.state
    after_state = item.shadow_after.state
    gui_state = gui_obs.state
    if (
        not isinstance(shadow_state, native.RunState)
        or shadow_state.selection is not None
        or not isinstance(after_state, native.RunState)
        or after_state.selection is None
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
    if mapped_offer is None or gui_active.ref != mapped_offer:
        return False
    return corr.compare(
        item.shadow_after,
        gui_obs,
        next_step=None,
        allow_unloaded_room=False,
        commit=False,
    ).matched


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
        on_divergence: Callable[[str, int | None], None] | None = None,
        on_viewer_reason: Callable[[ViewerReason], None] | None = None,
        sequence_provider: Callable[[], int] | None = None,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
        stop_requested: Callable[[], bool] | None = None,
        transient_settle_seconds: float = 5.0,
        terminal_drain_timeout_seconds: float = _TERMINAL_DRAIN_TIMEOUT_SECONDS,
        attach_wait_seconds: float = 0.05,
        settle_attach_wait_seconds: float = 5.0,
        settle_attach_min_elapsed_seconds: float = 1.0,
    ) -> None:
        self._gui_client = gui_client
        # Foreground DIRECT_GUI LiveGame (may carry Journal audit); never used by _mirror_task.
        self._gui = gui_live
        # Dedicated background mirror LiveGame with audit=None so _mirror_task never touches
        # RecordedGame's active Journal operation or _inflight guard.
        self._mirror_gui = LiveGame(
            gui_client,
            namespace=f"mirror-{uuid4().hex[:12]}",
            game_instance_id=gui_instance_id,
            run_id=gui_run_id,
            wait_for_start=False,
            audit=None,
            wait=wait,
            stop_requested=stop_requested,
            on_status=None,
            present_card_rewards=False,
            event_driven_settle=True,
        )
        self._spawner = shadow_spawner
        self._gui_instance_id = gui_instance_id
        self._gui_run_id = gui_run_id
        self._policy = policy
        self._diagnostics = diagnostics
        self._output_directory = output_directory
        self._on_divergence = on_divergence
        self._on_viewer_reason = on_viewer_reason
        self._sequence_provider = sequence_provider
        self._wait = wait
        self._stop_requested = stop_requested
        self._transient_settle_seconds = transient_settle_seconds
        self._terminal_drain_timeout_seconds = terminal_drain_timeout_seconds
        self._attach_wait_seconds = attach_wait_seconds
        self._settle_attach_wait_seconds = settle_attach_wait_seconds
        self._settle_attach_min_elapsed_seconds = settle_attach_min_elapsed_seconds

        self._mode: MirrorMode = MirrorMode.DIRECT_GUI
        self._shadow: ShadowHandle | None = None
        self._cached_shadow_obs: native.Observation | None = None
        self._corr: MirrorCorrespondence | None = None
        self._pending_spawn: _PendingShadowSpawn | None = None
        self._last_activation_ref_map: dict[str, str] = {}
        self._direct_batch_gui_to_shadow: dict[str, str] | None = None
        self._bootstrap_supported: bool = True
        self._gui_long_poll_supported: bool = True
        self._attempted_frontiers: set[str] = set()
        self._unloaded_room_shadow_node_id: str | None = None
        self._last_admitted_in_shadow: bool = False

        self._shadow_to_virtual_node: dict[str, str] = {}
        self._virtual_to_shadow_node: dict[str, str] = {}
        self._last_gui_location: native.Location | None = None

        self._pending_items: deque[MirrorItem] = deque()
        self._active_item: MirrorItem | None = None
        self._queue_nonempty = asyncio.Event()
        self._gui_idle = asyncio.Event()
        self._gui_idle.set()
        self._active_item_done = asyncio.Event()
        self._active_item_done.set()
        self._mirror_resume_gate = asyncio.Event()
        self._mirror_resume_gate.set()
        self._reconcile_lock = asyncio.Lock()
        self._gui_mutation_lock = asyncio.Lock()
        self._mirror_cond = asyncio.Condition()
        self._mirror_version: int = 0
        self._mirror_task: asyncio.Task[None] | None = None
        self._shadow_preview_key: tuple[native.RouteKey, str] | None = None
        self._shadow_preview_dispatched_key: tuple[native.RouteKey, str] | None = None
        self._shadow_preview_task: asyncio.Task[tuple[native.RouteKey, str] | None] | None = None

        self._pending_displays: list[QueuedDisplay] = []
        self._pending_viewer_reasons: list[ViewerReason] = []
        self._pending_pile_showcases: list[QueuedPileShowcase] = []
        self._drain_depth: int = 0
        self._active_pile_showcase_task: asyncio.Task[PilePresentResult] | None = None
        self._active_batch_id: int = 0
        self._gui_completed_batch_id: int = 0
        self._settled_in_current_batch: bool = False
        self._batch_gate_pending: bool = False
        self._last_settled_step: native.NativeStep | None = None

        self._synthetic_counter: int = 0
        self._divergence_counter: int = 0
        self._diverged_reason: str | None = None
        self._divergence_reported: bool = False
        self._gui_ended: bool = False
        self._gui_ended_location: native.Location | None = None
        self._gui_paused_in_mirror: bool = False
        self._confirmed_terminal_item: QueuedStep | None = None

    @property
    def mode(self) -> MirrorMode:
        return self._mode

    def _is_direct_gui(self) -> bool:
        return self._mode is MirrorMode.DIRECT_GUI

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
        if (
            self._shadow_preview_dispatched_key is not None
            and self._gui.pending_card_reward_open() is not None
        ):
            return self._shadow_preview_dispatched_key
        return None

    def start_open_card_reward(self, route: native.RouteKey, offer: str) -> None:
        if self._mode is MirrorMode.DIRECT_GUI:
            if not self._last_admitted_in_shadow:
                self._gui.start_open_card_reward(route, offer)
            return
        if (
            not self._gui.card_reward_preview_enabled
            or self._diverged_reason is not None
            or self._gui_ended
        ):
            return
        if self._shadow_preview_key == (route, offer) and self._shadow_preview_task is not None:
            return
        if self._shadow_preview_task is not None and not self._shadow_preview_task.done():
            self._shadow_preview_task.cancel()
        task = asyncio.create_task(
            self._prefetch_locked_open_card_reward(route, offer, wait_for_idle=True)
        )
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        self._shadow_preview_key = (route, offer)
        self._shadow_preview_task = task

    async def cancel_open_card_reward(self) -> None:
        await self._cancel_shadow_preview_task()
        await self._gui.cancel_open_card_reward()

    async def _cancel_shadow_preview_task(self) -> None:
        task = self._shadow_preview_task
        self._shadow_preview_task = None
        self._shadow_preview_key = None
        if task is not None:
            if not task.done():
                task.cancel()
            cancellation: asyncio.CancelledError | None = None
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError as error:
                    if not task.done():
                        cancellation = error
                except Exception:
                    break
            await self._gui.cancel_open_card_reward()
            self._shadow_preview_dispatched_key = None
            if cancellation is not None:
                raise cancellation

    async def _wait_until_can_preview(self) -> bool:
        """Wait without holding _gui_mutation_lock until GUI finishes draining pending items."""
        while True:
            if (
                self._mode is not MirrorMode.SHADOW_AHEAD
                or self._diverged_reason is not None
                or self._gui_ended
                or (self._stop_requested is not None and self._stop_requested())
            ):
                return False
            if self._can_preview_on_gui() and self._mirror_resume_gate.is_set():
                return True
            async with self._mirror_cond:
                if (
                    self._mode is not MirrorMode.SHADOW_AHEAD
                    or self._diverged_reason is not None
                    or self._gui_ended
                    or (self._stop_requested is not None and self._stop_requested())
                ):
                    return False
                if self._can_preview_on_gui() and self._mirror_resume_gate.is_set():
                    return True
                observed = self._mirror_version
                with suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._mirror_cond.wait_for(
                            lambda expected=observed: self._mirror_version != expected
                        ),
                        timeout=0.2,
                    )

    async def _prefetch_locked_open_card_reward(
        self,
        route: native.RouteKey,
        offer: str,
        *,
        wait_for_idle: bool = False,
    ) -> tuple[native.RouteKey, str] | None:
        if wait_for_idle and not await self._wait_until_can_preview():
            return None
        async with self._gui_mutation_lock:
            if not self._can_preview_on_gui() or not self._mirror_resume_gate.is_set():
                return None
            translated = await self._resolve_preview_target(route, offer)
            if translated is None:
                return None
            gui_route, gui_offer = translated
            # Dispatch raw HTTP prefetch under the lock without invoking Journal recording;
            # open_card_reward() consumes and records the result inside the active operation.
            self._shadow_preview_dispatched_key = (route, offer)
            self._gui.start_open_card_reward(gui_route, gui_offer)
            try:
                await self._gui.wait_prefetched_card_reward_open(gui_route, gui_offer)
                return gui_route, gui_offer
            except asyncio.CancelledError:
                # Drain any shielded in-flight /rewards/open inside LiveGame BEFORE releasing
                # _gui_mutation_lock so no concurrent GUI mutation can overlap it.
                drain = asyncio.create_task(self._gui.cancel_open_card_reward())
                while not drain.done():
                    with suppress(asyncio.CancelledError):
                        await asyncio.shield(drain)
                self._shadow_preview_dispatched_key = None
                raise

    async def open_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardOpened]:
        if self._mode is MirrorMode.DIRECT_GUI:
            if self._last_admitted_in_shadow:
                return GameReply[CardRewardOpened](
                    outcome=CardRewardOpened(
                        result=native.RewardOpenReply(status=native.RewardOpenStatus.SKIPPED)
                    )
                )
            return await self._gui.open_card_reward(route, offer)
        if not self._gui.card_reward_preview_enabled:
            return GameReply[CardRewardOpened](
                outcome=CardRewardOpened(
                    result=native.RewardOpenReply(status=native.RewardOpenStatus.SKIPPED)
                )
            )
        translated: tuple[native.RouteKey, str] | None
        if self._shadow_preview_key == (route, offer) and self._shadow_preview_task is not None:
            active = self._shadow_preview_task
            if (
                not active.done()
                and self._shadow_preview_dispatched_key != (route, offer)
                and not self._can_preview_on_gui()
            ):
                await self._cancel_shadow_preview_task()
                return GameReply[CardRewardOpened](
                    outcome=CardRewardOpened(
                        result=native.RewardOpenReply(status=native.RewardOpenStatus.SKIPPED)
                    )
                )
            try:
                translated = await asyncio.shield(active)
            finally:
                if active.done() and self._shadow_preview_task is active:
                    self._shadow_preview_task = None
                    self._shadow_preview_key = None
        else:
            await self._cancel_shadow_preview_task()
            if not self._can_preview_on_gui():
                return GameReply[CardRewardOpened](
                    outcome=CardRewardOpened(
                        result=native.RewardOpenReply(status=native.RewardOpenStatus.SKIPPED)
                    )
                )
            translated = await self._prefetch_locked_open_card_reward(route, offer)
        if translated is None:
            return GameReply[CardRewardOpened](
                outcome=CardRewardOpened(
                    result=native.RewardOpenReply(status=native.RewardOpenStatus.SKIPPED)
                )
            )
        gui_route, gui_offer = translated
        try:
            return await self._gui.open_card_reward(gui_route, gui_offer)
        finally:
            self._shadow_preview_dispatched_key = None

    async def close_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardClosed]:
        if self._mode is MirrorMode.DIRECT_GUI:
            if self._last_admitted_in_shadow:
                return GameReply[CardRewardClosed](
                    outcome=CardRewardClosed(
                        result=native.RewardCloseReply(status=native.RewardCloseStatus.SKIPPED)
                    )
                )
            return await self._gui.close_card_reward(route, offer)
        if not self._gui.card_reward_preview_enabled or not self._can_preview_on_gui():
            return GameReply[CardRewardClosed](
                outcome=CardRewardClosed(
                    result=native.RewardCloseReply(status=native.RewardCloseStatus.SKIPPED)
                )
            )
        async with self._gui_mutation_lock:
            if not self._can_preview_on_gui():
                return GameReply[CardRewardClosed](
                    outcome=CardRewardClosed(
                        result=native.RewardCloseReply(status=native.RewardCloseStatus.SKIPPED)
                    )
                )
            translated = await self._resolve_preview_target(route, offer)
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

    def viewer_reason_for_viewer(self, reason: ViewerReason) -> None:
        """SessionDependencies.viewer_reason hook; delays recording/TTS until GUI plays the step."""
        if self._mode is MirrorMode.DIRECT_GUI:
            if self._on_viewer_reason is not None:
                self._on_viewer_reason(reason)
            return
        self._pending_viewer_reasons.append(reason)

    def _emit_viewer_reasons(self, reasons: tuple[ViewerReason, ...]) -> None:
        if self._on_viewer_reason is None:
            return
        for reason in reasons:
            self._on_viewer_reason(reason)

    async def present_pile_for_viewer(
        self,
        route: native.RouteKey,
        pile: native.ShowcasePile,
        cards: tuple[str, ...],
    ) -> PilePresentResult:
        """SessionDependencies.present_pile hook; delays showcase until GUI plays the step."""
        if self._mode is MirrorMode.DIRECT_GUI:
            if self._last_admitted_in_shadow:
                return native.PilePresentReply(
                    status=native.PilePresentStatus.SKIPPED, shown_cards=0
                )
            return await self._gui_client.present_pile(route, pile, cards)
        self._pending_pile_showcases.append(QueuedPileShowcase(pile=pile, cards=cards))
        return native.PilePresentReply(
            status=native.PilePresentStatus.SHOWN, shown_cards=len(cards)
        )

    def _emit_timing(self, timing: ShadowTiming) -> None:
        if self._diagnostics is not None:
            self._diagnostics.emit(timing)

    async def present(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> GameReply[Presented]:
        if self._mode is MirrorMode.DIRECT_GUI:
            if self._last_admitted_in_shadow:
                self._pending_displays.clear()
                self._pending_viewer_reasons.clear()
                self._synthetic_counter += 1
                return _rejected_presentation_route_changed(route, edges, self._synthetic_counter)
            return await self._gui.present(route, edges)
        try:
            return await self._present_in_shadow(route, edges)
        finally:
            self._pending_displays.clear()
            self._pending_viewer_reasons.clear()

    async def _present_in_shadow(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> GameReply[Presented]:
        if self._gui_ended:
            loc = self._gui_ended_location
            await self._close_shadow()
            return GameReply[Presented](outcome=LifetimeEnded(location=loc))
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)
            self._synthetic_counter += 1
            return _rejected_presentation_route_changed(route, edges, self._synthetic_counter)
        assert self._shadow is not None
        clock = asyncio.get_running_loop().time
        started_at = clock()
        shadow_route = self._to_shadow_route(route)
        if shadow_route is None or route.owner is not native.DecisionOwner.RUN:
            self._synthetic_counter += 1
            return _rejected_presentation_route_changed(route, edges, self._synthetic_counter)

        # Validate PresentRequest (non-empty, distinct edges) BEFORE touching the mirror queue.
        self._synthetic_counter += 1
        operation_id = f"shadow-present:{self._synthetic_counter}"
        request = native.PresentRequest(
            operation_id=operation_id, expected_route=route, edges=edges
        )

        cached_obs = self._cached_shadow_observation_for(shadow_route)
        shadow_before_start = clock()
        shadow_obs = cached_obs if cached_obs is not None else await self._read_shadow_observation()
        shadow_before_s = clock() - shadow_before_start
        if self._gui_ended:
            loc = self._gui_ended_location
            await self._close_shadow()
            return GameReply[Presented](outcome=LifetimeEnded(location=loc))
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)
            self._synthetic_counter += 1
            return _rejected_presentation_route_changed(route, edges, self._synthetic_counter)
        if shadow_obs is None:
            self._cached_shadow_obs = None
            drained = await self._drain_on_shadow_failure()
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                return GameReply[Presented](outcome=LifetimeEnded(location=loc))
            lossless = self._is_lossless_drain(drained)
            await self._fallback_to_direct_gui("shadow_observe_failed_before_present")
            if not lossless:
                return GameReply[Presented](
                    outcome=ReadFailure(
                        message=(
                            "Shadow worker closed before pending GUI actions drained during "
                            "presentation; foreground GUI may have diverged."
                        )
                    )
                )
            self._synthetic_counter += 1
            return _rejected_presentation_route_changed(route, edges, self._synthetic_counter)

        if (
            shadow_obs.location.owner is not native.DecisionOwner.RUN
            or not isinstance(shadow_obs.state, native.RunState)
            or shadow_obs.location != self._route_to_location(shadow_route)
        ):
            self._synthetic_counter += 1
            return _rejected_presentation_route_changed(route, edges, self._synthetic_counter)

        displays = tuple(self._pending_displays)
        self._pending_displays.clear()
        viewer_reasons = tuple(self._pending_viewer_reasons)
        self._pending_viewer_reasons.clear()
        journal_sequence = (
            self._sequence_provider() if self._sequence_provider is not None else None
        )
        queued = QueuedPresentation(
            shadow_before=shadow_obs,
            edges=edges,
            displays_before=displays,
            viewer_reasons_before=viewer_reasons,
            journal_sequence=journal_sequence,
        )
        await self._enqueue_mirror_item(queued)
        receipt = native.PresentationCompleted(
            operation_id=operation_id,
            status=native.ResultStatus.COMPLETED,
            drawing=native.PresentationDrawing.SHOWN,
            restoration=native.PresentationRestoration.RESTORED,
            gate=native.PresentationGate.OPEN,
        )
        self._emit_timing(
            ShadowTiming(
                phase=ShadowTimingPhase.PRESENT,
                result="queued",
                elapsed_seconds=clock() - started_at,
                inflight_batches=self._inflight_batch_count(),
                cached_shadow_obs=cached_obs is not None,
                shadow_before_seconds=shadow_before_s,
            )
        )
        return GameReply[Presented](
            outcome=Presented(request=request, receipt=receipt),
            observations=(),
        )

    @staticmethod
    def _presentation_failure_reason(reply: GameReply[Presented]) -> str | None:
        if not isinstance(reply.outcome, Presented):
            return f"present_failed:{reply.outcome.kind}"
        receipt = reply.outcome.receipt
        if (
            isinstance(receipt, native.PresentationCompleted)
            and receipt.drawing is native.PresentationDrawing.SHOWN
            and receipt.restoration
            in (
                native.PresentationRestoration.RESTORED,
                native.PresentationRestoration.NOT_NEEDED,
            )
            and receipt.gate is native.PresentationGate.OPEN
        ):
            return None
        if isinstance(receipt, native.PresentationCompleted):
            return (
                f"present_unconfirmed:{receipt.drawing.value}:"
                f"{receipt.restoration.value}:{receipt.gate.value}"
            )
        if isinstance(receipt, (native.PresentationRejected, native.InvalidRequestReply)):
            return f"present_rejected:{receipt.error.code.value}"
        return "present_unconfirmed"

    async def admit(self) -> GameReply[Admitted]:
        clock = asyncio.get_running_loop().time
        started_at = clock()
        self._direct_batch_gui_to_shadow = None
        if self._gui_ended:
            loc = self._gui_ended_location
            await self._close_shadow()
            self._last_admitted_in_shadow = False
            return GameReply[Admitted](outcome=LifetimeEnded(location=loc))
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)

        gui_status_start = clock()
        gui_status = await self._read_gui_status()
        gui_status_s = clock() - gui_status_start
        if isinstance(gui_status, GameReply):
            return gui_status

        if gui_status.location.run_id is None or not self._same_gui_run(gui_status.location):
            await self._close_shadow()
            self._last_admitted_in_shadow = False
            return await self._gui.admit()

        if gui_status.input_readiness is native.InputReadiness.TERMINAL:
            await self._close_shadow()
            self._last_admitted_in_shadow = False
            return await self._gui.admit()

        if gui_status.control_intent is native.ControlIntent.PAUSED:
            if self._mode is MirrorMode.DIRECT_GUI:
                self._last_admitted_in_shadow = False
                return await self._gui.admit()
            resumed = await self._wait_pause_resume_and_reconcile()
            if not resumed:
                return GameReply[Admitted](outcome=Admitted(allowed=False))
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                self._last_admitted_in_shadow = False
                return GameReply[Admitted](outcome=LifetimeEnded(location=loc))
            if self.mode is MirrorMode.DIRECT_GUI:
                self._last_admitted_in_shadow = False
                return await self._gui.admit()

        if self.mode is MirrorMode.DIRECT_GUI:
            await self._try_attach_shadow_at_boundary(gui_status)

        if self.mode is MirrorMode.DIRECT_GUI:
            self._last_admitted_in_shadow = False
            return await self._gui.admit()

        if self._gui_paused_in_mirror:
            resumed = await self._wait_pause_resume_and_reconcile()
            if not resumed:
                return GameReply[Admitted](outcome=Admitted(allowed=False))
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                self._last_admitted_in_shadow = False
                return GameReply[Admitted](outcome=LifetimeEnded(location=loc))
            if self._is_direct_gui():
                self._last_admitted_in_shadow = False
                return await self._gui.admit()

        assert self._shadow is not None
        shadow_start = clock()
        reply, used_cache = await self._admit_shadow_cached_or_live()
        shadow_s = clock() - shadow_start
        if not isinstance(reply.outcome, Admitted):
            self._cached_shadow_obs = None
            drained = await self._drain_on_shadow_failure()
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                self._last_admitted_in_shadow = False
                return GameReply[Admitted](outcome=LifetimeEnded(location=loc))
            lossless = self._is_lossless_drain(drained)
            await self._fallback_to_direct_gui(f"shadow_admit_failed:{reply.outcome.kind}")
            self._last_admitted_in_shadow = False
            if not lossless:
                return GameReply[Admitted](
                    outcome=ReadFailure(
                        message=(
                            "Shadow worker closed during admit before pending GUI actions "
                            "drained; foreground GUI may have diverged."
                        )
                    )
                )
            return await self._gui.admit()

        if reply.outcome.allowed and reply.observations:
            latest = reply.observations[-1]
            self._cache_shadow_observation(latest)
            if self._settled_in_current_batch:
                intra_reward_select = (
                    isinstance(self._last_settled_step, native.Interact)
                    and isinstance(latest.state, native.RunState)
                    and latest.state.selection is not None
                )
                if not intra_reward_select:
                    self._batch_gate_pending = True
                    self._settled_in_current_batch = False

        self._last_admitted_in_shadow = True
        self._emit_timing(
            ShadowTiming(
                phase=ShadowTimingPhase.ADMIT,
                result="allowed" if reply.outcome.allowed else "paused",
                elapsed_seconds=clock() - started_at,
                inflight_batches=self._inflight_batch_count(),
                cached_shadow_obs=used_cache,
                gui_status_seconds=gui_status_s,
                queue_wait_seconds=0.0,
                shadow_exec_seconds=shadow_s,
            )
        )
        return self._virtualize_admitted(reply)

    async def observe(self) -> GameReply[Observed]:
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)
        if self.mode is MirrorMode.DIRECT_GUI:
            return await self._gui.observe()
        assert self._shadow is not None
        reply = await self._shadow.live.observe()
        if not isinstance(reply.outcome, Observed):
            self._cached_shadow_obs = None
            drained = await self._drain_on_shadow_failure()
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                return GameReply[Observed](outcome=LifetimeEnded(location=loc))
            lossless = self._is_lossless_drain(drained)
            await self._fallback_to_direct_gui(f"shadow_observe_failed:{reply.outcome.kind}")
            if not lossless:
                return GameReply[Observed](
                    outcome=ReadFailure(
                        message=(
                            "Shadow worker closed during observe before pending GUI actions "
                            "drained; foreground GUI may have diverged."
                        )
                    )
                )
            return await self._gui.observe()
        self._cache_shadow_observation(reply.outcome.observation)
        return self._virtualize_observed(reply)

    async def inspect(self, query: native.InspectQuery) -> GameReply[Inspected]:
        if self._mode is MirrorMode.DIRECT_GUI:
            if self._last_admitted_in_shadow and query.area not in (
                native.InspectArea.MAP,
                native.InspectArea.COMBAT_HISTORY,
            ):
                return GameReply[Inspected](
                    outcome=ReadFailure(
                        message=(
                            "Shadow worker closed; re-read state from foreground GUI "
                            "before inspecting refs."
                        )
                    )
                )
            return await self._gui.inspect(query)
        assert self._shadow is not None
        reply = await self._shadow.live.inspect(query)
        inspect_unavailable_reason: str | None = None
        if isinstance(reply.outcome, (IOFailure, LifetimeEnded)):
            inspect_unavailable_reason = f"shadow_inspect_failed:{reply.outcome.kind}"
        elif isinstance(reply.outcome, Inspected):
            result = reply.outcome.result
            if isinstance(result, native.InspectFailed) and (
                result.error.code is native.ErrorCode.READ_UNAVAILABLE
            ):
                inspect_unavailable_reason = f"shadow_inspect_unavailable:{result.error.code.value}"
            elif isinstance(result, (native.ReadError, native.TechnicalError)):
                inspect_unavailable_reason = f"shadow_inspect_unavailable:{result.error.code.value}"
        if inspect_unavailable_reason is not None:
            drained = await self._drain_on_shadow_failure()
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                return GameReply[Inspected](outcome=LifetimeEnded(location=loc))
            await self._fallback_to_direct_gui(inspect_unavailable_reason)
            if drained and query.area in (
                native.InspectArea.MAP,
                native.InspectArea.COMBAT_HISTORY,
            ):
                return await self._gui.inspect(query)
            return GameReply[Inspected](
                outcome=ReadFailure(
                    message=(
                        "Shadow worker closed during inspect; re-read state from foreground GUI."
                    )
                )
            )
        return self._virtualize_inspected(reply)

    async def catalog(self, request: native.CatalogRequest) -> GameReply[Cataloged]:
        if self._mode is MirrorMode.DIRECT_GUI:
            return await self._gui.catalog(request)
        assert self._shadow is not None
        reply = await self._shadow.live.catalog(request)
        catalog_unavailable_reason: str | None = None
        if isinstance(reply.outcome, (IOFailure, ReadFailure, LifetimeEnded)):
            catalog_unavailable_reason = f"shadow_catalog_failed:{reply.outcome.kind}"
        elif isinstance(reply.outcome, Cataloged):
            result = reply.outcome.result
            if isinstance(result, native.CatalogFailed) and (
                result.error.code is native.ErrorCode.CATALOG_UNAVAILABLE
            ):
                catalog_unavailable_reason = f"shadow_catalog_unavailable:{result.error.code.value}"
            elif isinstance(result, native.TechnicalError):
                catalog_unavailable_reason = f"shadow_catalog_unavailable:{result.error.code.value}"
        if catalog_unavailable_reason is not None:
            drained = await self._drain_on_shadow_failure()
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                return GameReply[Cataloged](outcome=LifetimeEnded(location=loc))
            await self._fallback_to_direct_gui(catalog_unavailable_reason)
            if not drained:
                return GameReply[Cataloged](
                    outcome=ReadFailure(
                        message=(
                            "Shadow worker closed during catalog before pending GUI "
                            "actions drained; re-read state from foreground GUI."
                        )
                    )
                )
            return await self._gui.catalog(request)
        return reply

    async def settle(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> GameReply[Settlement]:
        try:
            return await self._settle_impl(route, step)
        finally:
            self._pending_displays.clear()
            self._pending_viewer_reasons.clear()
            self._pending_pile_showcases.clear()

    async def _settle_impl(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> GameReply[Settlement]:
        clock = asyncio.get_running_loop().time
        started_at = clock()
        caller_step = step
        if self._gui_ended:
            loc = self._gui_ended_location
            await self._close_shadow()
            return GameReply[Settlement](outcome=LifetimeEnded(location=loc))
        if self._diverged_reason is not None:
            await self._fallback_to_direct_gui(self._diverged_reason)
            self._synthetic_counter += 1
            return _rejected_route_changed(route, caller_step, self._synthetic_counter)
        if self._mode is MirrorMode.DIRECT_GUI:
            if self._last_admitted_in_shadow:
                self._synthetic_counter += 1
                return _rejected_route_changed(route, caller_step, self._synthetic_counter)
            if self._pending_spawn is not None:
                await self._wait_pending_spawn_for_settle()
                if self._pending_spawn.task.done():
                    gui_obs = await self._read_gui_observation()
                    if gui_obs is not None:
                        await self._harvest_pending_spawn(gui_obs)
                    else:
                        await self._cancel_pending_spawn()
                else:
                    await self._cancel_pending_spawn()
            if not self._is_direct_gui():
                gui_to_shadow = {
                    gui_ref: shadow_ref
                    for shadow_ref, gui_ref in self._last_activation_ref_map.items()
                }
                translated = translate_step(caller_step, gui_to_shadow)
                if translated is None:
                    await self._fallback_to_direct_gui("direct_batch_ref_translation_failed")
                    return await self._gui.settle(route, caller_step)
                self._direct_batch_gui_to_shadow = gui_to_shadow
                step = translated
            else:
                return await self._gui.settle(route, caller_step)
        elif self._direct_batch_gui_to_shadow is not None:
            translated = translate_step(caller_step, self._direct_batch_gui_to_shadow)
            if translated is None:
                await self._fallback_to_direct_gui("direct_batch_followup_ref_translation_failed")
                self._synthetic_counter += 1
                return _rejected_route_changed(route, caller_step, self._synthetic_counter)
            step = translated

        # Always run the live GUI gate on the first step of EVERY batch (including Batch 1)
        # so an idle pause right after admit() cannot let a Shadow action slip through.
        queue_wait_s = 0.0
        gui_status_s = 0.0
        if self._batch_gate_pending or not self._settled_in_current_batch:
            gate_result, queue_wait_s, gui_status_s = await self._wait_batch_gate(
                route, caller_step
            )
            if gate_result is not None:
                self._emit_timing(
                    ShadowTiming(
                        phase=ShadowTimingPhase.SETTLE,
                        result="gate_rejected",
                        step_kind=caller_step.kind,
                        elapsed_seconds=clock() - started_at,
                        inflight_batches=self._inflight_batch_count(),
                        gui_status_seconds=gui_status_s,
                        queue_wait_seconds=queue_wait_s,
                    )
                )
                return gate_result
            if self._batch_gate_pending:
                self._active_batch_id += 1
                self._batch_gate_pending = False

        assert self._shadow is not None
        shadow_route = self._to_shadow_route(route)
        if shadow_route is None:
            self._synthetic_counter += 1
            return _rejected_route_changed(route, caller_step, self._synthetic_counter)

        cached_before = self._cached_shadow_observation_for(shadow_route)
        shadow_before_start = clock()
        shadow_before = (
            cached_before if cached_before is not None else await self._read_shadow_observation()
        )
        shadow_before_s = clock() - shadow_before_start
        if shadow_before is None:
            self._cached_shadow_obs = None
            drained = await self._drain_on_shadow_failure()
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                return GameReply[Settlement](outcome=LifetimeEnded(location=loc))
            lossless = self._is_lossless_drain(drained)
            await self._fallback_to_direct_gui("shadow_observe_failed_before_settle")
            if not lossless:
                return GameReply[Settlement](
                    outcome=ReadFailure(
                        message=(
                            "Shadow worker closed before settle and pending GUI actions did not "
                            "drain; foreground GUI may have diverged."
                        )
                    )
                )
            self._synthetic_counter += 1
            return _rejected_route_changed(route, caller_step, self._synthetic_counter)

        self._cached_shadow_obs = None
        shadow_exec_start = clock()
        reply = await self._shadow.live.settle(shadow_route, step)
        shadow_exec_s = clock() - shadow_exec_start
        shadow_unconfirmed = isinstance(reply.outcome, Settlement) and (
            reply.outcome.receipt is None
            or isinstance(reply.outcome.receipt, native.ReceiptUnknown)
        )
        if isinstance(reply.outcome, (IOFailure, ReadFailure, LifetimeEnded)) or shadow_unconfirmed:
            drained = await self._drain_on_shadow_failure()
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                return GameReply[Settlement](outcome=LifetimeEnded(location=loc))
            lossless = self._is_lossless_drain(drained)
            reason_tag = (
                "shadow_settle_unconfirmed"
                if shadow_unconfirmed
                else f"shadow_settle_failed:{reply.outcome.kind}"
            )
            await self._fallback_to_direct_gui(reason_tag)
            if not lossless:
                return GameReply[Settlement](
                    outcome=ReadFailure(
                        message=(
                            "Shadow worker failed during settle before pending GUI actions "
                            "drained; foreground GUI may have diverged."
                        )
                    )
                )
            self._synthetic_counter += 1
            return _rejected_route_changed(route, caller_step, self._synthetic_counter)

        shadow_after_s = 0.0
        if isinstance(reply.outcome, Settlement) and isinstance(
            reply.outcome.receipt, native.ReceiptCompleted
        ):
            self._settled_in_current_batch = True
            self._last_settled_step = step
            boundary = reply.outcome.receipt.boundary
            shadow_after_start = clock()
            shadow_after = await self._read_shadow_observation()
            shadow_after_s = clock() - shadow_after_start
            if shadow_after is not None:
                self._cache_shadow_observation(shadow_after)
            displays = tuple(self._pending_displays)
            self._pending_displays.clear()
            viewer_reasons = tuple(self._pending_viewer_reasons)
            self._pending_viewer_reasons.clear()
            pile_showcases = tuple(self._pending_pile_showcases)
            self._pending_pile_showcases.clear()
            batch_id = self._active_batch_id if self._active_batch_id > 0 else 1
            if self._active_batch_id == 0:
                self._active_batch_id = 1
            journal_sequence = (
                self._sequence_provider() if self._sequence_provider is not None else None
            )
            queued_step = QueuedStep(
                batch_id=batch_id,
                shadow_before=shadow_before,
                shadow_after=shadow_after,
                step=step,
                shadow_boundary=boundary,
                displays_before=displays,
                viewer_reasons_before=viewer_reasons,
                pile_showcases_before=pile_showcases,
                journal_sequence=journal_sequence,
            )
            await self._enqueue_mirror_item(queued_step)
            self._emit_timing(
                ShadowTiming(
                    phase=ShadowTimingPhase.SETTLE,
                    result=boundary.value,
                    step_kind=caller_step.kind,
                    elapsed_seconds=clock() - started_at,
                    inflight_batches=self._inflight_batch_count(),
                    cached_shadow_obs=cached_before is not None,
                    gui_status_seconds=gui_status_s,
                    queue_wait_seconds=queue_wait_s,
                    shadow_before_seconds=shadow_before_s,
                    shadow_exec_seconds=shadow_exec_s,
                    shadow_after_seconds=shadow_after_s,
                )
            )
            if boundary is native.InputReadiness.TERMINAL:
                # Virtualize before _close_shadow() clears the Shadow-to-GUI node map.
                virtualized_terminal = self._virtualize_settlement(reply, caller_step=caller_step)
                drain = await self._drain_gui_until_terminal(queued_step)
                if drain is TerminalDrainOutcome.CONFIRMED_TERMINAL:
                    await self._close_shadow()
                    return virtualized_terminal
                if drain is TerminalDrainOutcome.STOPPED:
                    await self._close_shadow()
                    return GameReply[Settlement](outcome=Stopped())
                if drain is TerminalDrainOutcome.LIFETIME_CHANGED:
                    loc = self._gui_ended_location
                    await self._close_shadow()
                    return GameReply[Settlement](outcome=LifetimeEnded(location=loc))
                await self._fallback_to_direct_gui(f"terminal_drain:{drain.value}")
                if drain is TerminalDrainOutcome.DIVERGED:
                    return GameReply[Settlement](
                        outcome=ReadFailure(
                            message=(
                                "Foreground GUI diverged while draining terminal Shadow action."
                            )
                        )
                    )
                self._synthetic_counter += 1
                return _rejected_route_changed(route, caller_step, self._synthetic_counter)
        else:
            self._pending_pile_showcases.clear()
            self._emit_timing(
                ShadowTiming(
                    phase=ShadowTimingPhase.SETTLE,
                    result="not_completed",
                    step_kind=caller_step.kind,
                    elapsed_seconds=clock() - started_at,
                    inflight_batches=self._inflight_batch_count(),
                    cached_shadow_obs=cached_before is not None,
                    gui_status_seconds=gui_status_s,
                    queue_wait_seconds=queue_wait_s,
                    shadow_before_seconds=shadow_before_s,
                    shadow_exec_seconds=shadow_exec_s,
                )
            )
        return self._virtualize_settlement(reply, caller_step=caller_step)

    async def pause_until_resumed(self, reason: Reason | None) -> GameReply[Resumed]:
        if self._mode is MirrorMode.DIRECT_GUI:
            reply = await self._gui.pause_until_resumed(reason)
            if isinstance(reply.outcome, Resumed):
                self._last_admitted_in_shadow = False
            return reply

        # Hold the mirror runner before touching GUI control and serialize behind any active step.
        self._mirror_resume_gate.clear()
        async with self._gui_mutation_lock:
            pass
        await self._active_item_done.wait()
        try:
            reply = await self._gui.pause_until_resumed(reason)
            if not isinstance(reply.outcome, Resumed):
                await self._close_shadow()
                self._last_admitted_in_shadow = False
                return reply
            gui_obs = reply.outcome.observation
            async with self._reconcile_lock:
                if await self._reconcile_after_gui_resume(gui_obs):
                    self._gui_paused_in_mirror = False
                    self._cached_shadow_obs = None
                    self._mirror_resume_gate.set()
                    await self._notify_mirror_state()
                    shadow_obs = await self._read_shadow_observation()
                    if shadow_obs is not None:
                        self._cache_shadow_observation(shadow_obs)
                        virtualized = self._virtualize_observation(shadow_obs)
                        self._last_admitted_in_shadow = True
                        return GameReply[Resumed](
                            outcome=Resumed(observation=virtualized),
                            observations=(virtualized,),
                        )
            await self._fallback_to_direct_gui("manual_change_during_pause")
            self._last_admitted_in_shadow = False
            return reply
        except BaseException:
            self._mirror_resume_gate.set()
            raise

    async def aclose(self) -> None:
        await self._close_shadow()

    # ---- Bootstrap & Attachment ----

    def _can_mode_a_bootstrap(
        self, bootstrap: native.RunBootstrap, gui_obs: native.Observation
    ) -> bool:
        if (
            bootstrap.act != 1
            or bootstrap.floor > 1
            or "mode_a_opening" in self._attempted_frontiers
            or not isinstance(gui_obs.state, native.RunState)
            or gui_obs.state.selection is not None
        ):
            return False
        # STS2 reports Act 1 Neow opening as floor=1, screen=event; floor=0 is also accepted.
        return bootstrap.floor == 0 or gui_obs.state.screen is native.RunScreen.EVENT

    def _can_mode_b_room_entry_bootstrap(
        self, bootstrap: native.RunBootstrap, gui_obs: native.Observation
    ) -> bool:
        save_path = bootstrap.profile_files.current_run_save_path
        if not (
            bootstrap.save_idle
            and bootstrap.action_queue_empty
            and bootstrap.has_run_save
            and save_path is not None
            and is_fresh_room_entry_run_save(Path(save_path))
        ):
            return False
        state = gui_obs.state
        if isinstance(state, native.CombatState):
            return state.turn == 1 and state.selection is None
        if isinstance(state, native.RunState):
            return state.selection is None and state.screen in (
                native.RunScreen.EVENT,
                native.RunScreen.TREASURE,
                native.RunScreen.SHOP,
                native.RunScreen.REST,
            )
        return False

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

        gui_obs = await self._read_gui_observation()
        if (
            gui_obs is None
            or not isinstance(gui_obs.state, (native.RunState, native.CombatState))
            or gui_obs.input_readiness is not native.InputReadiness.READY
        ):
            return

        # First harvest or prune any background shadow spawn already in flight.
        if self._pending_spawn is not None:
            if self._pending_spawn.task.done():
                await self._harvest_pending_spawn(gui_obs)
                if self.mode is MirrorMode.SHADOW_AHEAD:
                    return
            elif (
                gui_obs.location == self._pending_spawn.target_location
                and canonical_digest(gui_obs) == self._pending_spawn.target_digest
            ):
                return
            else:
                await self._cancel_pending_spawn()

        # Mode A: Act 1 opening standard run (seed + read-only profile copy, no current_run.save).
        if self._can_mode_a_bootstrap(bootstrap, gui_obs):
            self._attempted_frontiers.add("mode_a_opening")
            await self._start_shadow_spawn(
                self._spawner.spawn_new_run(bootstrap),
                gui_obs,
                allow_unloaded_room=False,
                mode_label="new_run",
            )
            return

        # Mode B: Fresh Room Entry read-only current_run.save continue (mid-run attach or resync).
        if self._can_mode_b_room_entry_bootstrap(bootstrap, gui_obs):
            room_key = f"room:{bootstrap.act}:{bootstrap.floor}"
            if room_key in self._attempted_frontiers:
                return
            self._attempted_frontiers.add(room_key)
            await self._start_shadow_spawn(
                self._spawner.spawn_continue_run(bootstrap),
                gui_obs,
                allow_unloaded_room=True,
                mode_label="room_entry",
            )

    async def _start_shadow_spawn(
        self,
        coro: Awaitable[ShadowHandle | None],
        gui_obs: native.Observation,
        *,
        allow_unloaded_room: bool,
        mode_label: str,
    ) -> None:
        task: asyncio.Task[ShadowHandle | None] = asyncio.create_task(self._await_spawn(coro))
        self._pending_spawn = _PendingShadowSpawn(
            task=task,
            mode_label=mode_label,
            allow_unloaded_room=allow_unloaded_room,
            target_location=gui_obs.location,
            target_digest=canonical_digest(gui_obs),
            started_at=asyncio.get_running_loop().time(),
        )
        if self._attach_wait_seconds > 0:
            await asyncio.wait((task,), timeout=self._attach_wait_seconds)
        if task.done():
            await self._harvest_pending_spawn(gui_obs)

    async def _wait_pending_spawn_for_settle(self) -> None:
        pending = self._pending_spawn
        if pending is None or pending.task.done() or self._settle_attach_wait_seconds <= 0:
            return
        clock = asyncio.get_running_loop().time
        elapsed = clock() - pending.started_at
        if elapsed < self._settle_attach_min_elapsed_seconds:
            return
        deadline = clock() + self._settle_attach_wait_seconds
        while not pending.task.done():
            if self._stop_requested is not None and self._stop_requested():
                return
            remaining = deadline - clock()
            if remaining <= 0:
                return
            await asyncio.wait((pending.task,), timeout=min(0.2, remaining))

    @staticmethod
    async def _await_spawn(coro: Awaitable[ShadowHandle | None]) -> ShadowHandle | None:
        return await coro

    async def _harvest_pending_spawn(self, gui_obs: native.Observation) -> None:
        pending = self._pending_spawn
        self._pending_spawn = None
        if pending is None:
            return
        try:
            handle = pending.task.result()
        except BaseException:
            return
        if handle is None:
            return
        if (
            gui_obs.location != pending.target_location
            or canonical_digest(gui_obs) != pending.target_digest
        ):
            await asyncio.shield(handle.aclose())
            return
        await self._activate_shadow_if_matched(
            handle,
            gui_obs,
            allow_unloaded_room=pending.allow_unloaded_room,
            mode_label=pending.mode_label,
        )

    async def _cancel_pending_spawn(self) -> None:
        pending = self._pending_spawn
        self._pending_spawn = None
        if pending is None:
            return
        task = pending.task
        if not task.done():
            task.cancel()
            with suppress(BaseException):
                await task
        if not task.cancelled():
            with suppress(BaseException):
                handle = task.result()
                if handle is not None:
                    await asyncio.shield(handle.aclose())

    async def _activate_shadow_if_matched(
        self,
        handle: ShadowHandle,
        gui_obs: native.Observation,
        *,
        allow_unloaded_room: bool,
        mode_label: str,
    ) -> bool:
        try:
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
            self._cached_shadow_obs = None
            self._cache_shadow_observation(handle.opening)
            self._corr = corr
            self._last_activation_ref_map = dict(match.ref_map)
            self._mode = MirrorMode.SHADOW_AHEAD
            self._diverged_reason = None
            self._gui_ended = False
            self._gui_ended_location = None
            self._gui_paused_in_mirror = False
            self._confirmed_terminal_item = None
            self._unloaded_room_shadow_node_id = (
                handle.opening.location.node_id if match.allowed_unloaded_room else None
            )
            self._pending_items.clear()
            self._active_item = None
            self._pending_displays.clear()
            self._pending_viewer_reasons.clear()
            self._pending_pile_showcases.clear()
            self._active_batch_id = 0
            self._gui_completed_batch_id = 0
            self._settled_in_current_batch = False
            self._batch_gate_pending = False
            self._last_settled_step = None
            self._queue_nonempty.clear()
            self._gui_idle.set()
            self._active_item_done.set()
            self._mirror_resume_gate.set()
            self._shadow_to_virtual_node.clear()
            self._virtual_to_shadow_node.clear()
            self._last_gui_location = gui_obs.location

            if handle.opening.location.node_id is not None and gui_obs.location.node_id is not None:
                self._shadow_to_virtual_node[handle.opening.location.node_id] = (
                    gui_obs.location.node_id
                )
                self._virtual_to_shadow_node[gui_obs.location.node_id] = (
                    handle.opening.location.node_id
                )

            self._mirror_task = asyncio.create_task(self._mirror_loop())
            if self._diagnostics is not None:
                self._diagnostics.emit(Event(event=EventKind.SHADOW_ATTACHED, result=mode_label))
            return True
        except BaseException:
            if self._shadow is not handle:
                with suppress(Exception):
                    await asyncio.shield(handle.aclose())
            raise

    # ---- Background Foreground GUI Mirror Runner ----

    async def _enqueue_mirror_item(self, item: MirrorItem) -> None:
        self._gui_idle.clear()
        self._pending_items.append(item)
        self._queue_nonempty.set()
        await self._notify_mirror_state()

    async def _notify_mirror_state(self) -> None:
        async with self._mirror_cond:
            self._mirror_version += 1
            self._mirror_cond.notify_all()

    def _inflight_batch_count(self) -> int:
        batches: set[int] = set()
        if isinstance(self._active_item, QueuedStep):
            batches.add(self._active_item.batch_id)
        for item in self._pending_items:
            if isinstance(item, QueuedStep):
                batches.add(item.batch_id)
        return len(batches)

    def _allow_unloaded_for(self, shadow_obs: native.Observation) -> bool:
        return (
            self._unloaded_room_shadow_node_id is not None
            and shadow_obs.location.node_id == self._unloaded_room_shadow_node_id
            and isinstance(shadow_obs.state, native.RunState)
            and shadow_obs.state.screen is native.RunScreen.MAP
        )

    async def _mirror_loop(self) -> None:
        cancelled = False
        try:
            while True:
                if not self._pending_items:
                    self._active_item = None
                    self._active_item_done.set()
                    self._gui_idle.set()
                    await self._notify_mirror_state()
                    await self._queue_nonempty.wait()
                    self._queue_nonempty.clear()
                    continue

                item = self._pending_items[0]
                clock = asyncio.get_running_loop().time
                wait_ready_start = clock()
                ready_obs = await self._wait_gui_ready_for_mirror(item)
                wait_ready_s = clock() - wait_ready_start
                if ready_obs is None:
                    return

                async with self._gui_mutation_lock:
                    if (
                        not self._mirror_resume_gate.is_set()
                        or self._diverged_reason is not None
                        or self._gui_ended
                        or self._gui_paused_in_mirror
                    ):
                        continue
                    if not self._pending_items or self._pending_items[0] is not item:
                        continue
                    self._pending_items.popleft()
                    self._active_item = item
                    self._active_item_done.clear()
                    self._gui_idle.clear()
                    await self._notify_mirror_state()

                    requeue = False
                    try:
                        if isinstance(item, QueuedPresentation):
                            requeue = await self._execute_mirrored_presentation(
                                item, ready_obs, wait_ready_s=wait_ready_s
                            )
                        else:
                            requeue = await self._execute_mirrored_step(
                                item, ready_obs, wait_ready_s=wait_ready_s
                            )
                    except Exception as error:
                        await self._trigger_divergence(
                            f"mirror_error:{type(error).__name__}", item, ready_obs
                        )
                        return
                    finally:
                        if requeue:
                            if isinstance(item, QueuedStep):
                                requeued: MirrorItem = (
                                    replace(
                                        item,
                                        displays_before=(),
                                        viewer_reasons_before=(),
                                        pile_showcases_before=(),
                                    )
                                    if (
                                        item.displays_before
                                        or item.viewer_reasons_before
                                        or item.pile_showcases_before
                                    )
                                    else item
                                )
                            else:
                                requeued = (
                                    replace(item, displays_before=(), viewer_reasons_before=())
                                    if item.displays_before or item.viewer_reasons_before
                                    else item
                                )
                            self._pending_items.appendleft(requeued)
                        self._active_item = None
                        self._active_item_done.set()

                if requeue:
                    await self._notify_mirror_state()
                    continue

                if self._diverged_reason is not None or self._gui_ended:
                    self._gui_idle.set()
                    await self._notify_mirror_state()
                    return

                if isinstance(item, QueuedStep) and not any(
                    isinstance(queued, QueuedStep) and queued.batch_id == item.batch_id
                    for queued in self._pending_items
                ):
                    self._gui_completed_batch_id = max(self._gui_completed_batch_id, item.batch_id)

                if not self._pending_items:
                    self._gui_idle.set()
                await self._notify_mirror_state()
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as error:
            await self._trigger_divergence(f"mirror_error:{type(error).__name__}", None, None)
        finally:
            self._active_item = None
            self._active_item_done.set()
            if (
                not cancelled
                and self._pending_items
                and self._diverged_reason is None
                and not self._gui_ended
            ):
                await self._trigger_divergence("mirror_worker_exited", self._pending_items[0], None)
            self._gui_idle.set()
            if not cancelled:
                await self._notify_mirror_state()

    async def _wait_gui_ready_for_mirror(self, item: MirrorItem) -> native.Observation | None:
        clock = asyncio.get_running_loop().time
        present_busy_deadline = clock() + 10.0 if isinstance(item, QueuedPresentation) else None
        while True:
            if self._stop_requested is not None and self._stop_requested():
                return None
            if self._diverged_reason is not None or self._gui_ended:
                return None
            await self._mirror_resume_gate.wait()
            if self._diverged_reason is not None or self._gui_ended:
                return None
            status = await self._poll_gui_status_for_mirror()
            if status is None:
                await self._trigger_divergence("gui_status_unavailable", item, None)
                return None
            if status.location.run_id is None or not self._same_gui_run(status.location):
                await self._mark_gui_ended(status.location)
                return None
            if status.input_readiness is native.InputReadiness.TERMINAL:
                await self._mark_gui_ended(status.location)
                return None
            if status.control_intent is native.ControlIntent.PAUSED:
                if not self._gui_paused_in_mirror:
                    self._gui_paused_in_mirror = True
                    await self._notify_mirror_state()
                if present_busy_deadline is not None:
                    present_busy_deadline = clock() + 10.0
                await self._wait(0.1)
                continue
            if self._gui_paused_in_mirror:
                # Reconcile under lock before popping or dispatching any queued item.
                async with self._reconcile_lock:
                    if not self._mirror_resume_gate.is_set():
                        continue
                    if self._diverged_reason is not None or self._gui_ended:
                        return None
                    if self._gui_paused_in_mirror:
                        obs_check = await self._read_gui_observation_or_end()
                        if obs_check is None:
                            return None
                        if obs_check.input_readiness not in (
                            native.InputReadiness.READY,
                            native.InputReadiness.SELECTION,
                        ):
                            await self._wait(0.05)
                            continue
                        if not await self._reconcile_after_gui_resume(obs_check):
                            await self._trigger_divergence(
                                "manual_change_during_pause", item, obs_check
                            )
                            return None
                        self._gui_paused_in_mirror = False
                        await self._notify_mirror_state()
                        self._last_gui_location = obs_check.location
                        return obs_check
            if (
                status.presentation is not None
                and status.presentation.phase is native.PresentationPhase.SETTLED_UNVERIFIED
            ):
                await self._trigger_divergence("present_gate_locked", item, None)
                return None
            if status.input_readiness not in (
                native.InputReadiness.READY,
                native.InputReadiness.SELECTION,
            ):
                if present_busy_deadline is not None and clock() >= present_busy_deadline:
                    await self._trigger_divergence("gui_unavailable_for_present", item, None)
                    return None
                await self._wait(0.05)
                continue
            obs = await self._read_gui_observation_or_end()
            if obs is None:
                return None
            if obs.input_readiness not in (
                native.InputReadiness.READY,
                native.InputReadiness.SELECTION,
            ):
                if present_busy_deadline is not None and clock() >= present_busy_deadline:
                    await self._trigger_divergence("gui_unavailable_for_present", item, obs)
                    return None
                await self._wait(0.05)
                continue
            self._last_gui_location = obs.location
            return obs

    async def _poll_gui_status_for_mirror(self) -> native.Status | None:
        try:
            if self._gui_long_poll_supported:
                status = await self._gui_client.status(wait_ready_after=-1, timeout_ms=500)
                if isinstance(status, native.InvalidRequestReply):
                    self._gui_long_poll_supported = False
                    status = await self._gui_client.status()
            else:
                status = await self._gui_client.status()
        except ClientUnavailable:
            return None
        return status if isinstance(status, native.Status) else None

    async def _read_gui_observation_or_end(self) -> native.Observation | None:
        try:
            state_reply = await self._gui_client.state()
        except ClientUnavailable:
            await self._trigger_divergence("gui_state_unavailable", None, None)
            return None
        if isinstance(state_reply, native.ReadError) and (
            state_reply.error.code is native.ErrorCode.NO_RUN
        ):
            await self._mark_gui_ended(None)
            return None
        if not isinstance(state_reply, native.StateCompleted):
            await self._wait(0.05)
            return None
        return state_reply.observation

    async def _execute_mirrored_presentation(
        self,
        item: QueuedPresentation,
        gui_obs: native.Observation,
        *,
        wait_ready_s: float = 0.0,
    ) -> bool:
        """Execute one mirrored map presentation on GUI. Returns True to requeue after Pause."""
        assert self._corr is not None
        clock = asyncio.get_running_loop().time
        started_at = clock()
        match_start = clock()
        match, current_gui_obs = await self._match_with_transient_settle(
            item.shadow_before,
            gui_obs,
            next_step=None,
            allow_unloaded_room=self._allow_unloaded_for(item.shadow_before),
        )
        match_s = clock() - match_start
        if not match.matched:
            await self._trigger_divergence(
                f"present:{match.field_path or 'state_mismatch'}", item, current_gui_obs
            )
            return False

        for cue in item.displays_before:
            with suppress(ClientUnavailable):
                await self._gui_client.display(cue.text)
        self._emit_viewer_reasons(item.viewer_reasons_before)

        loc = current_gui_obs.location
        if (
            loc.run_id is None
            or loc.node_id is None
            or loc.owner is not native.DecisionOwner.RUN
            or not isinstance(current_gui_obs.state, native.RunState)
        ):
            await self._trigger_divergence("present:route_invalid", item, current_gui_obs)
            return False

        gui_route = native.RouteKey(
            game_instance_id=loc.game_instance_id,
            run_id=loc.run_id,
            node_id=loc.node_id,
            owner=loc.owner,
        )
        gui_exec_start = clock()
        reply = await self._mirror_gui.present(gui_route, item.edges)
        gui_exec_s = clock() - gui_exec_start
        if isinstance(reply.outcome, LifetimeEnded):
            await self._mark_gui_ended(reply.outcome.location)
            return False
        if (
            isinstance(reply.outcome, Presented)
            and isinstance(reply.outcome.receipt, native.PresentationRejected)
            and reply.outcome.receipt.error.code is native.ErrorCode.ACTION_UNAVAILABLE
        ):
            with suppress(ClientUnavailable):
                post_status = await self._gui_client.status()
                if (
                    isinstance(post_status, native.Status)
                    and post_status.control_intent is native.ControlIntent.PAUSED
                ):
                    self._gui_paused_in_mirror = True
                    return True
        failure_reason = self._presentation_failure_reason(reply)
        if failure_reason is not None:
            await self._trigger_divergence(failure_reason, item, current_gui_obs)
            return False
        self._emit_timing(
            ShadowTiming(
                phase=ShadowTimingPhase.MIRROR_PRESENT,
                result="completed",
                elapsed_seconds=clock() - started_at,
                inflight_batches=self._inflight_batch_count(),
                wait_ready_seconds=wait_ready_s,
                match_seconds=match_s,
                gui_exec_seconds=gui_exec_s,
            )
        )
        return False

    async def _execute_mirrored_step(
        self,
        item: QueuedStep,
        gui_obs: native.Observation,
        *,
        wait_ready_s: float = 0.0,
    ) -> bool:
        """Execute one mirrored step on GUI. Returns True if step must be re-queued after Pause."""
        assert self._corr is not None
        clock = asyncio.get_running_loop().time
        started_at = clock()
        if is_already_preview_opened_reward(item, gui_obs, self._corr):
            assert item.shadow_after is not None
            match_start = clock()
            self._corr.compare(
                item.shadow_after,
                gui_obs,
                next_step=None,
                allow_unloaded_room=False,
                commit=True,
            )
            match_s = clock() - match_start
            self._last_gui_location = gui_obs.location
            for cue in item.displays_before:
                with suppress(ClientUnavailable):
                    await self._gui_client.display(cue.text)
            self._emit_viewer_reasons(item.viewer_reasons_before)
            loc = gui_obs.location
            showcase_s = 0.0
            if (
                item.pile_showcases_before
                and loc.run_id is not None
                and loc.node_id is not None
                and loc.owner is not None
            ):
                gui_route = native.RouteKey(
                    game_instance_id=loc.game_instance_id,
                    run_id=loc.run_id,
                    node_id=loc.node_id,
                    owner=loc.owner,
                )
                showcase_start = clock()
                await self._run_mirrored_pile_showcases(gui_route, item.pile_showcases_before)
                showcase_s = clock() - showcase_start
            self._emit_timing(
                ShadowTiming(
                    phase=ShadowTimingPhase.MIRROR_STEP,
                    result="preview_reused",
                    step_kind=item.step.kind,
                    elapsed_seconds=clock() - started_at,
                    inflight_batches=self._inflight_batch_count(),
                    wait_ready_seconds=wait_ready_s,
                    match_seconds=match_s,
                    showcase_seconds=showcase_s,
                    gui_exec_seconds=0.0,
                    post_match_seconds=0.0,
                )
            )
            return False

        allow_unloaded = self._allow_unloaded_for(item.shadow_before)
        if (
            self._unloaded_room_shadow_node_id is not None
            and item.shadow_before.location.node_id != self._unloaded_room_shadow_node_id
        ):
            self._unloaded_room_shadow_node_id = None

        match_start = clock()
        match, current_gui_obs = await self._match_with_transient_settle(
            item.shadow_before,
            gui_obs,
            next_step=item.step,
            allow_unloaded_room=allow_unloaded,
        )
        match_s = clock() - match_start
        if not match.matched:
            await self._trigger_divergence(
                match.field_path or "state_mismatch", item, current_gui_obs
            )
            return False

        for cue in item.displays_before:
            with suppress(ClientUnavailable):
                await self._gui_client.display(cue.text)
        self._emit_viewer_reasons(item.viewer_reasons_before)

        gui_step = translate_step(item.step, match.ref_map)
        if gui_step is None:
            await self._trigger_divergence("step.ref_translation_failed", item, current_gui_obs)
            return False
        loc = current_gui_obs.location
        if loc.run_id is None or loc.node_id is None or loc.owner is None:
            await self._trigger_divergence("gui.location_incomplete", item, current_gui_obs)
            return False
        gui_route = native.RouteKey(
            game_instance_id=loc.game_instance_id,
            run_id=loc.run_id,
            node_id=loc.node_id,
            owner=loc.owner,
        )
        showcase_start = clock()
        await self._run_mirrored_pile_showcases(gui_route, item.pile_showcases_before)
        showcase_s = clock() - showcase_start

        gui_exec_start = clock()
        reply = await self._mirror_gui.settle(gui_route, gui_step)
        gui_exec_s = clock() - gui_exec_start
        if isinstance(reply.outcome, LifetimeEnded):
            await self._mark_gui_ended(reply.outcome.location)
            return False
        if not isinstance(reply.outcome, Settlement):
            await self._trigger_divergence(
                f"gui_settle_failure:{reply.outcome.kind}", item, current_gui_obs
            )
            return False

        receipt = reply.outcome.receipt
        if (
            isinstance(receipt, native.ReceiptRejected)
            and receipt.error.code is native.ErrorCode.ACTION_UNAVAILABLE
        ):
            # If user paused right as the step was sent, re-queue cleanly instead of diverging.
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
            await self._trigger_divergence("receipt.boundary", item, current_gui_obs)
            return False

        if receipt.boundary is native.InputReadiness.TERMINAL:
            self._confirmed_terminal_item = item
            self._emit_timing(
                ShadowTiming(
                    phase=ShadowTimingPhase.MIRROR_STEP,
                    result=receipt.boundary.value,
                    step_kind=item.step.kind,
                    elapsed_seconds=clock() - started_at,
                    inflight_batches=self._inflight_batch_count(),
                    wait_ready_seconds=wait_ready_s,
                    match_seconds=match_s,
                    showcase_seconds=showcase_s,
                    gui_exec_seconds=gui_exec_s,
                    post_match_seconds=0.0,
                )
            )
            return False

        # Verify settled GUI post-state matches Shadow's post-state when available.
        post_match_s = 0.0
        if item.shadow_after is not None:
            post_match_start = clock()
            gui_after = await self._read_gui_observation()
            if gui_after is not None:
                self._last_gui_location = gui_after.location
                if gui_after.input_readiness in (
                    native.InputReadiness.READY,
                    native.InputReadiness.SELECTION,
                ):
                    post_match, settled_gui_after = await self._match_with_transient_settle(
                        item.shadow_after,
                        gui_after,
                        next_step=None,
                        allow_unloaded_room=self._allow_unloaded_for(item.shadow_after),
                    )
                    if not post_match.matched:
                        await self._trigger_divergence(
                            post_match.field_path or "post_state_mismatch",
                            item,
                            settled_gui_after,
                        )
                        return False
            post_match_s = clock() - post_match_start

        self._emit_timing(
            ShadowTiming(
                phase=ShadowTimingPhase.MIRROR_STEP,
                result=receipt.boundary.value,
                step_kind=item.step.kind,
                elapsed_seconds=clock() - started_at,
                inflight_batches=self._inflight_batch_count(),
                wait_ready_seconds=wait_ready_s,
                match_seconds=match_s,
                showcase_seconds=showcase_s,
                gui_exec_seconds=gui_exec_s,
                post_match_seconds=post_match_s,
            )
        )
        return False

    async def _match_with_transient_settle(
        self,
        shadow_obs: native.Observation,
        gui_obs: native.Observation,
        *,
        next_step: native.NativeStep | None,
        allow_unloaded_room: bool,
    ) -> tuple[CorrespondenceMatch, native.Observation]:
        assert self._corr is not None
        clock = asyncio.get_running_loop().time
        deadline = clock() + self._transient_settle_seconds
        current = gui_obs
        while True:
            match = self._corr.compare(
                shadow_obs,
                current,
                next_step=next_step,
                allow_unloaded_room=allow_unloaded_room,
                commit=True,
            )
            if match.matched or not is_transient_mismatch(match.field_path) or clock() >= deadline:
                return match, current
            await self._wait(0.05)
            refreshed = await self._read_gui_observation()
            if refreshed is None:
                return match, current
            current = refreshed

    async def _mark_gui_ended(self, location: native.Location | None) -> None:
        self._gui_ended = True
        self._gui_ended_location = location
        self._gui_idle.set()
        await self._notify_mirror_state()

    def _pending_queue_empty(self) -> bool:
        return self._gui_idle.is_set() and not self._pending_items and self._active_item is None

    def _is_lossless_drain(self, drained: bool) -> bool:
        if drained:
            return True
        return (
            self._pending_queue_empty()
            and self._diverged_reason is None
            and self._gui_paused_in_mirror
        )

    def _unsynced_items(self, extra_item: MirrorItem | None = None) -> list[MirrorItem]:
        items: list[MirrorItem] = []
        if extra_item is not None:
            items.append(extra_item)
        if self._active_item is not None and self._active_item is not extra_item:
            items.append(self._active_item)
        for entry in self._pending_items:
            if entry is not extra_item and entry is not self._active_item:
                items.append(entry)
        return items

    def _earliest_unsynced_sequence(self, extra_item: MirrorItem | None = None) -> int | None:
        sequences = [
            entry.journal_sequence
            for entry in self._unsynced_items(extra_item)
            if entry.journal_sequence is not None and entry.journal_sequence > 0
        ]
        return min(sequences) if sequences else None

    def _pending_queue_summary(
        self, extra_item: MirrorItem | None = None
    ) -> list[dict[str, object]]:
        summary: list[dict[str, object]] = []
        for entry in self._unsynced_items(extra_item):
            if isinstance(entry, QueuedStep):
                summary.append(
                    {
                        "batch_id": entry.batch_id,
                        "step_kind": entry.step.kind.value,
                        "shadow_boundary": entry.shadow_boundary.value,
                        "journal_sequence": entry.journal_sequence,
                    }
                )
            else:
                summary.append(
                    {
                        "batch_id": None,
                        "step_kind": "present",
                        "shadow_boundary": None,
                        "journal_sequence": entry.journal_sequence,
                    }
                )
        return summary

    def _notify_divergence_once(
        self,
        reason: str,
        shadow_obs: native.Observation | None,
        gui_obs: native.Observation | None,
        *,
        extra_item: MirrorItem | None = None,
    ) -> None:
        if self._divergence_reported:
            return
        self._divergence_reported = True
        self._record_divergence_artifact(reason, shadow_obs, gui_obs, extra_item=extra_item)
        if self._on_divergence is not None:
            self._on_divergence(reason, self._earliest_unsynced_sequence(extra_item))

    async def _trigger_divergence(
        self,
        reason: str,
        item: MirrorItem | None,
        gui_obs: native.Observation | None,
    ) -> None:
        if self._diverged_reason is None:
            self._diverged_reason = reason
            shadow_obs = item.shadow_before if item is not None else None
            self._notify_divergence_once(reason, shadow_obs, gui_obs, extra_item=item)
            if self._diagnostics is not None:
                self._diagnostics.emit(
                    Event(
                        event=EventKind.SHADOW_DIVERGED,
                        error=reason,
                    )
                )
        self._gui_idle.set()
        await self._notify_mirror_state()

    def _record_divergence_artifact(
        self,
        reason: str,
        shadow_obs: native.Observation | None,
        gui_obs: native.Observation | None,
        *,
        extra_item: MirrorItem | None = None,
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
            "unsynced_pending_steps": self._pending_queue_summary(extra_item=extra_item),
        }
        with suppress(OSError):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    # ---- Waiting, Batch Gate, Pause Reconciliation, Terminal Drain & Fallback ----

    async def _wait_mirror_progress(self, *, timeout: float = 0.2) -> None:
        async with self._mirror_cond:
            observed = self._mirror_version
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self._mirror_cond.wait_for(lambda: self._mirror_version != observed),
                    timeout=timeout,
                )

    async def _wait_batch_gate(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> tuple[GameReply[Settlement] | None, float, float]:
        """Unified lookahead gate re-checking stop, lifetime, divergence, pause, and idle."""
        clock = asyncio.get_running_loop().time
        queue_wait_s = 0.0
        gui_status_s = 0.0
        while True:
            if self._stop_requested is not None and self._stop_requested():
                raise SessionStopped
            if self._gui_ended:
                loc = self._gui_ended_location
                await self._close_shadow()
                return (
                    GameReply[Settlement](outcome=LifetimeEnded(location=loc)),
                    queue_wait_s,
                    gui_status_s,
                )
            if self._diverged_reason is not None:
                await self._fallback_to_direct_gui(self._diverged_reason)
                self._synthetic_counter += 1
                return (
                    _rejected_route_changed(route, step, self._synthetic_counter),
                    queue_wait_s,
                    gui_status_s,
                )
            if self._gui_paused_in_mirror:
                resumed = await self._wait_pause_resume_and_reconcile()
                if not resumed or self.mode is MirrorMode.DIRECT_GUI:
                    self._synthetic_counter += 1
                    return (
                        _rejected_route_changed(route, step, self._synthetic_counter),
                        queue_wait_s,
                        gui_status_s,
                    )
                continue
            gate_open = (
                self._gui_idle.is_set()
                if self._policy is LookaheadPolicy.OVERLAP_1
                else self._inflight_batch_count() < 2
            )
            if gate_open:
                # Probe live GUI status before releasing a new Shadow batch so an idle pause,
                # locked presentation, or ended run is caught even while the mirror worker sleeps.
                status_start = clock()
                gui_status = await self._read_gui_status()
                gui_status_s += clock() - status_start
                if isinstance(gui_status, GameReply):
                    await self._fallback_to_direct_gui("gui_status_failed_at_batch_gate")
                    self._synthetic_counter += 1
                    return (
                        _rejected_route_changed(route, step, self._synthetic_counter),
                        queue_wait_s,
                        gui_status_s,
                    )
                if gui_status.location.run_id is None or not self._same_gui_run(
                    gui_status.location
                ):
                    await self._mark_gui_ended(gui_status.location)
                    await self._close_shadow()
                    return (
                        GameReply[Settlement](outcome=LifetimeEnded(location=gui_status.location)),
                        queue_wait_s,
                        gui_status_s,
                    )
                if gui_status.input_readiness is native.InputReadiness.TERMINAL:
                    await self._fallback_to_direct_gui("gui_terminal_at_batch_gate")
                    self._synthetic_counter += 1
                    return (
                        _rejected_route_changed(route, step, self._synthetic_counter),
                        queue_wait_s,
                        gui_status_s,
                    )
                if (
                    gui_status.presentation is not None
                    and gui_status.presentation.phase is native.PresentationPhase.SETTLED_UNVERIFIED
                ):
                    await self._fallback_to_direct_gui("present_gate_locked")
                    self._synthetic_counter += 1
                    return (
                        _rejected_route_changed(route, step, self._synthetic_counter),
                        queue_wait_s,
                        gui_status_s,
                    )
                if gui_status.control_intent is native.ControlIntent.PAUSED:
                    self._gui_paused_in_mirror = True
                    resumed = await self._wait_pause_resume_and_reconcile()
                    if not resumed or self.mode is MirrorMode.DIRECT_GUI:
                        self._synthetic_counter += 1
                        return (
                            _rejected_route_changed(route, step, self._synthetic_counter),
                            queue_wait_s,
                            gui_status_s,
                        )
                    continue
                return None, queue_wait_s, gui_status_s
            wait_start = clock()
            await self._wait_mirror_progress()
            queue_wait_s += clock() - wait_start

    async def _wait_pause_resume_and_reconcile(self) -> bool:
        self._mirror_resume_gate.clear()
        try:
            async with self._gui_mutation_lock:
                pass
            await self._active_item_done.wait()
            while True:
                if self._stop_requested is not None and self._stop_requested():
                    raise SessionStopped
                if self._gui_ended:
                    return True
                if self._diverged_reason is not None:
                    await self._fallback_to_direct_gui(self._diverged_reason)
                    return True
                gui_status = await self._read_gui_status()
                if isinstance(gui_status, GameReply):
                    await self._fallback_to_direct_gui("gui_status_failed_during_pause")
                    return True
                if (
                    gui_status.location.run_id is None
                    or not self._same_gui_run(gui_status.location)
                    or gui_status.input_readiness is native.InputReadiness.TERMINAL
                ):
                    await self._mark_gui_ended(gui_status.location)
                    return True
                if gui_status.control_intent is native.ControlIntent.PAUSED:
                    await self._wait(0.1)
                    continue
                # User resumed RUNNING: serialize reconciliation against any active mirror step.
                async with self._gui_mutation_lock:
                    pass
                await self._active_item_done.wait()
                async with self._reconcile_lock:
                    if self._gui_ended:
                        return True
                    if self._diverged_reason is not None:
                        await self._fallback_to_direct_gui(self._diverged_reason)
                        return True
                    gui_obs = await self._read_gui_observation()
                    if gui_obs is None:
                        await self._fallback_to_direct_gui("gui_observe_failed_after_resume")
                        return True
                    if await self._reconcile_after_gui_resume(gui_obs):
                        self._gui_paused_in_mirror = False
                        self._mirror_resume_gate.set()
                        await self._notify_mirror_state()
                        return True
                await self._fallback_to_direct_gui("manual_change_during_pause")
                return True
        finally:
            self._mirror_resume_gate.set()

    async def _reconcile_after_gui_resume(self, gui_obs: native.Observation) -> bool:
        if self._shadow is None or self._corr is None:
            return False
        if self._pending_items:
            expected_shadow = self._pending_items[0].shadow_before
        else:
            shadow_obs = await self._read_shadow_observation()
            if shadow_obs is None:
                return False
            expected_shadow = shadow_obs
        check = self._corr.compare(
            expected_shadow,
            gui_obs,
            allow_unloaded_room=self._allow_unloaded_for(expected_shadow),
            commit=False,
        )
        return check.matched

    @property
    def _draining_mirror(self) -> bool:
        return self._drain_depth > 0

    def _enter_drain(self) -> None:
        self._drain_depth += 1
        task = self._active_pile_showcase_task
        if task is not None and not task.done():
            task.cancel()

    def _exit_drain(self) -> None:
        self._drain_depth = max(0, self._drain_depth - 1)

    async def _run_mirrored_pile_showcases(
        self,
        gui_route: native.RouteKey,
        showcases: tuple[QueuedPileShowcase, ...],
    ) -> None:
        if not showcases or self._draining_mirror:
            return
        interrupted = False
        for showcase in showcases:
            if self._draining_mirror:
                break
            task = asyncio.create_task(
                self._gui_client.present_pile(gui_route, showcase.pile, showcase.cards)
            )
            self._active_pile_showcase_task = task
            try:
                await task
            except ClientUnavailable:
                interrupted = True
            except asyncio.CancelledError:
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                current = asyncio.current_task()
                if current is not None and current.cancelling() > 0:
                    raise
                interrupted = True
                break
            finally:
                if self._active_pile_showcase_task is task:
                    self._active_pile_showcase_task = None
        if interrupted and not self._draining_mirror:
            await wait_after_pile_showcase_unavailable(
                self._gui_client.status,
                wait=self._wait,
            )

    async def _drain_on_shadow_failure(self) -> bool:
        self._enter_drain()
        try:
            clock = asyncio.get_running_loop().time
            deadline = clock() + _SHADOW_CRASH_DRAIN_TIMEOUT_SECONDS
            while (
                (
                    not self._gui_idle.is_set()
                    or bool(self._pending_items)
                    or self._active_item is not None
                )
                and self._diverged_reason is None
                and not self._gui_ended
                and not self._gui_paused_in_mirror
                and clock() < deadline
            ):
                if self._stop_requested is not None and self._stop_requested():
                    break
                await self._wait_mirror_progress(timeout=min(0.2, max(0.01, deadline - clock())))
            return (
                self._gui_idle.is_set()
                and not self._pending_items
                and self._active_item is None
                and self._diverged_reason is None
                and not self._gui_ended
                and not self._gui_paused_in_mirror
            )
        finally:
            self._exit_drain()

    async def _drain_gui_until_terminal(self, terminal_item: QueuedStep) -> TerminalDrainOutcome:
        """Bounded drain requiring GUI to settle terminal_item and match TERMINAL outcome."""
        self._enter_drain()
        try:
            return await self._drain_gui_until_terminal_impl(terminal_item)
        finally:
            self._exit_drain()

    async def _drain_gui_until_terminal_impl(
        self, terminal_item: QueuedStep
    ) -> TerminalDrainOutcome:
        clock = asyncio.get_running_loop().time
        deadline = clock() + self._terminal_drain_timeout_seconds

        try:
            async with asyncio.timeout(self._terminal_drain_timeout_seconds):
                while (
                    not self._gui_idle.is_set()
                    or bool(self._pending_items)
                    or self._active_item is not None
                ):
                    if self._stop_requested is not None and self._stop_requested():
                        return TerminalDrainOutcome.STOPPED
                    if self._diverged_reason is not None:
                        return TerminalDrainOutcome.DIVERGED
                    if self._gui_ended:
                        loc = self._gui_ended_location
                        if loc is None or not self._same_gui_run(loc):
                            return TerminalDrainOutcome.LIFETIME_CHANGED
                        break
                    remaining = deadline - clock()
                    if remaining <= 0:
                        return TerminalDrainOutcome.PAUSED_OR_TIMEOUT
                    await self._wait_mirror_progress(timeout=min(0.2, remaining))

                if self._diverged_reason is not None:
                    return TerminalDrainOutcome.DIVERGED
                # GUI MUST have actually executed and settled the mirrored terminal step!
                if self._confirmed_terminal_item is not terminal_item and (
                    self._confirmed_terminal_item is None
                    or replace(
                        self._confirmed_terminal_item,
                        displays_before=(),
                        viewer_reasons_before=(),
                        pile_showcases_before=(),
                    )
                    != replace(
                        terminal_item,
                        displays_before=(),
                        viewer_reasons_before=(),
                        pile_showcases_before=(),
                    )
                ):
                    if self._gui_ended and (
                        self._gui_ended_location is None
                        or not self._same_gui_run(self._gui_ended_location)
                    ):
                        return TerminalDrainOutcome.LIFETIME_CHANGED
                    return TerminalDrainOutcome.DIVERGED

                while True:
                    if self._stop_requested is not None and self._stop_requested():
                        return TerminalDrainOutcome.STOPPED
                    if self._diverged_reason is not None:
                        return TerminalDrainOutcome.DIVERGED
                    remaining = deadline - clock()
                    if remaining <= 0:
                        return TerminalDrainOutcome.PAUSED_OR_TIMEOUT
                    wait_ms = max(1, min(500, int(remaining * 1000)))
                    try:
                        if self._gui_long_poll_supported:
                            status = await self._gui_client.status(
                                wait_ready_after=-1,
                                timeout_ms=wait_ms,
                                request_timeout_seconds=remaining,
                            )
                            if isinstance(status, native.InvalidRequestReply):
                                self._gui_long_poll_supported = False
                                rem_after = deadline - clock()
                                if rem_after <= 0:
                                    return TerminalDrainOutcome.PAUSED_OR_TIMEOUT
                                status = await self._gui_client.status(
                                    request_timeout_seconds=rem_after
                                )
                        else:
                            status = await self._gui_client.status(
                                request_timeout_seconds=remaining
                            )
                    except ClientUnavailable:
                        return TerminalDrainOutcome.PAUSED_OR_TIMEOUT
                    if not isinstance(status, native.Status):
                        return TerminalDrainOutcome.PAUSED_OR_TIMEOUT
                    if status.location.run_id is None or not self._same_gui_run(status.location):
                        self._gui_ended = True
                        self._gui_ended_location = status.location
                        return TerminalDrainOutcome.LIFETIME_CHANGED
                    if status.input_readiness is native.InputReadiness.TERMINAL:
                        if terminal_item.shadow_after is None or not isinstance(
                            terminal_item.shadow_after.state, native.TerminalState
                        ):
                            await self._trigger_divergence(
                                "terminal_shadow_state_missing", terminal_item, None
                            )
                            return TerminalDrainOutcome.DIVERGED
                        gui_terminal = await self._read_gui_observation()
                        if (
                            gui_terminal is None
                            or not isinstance(gui_terminal.state, native.TerminalState)
                            or gui_terminal.state.result
                            is not terminal_item.shadow_after.state.result
                        ):
                            await self._trigger_divergence(
                                "terminal_result_mismatch", terminal_item, gui_terminal
                            )
                            return TerminalDrainOutcome.DIVERGED
                        return TerminalDrainOutcome.CONFIRMED_TERMINAL
                    rem_sleep = deadline - clock()
                    if rem_sleep <= 0:
                        return TerminalDrainOutcome.PAUSED_OR_TIMEOUT
                    if status.control_intent is native.ControlIntent.PAUSED:
                        await self._wait(min(0.1, rem_sleep))
                        continue
                    await self._wait(min(0.05, rem_sleep))
        except TimeoutError:
            return TerminalDrainOutcome.PAUSED_OR_TIMEOUT

    async def _fallback_to_direct_gui(self, reason: str) -> None:
        if self._mode is MirrorMode.SHADOW_AHEAD and (
            self._diverged_reason is not None or not self._pending_queue_empty()
        ):
            self._notify_divergence_once(reason, None, None)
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
        if self._mode is MirrorMode.SHADOW_AHEAD and (
            self._diverged_reason is not None or not self._pending_queue_empty()
        ):
            reason = self._diverged_reason or (
                "gui_lifetime_ended_before_drain"
                if self._gui_ended
                else "shadow_closed_before_drain"
            )
            self._notify_divergence_once(reason, None, None)
        task = self._mirror_task
        self._mirror_task = None
        shadow = self._shadow
        self._shadow = None
        try:
            await self._cancel_pending_spawn()
            await self._cancel_shadow_preview_task()
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            pile_task = self._active_pile_showcase_task
            self._active_pile_showcase_task = None
            if pile_task is not None and not pile_task.done():
                pile_task.cancel()
                with suppress(asyncio.CancelledError):
                    await pile_task
        finally:
            self._pending_items.clear()
            self._active_item = None
            self._pending_displays.clear()
            self._pending_viewer_reasons.clear()
            self._pending_pile_showcases.clear()
            self._drain_depth = 0
            self._queue_nonempty.clear()
            self._gui_idle.set()
            self._active_item_done.set()
            self._mirror_resume_gate.set()
            self._diverged_reason = None
            self._divergence_reported = False
            self._gui_paused_in_mirror = False
            self._confirmed_terminal_item = None
            self._batch_gate_pending = False
            self._settled_in_current_batch = False
            self._last_settled_step = None
            self._unloaded_room_shadow_node_id = None
            self._cached_shadow_obs = None
            self._corr = None
            self._last_activation_ref_map.clear()
            self._direct_batch_gui_to_shadow = None
            self._shadow_to_virtual_node.clear()
            self._virtual_to_shadow_node.clear()
            self._last_gui_location = None
            self._mode = MirrorMode.DIRECT_GUI
            if shadow is not None:
                await asyncio.shield(shadow.aclose())

    # ---- Helpers & Identity Virtualization ----

    def _can_preview_on_gui(self) -> bool:
        return (
            self._mode is MirrorMode.SHADOW_AHEAD
            and self._gui_idle.is_set()
            and not self._pending_items
            and self._active_item is None
            and not self._gui_paused_in_mirror
            and self._diverged_reason is None
            and not self._gui_ended
        )

    async def _read_gui_status(self) -> native.Status | GameReply[Admitted]:
        try:
            result = await self._gui_client.status()
        except ClientUnavailable as error:
            return GameReply[Admitted](outcome=IOFailure(reason=error.reason))
        if not isinstance(result, native.Status):
            return GameReply[Admitted](outcome=ReadFailure(message=result.error.message))
        return result

    async def _read_gui_observation(self) -> native.Observation | None:
        try:
            reply = await self._gui_client.state()
        except ClientUnavailable:
            return None
        if isinstance(reply, native.StateCompleted):
            return reply.observation
        return None

    @staticmethod
    def _route_to_location(route: native.RouteKey) -> native.Location:
        return native.Location(
            game_instance_id=route.game_instance_id,
            run_id=route.run_id,
            node_id=route.node_id,
            owner=route.owner,
        )

    def _cache_shadow_observation(self, observation: native.Observation) -> None:
        if observation.input_readiness in (
            native.InputReadiness.READY,
            native.InputReadiness.SELECTION,
            native.InputReadiness.TERMINAL,
        ):
            self._cached_shadow_obs = observation
        else:
            self._cached_shadow_obs = None

    def _cached_shadow_observation_for(
        self, shadow_route: native.RouteKey
    ) -> native.Observation | None:
        cached = self._cached_shadow_obs
        if (
            cached is not None
            and cached.location == self._route_to_location(shadow_route)
            and cached.input_readiness
            in (native.InputReadiness.READY, native.InputReadiness.SELECTION)
        ):
            return cached
        return None

    async def _admit_shadow_cached_or_live(self) -> tuple[GameReply[Admitted], bool]:
        assert self._shadow is not None
        cached = self._cached_shadow_obs
        if cached is not None and cached.input_readiness in (
            native.InputReadiness.READY,
            native.InputReadiness.SELECTION,
        ):
            try:
                status = await self._shadow.client.status()
            except ClientUnavailable as error:
                return GameReply[Admitted](outcome=IOFailure(reason=error.reason)), False
            if (
                isinstance(status, native.Status)
                and status.control_intent is native.ControlIntent.RUNNING
                and status.input_readiness is cached.input_readiness
                and status.location == cached.location
                and status.presentation is None
            ):
                return (
                    GameReply[Admitted](
                        outcome=Admitted(allowed=True),
                        observations=(cached,),
                    ),
                    True,
                )
            self._cached_shadow_obs = None
        reply = await self._shadow.live.admit()
        return reply, False

    async def _read_shadow_observation(self) -> native.Observation | None:
        if self._shadow is None:
            return None
        try:
            reply = await self._shadow.client.state()
        except ClientUnavailable:
            return None
        if isinstance(reply, native.StateCompleted):
            return reply.observation
        return None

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

    async def _resolve_preview_target(
        self, route: native.RouteKey, offer: str
    ) -> tuple[native.RouteKey, str] | None:
        existing = self._translate_preview_target(route, offer)
        if existing is not None:
            return existing
        if self._corr is None or self._shadow is None:
            return None
        shadow_obs = await self._read_shadow_observation()
        gui_obs = await self._read_gui_observation()
        if shadow_obs is None or gui_obs is None:
            return None
        match = self._corr.compare(
            shadow_obs,
            gui_obs,
            allow_unloaded_room=self._allow_unloaded_for(shadow_obs),
            commit=True,
        )
        if not match.matched:
            return None
        self._last_gui_location = gui_obs.location
        return self._translate_preview_target(route, offer)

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
            return GameReply[Inspected](outcome=Inspected(result=result), observations=observations)
        return GameReply[Inspected](
            outcome=self._virtualize_failure(reply.outcome), observations=observations
        )

    def _virtualize_settlement(
        self,
        reply: GameReply[Settlement],
        *,
        caller_step: native.NativeStep | None = None,
    ) -> GameReply[Settlement]:
        observations = self._virtualize_observations(reply.observations)
        if isinstance(reply.outcome, Settlement):
            updates: dict[str, object] = {
                "expected_route": self._virtualize_route(reply.outcome.request.expected_route)
            }
            if caller_step is not None:
                updates["step"] = caller_step
            request = reply.outcome.request.model_copy(update=updates)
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
