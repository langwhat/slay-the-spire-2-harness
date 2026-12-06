"""Logical game/control IO; native retries and waiting have one owner."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Protocol

from pydantic import Field

from sts2_harness.client import ClientUnavailable, ModClient
from sts2_harness.client import models as native
from sts2_harness.client.http import (
    CatalogResult,
    ClientFailureKind,
    InspectResult,
    RewardCloseResult,
    RewardOpenResult,
    StatusResult,
)
from sts2_harness.results import Reason, ReasonCode

_INPUT_READINESS_SECONDS = 10.0
_SETTLE_CONFIRMATION_SECONDS = 30.0
_LONG_POLL_MAX_MS = 5000
_LONG_POLL_MIN_ELAPSED_SECONDS = 0.05


class RunEndReason(StrEnum):
    TERMINAL = "terminal"
    RUN_CHANGED = "run_changed"
    NO_RUN = "no_run"


@dataclass(frozen=True, slots=True)
class RunEnded:
    reason: RunEndReason
    observation: native.Observation | None


class OperationKind(StrEnum):
    ADMIT = "admit"
    OBSERVE = "observe"
    INSPECT = "inspect"
    CATALOG = "catalog"
    SETTLE = "settle"
    PAUSE = "pause"
    PRESENT = "present"
    OPEN_CARD_REWARD = "open_card_reward"
    CLOSE_CARD_REWARD = "close_card_reward"


class Admit(native.WireModel):
    kind: Literal[OperationKind.ADMIT] = OperationKind.ADMIT


class Observe(native.WireModel):
    kind: Literal[OperationKind.OBSERVE] = OperationKind.OBSERVE


class Inspect(native.WireModel):
    kind: Literal[OperationKind.INSPECT] = OperationKind.INSPECT
    query: native.InspectQuery


class Catalog(native.WireModel):
    kind: Literal[OperationKind.CATALOG] = OperationKind.CATALOG
    request: native.CatalogRequest


class Settle(native.WireModel):
    kind: Literal[OperationKind.SETTLE] = OperationKind.SETTLE
    route: native.RouteKey
    step: native.NativeStep


class Pause(native.WireModel):
    kind: Literal[OperationKind.PAUSE] = OperationKind.PAUSE
    reason: Reason | None = None


class Present(native.WireModel):
    kind: Literal[OperationKind.PRESENT] = OperationKind.PRESENT
    route: native.RouteKey
    edges: tuple[native.PresentationEdge, ...]


class OpenCardReward(native.WireModel):
    kind: Literal[OperationKind.OPEN_CARD_REWARD] = OperationKind.OPEN_CARD_REWARD
    route: native.RouteKey
    offer: str


class CloseCardReward(native.WireModel):
    kind: Literal[OperationKind.CLOSE_CARD_REWARD] = OperationKind.CLOSE_CARD_REWARD
    route: native.RouteKey
    offer: str


type GameRequest = Annotated[
    Admit
    | Observe
    | Inspect
    | Catalog
    | Settle
    | Pause
    | Present
    | OpenCardReward
    | CloseCardReward,
    Field(discriminator="kind"),
]
type SettledReceipt = (
    native.ReceiptCompleted | native.ReceiptRejected | native.ReceiptFailed | native.ReceiptUnknown
)


class Admitted(native.WireModel):
    kind: Literal[OperationKind.ADMIT] = OperationKind.ADMIT
    allowed: bool


class Observed(native.WireModel):
    kind: Literal[OperationKind.OBSERVE] = OperationKind.OBSERVE
    observation: native.Observation


class Inspected(native.WireModel):
    kind: Literal[OperationKind.INSPECT] = OperationKind.INSPECT
    result: InspectResult


class Cataloged(native.WireModel):
    kind: Literal[OperationKind.CATALOG] = OperationKind.CATALOG
    result: CatalogResult


class Settlement(native.WireModel):
    kind: Literal[OperationKind.SETTLE] = OperationKind.SETTLE
    request: native.StepRequest
    receipt: SettledReceipt | None


class Resumed(native.WireModel):
    kind: Literal[OperationKind.PAUSE] = OperationKind.PAUSE
    observation: native.Observation


class Presented(native.WireModel):
    kind: Literal[OperationKind.PRESENT] = OperationKind.PRESENT
    request: native.PresentRequest
    receipt: (
        native.PresentationCompleted
        | native.PresentationRejected
        | native.InvalidRequestReply
        | None
    )


class CardRewardOpened(native.WireModel):
    kind: Literal[OperationKind.OPEN_CARD_REWARD] = OperationKind.OPEN_CARD_REWARD
    result: RewardOpenResult


class CardRewardClosed(native.WireModel):
    kind: Literal[OperationKind.CLOSE_CARD_REWARD] = OperationKind.CLOSE_CARD_REWARD
    result: RewardCloseResult


class FailureKind(StrEnum):
    IO = "io"
    READ = "read"
    CONTROL = "control"
    LIFETIME = "lifetime"
    STOPPED = "stopped"


class IOFailure(native.WireModel):
    kind: Literal[FailureKind.IO] = FailureKind.IO
    reason: ClientFailureKind


class ReadFailure(native.WireModel):
    kind: Literal[FailureKind.READ] = FailureKind.READ
    message: str


class ControlFailure(native.WireModel):
    kind: Literal[FailureKind.CONTROL] = FailureKind.CONTROL
    reason: Reason


class LifetimeEnded(native.WireModel):
    kind: Literal[FailureKind.LIFETIME] = FailureKind.LIFETIME
    location: native.Location | None


class Stopped(native.WireModel):
    kind: Literal[FailureKind.STOPPED] = FailureKind.STOPPED


type GameSuccess = Annotated[
    Admitted
    | Observed
    | Inspected
    | Cataloged
    | Settlement
    | Resumed
    | Presented
    | CardRewardOpened
    | CardRewardClosed,
    Field(discriminator="kind"),
]
type GameFailure = Annotated[
    IOFailure | ReadFailure | ControlFailure | LifetimeEnded | Stopped, Field(discriminator="kind")
]


class Endpoint(StrEnum):
    STATE = "state"
    STATUS = "status"
    INSPECT = "inspect"
    CATALOG = "catalog"
    SUBMIT = "submit"
    CONTROL = "control"
    VERIFY_PRESENTATION = "verify_presentation"
    PRESENT = "present"
    OPEN_CARD_REWARD = "open_card_reward"
    CLOSE_CARD_REWARD = "close_card_reward"


type NativeReply = (
    native.Status
    | native.StateCompleted
    | native.ReadError
    | InspectResult
    | CatalogResult
    | native.StepReceipt
    | native.ControlReply
    | native.ControlFailed
    | native.PresentationPending
    | native.PresentationRejected
    | native.PresentationVerificationCompleted
    | native.PresentationCompleted
    | RewardOpenResult
    | RewardCloseResult
    | IOFailure
)


class NativeAttempt(native.WireModel):
    endpoint: Endpoint
    reply: NativeReply


class GameReply[T](native.WireModel):
    outcome: T | GameFailure
    observations: tuple[native.Observation, ...] = ()


class NativeAudit(Protocol):
    def submitting(self, operation_id: str) -> None: ...
    def received(self, attempt: NativeAttempt) -> None: ...


class GameIO(Protocol):
    @property
    def card_reward_preview_enabled(self) -> bool: ...
    def pending_card_reward_open(self) -> tuple[native.RouteKey, str] | None: ...
    def start_open_card_reward(self, route: native.RouteKey, offer: str) -> None: ...
    async def cancel_open_card_reward(self) -> None: ...
    async def admit(self) -> GameReply[Admitted]: ...
    async def observe(self) -> GameReply[Observed]: ...
    async def inspect(self, query: native.InspectQuery) -> GameReply[Inspected]: ...
    async def catalog(self, request: native.CatalogRequest) -> GameReply[Cataloged]: ...
    async def settle(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> GameReply[Settlement]: ...
    async def pause_until_resumed(self, reason: Reason | None) -> GameReply[Resumed]: ...
    async def present(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> GameReply[Presented]: ...
    async def open_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardOpened]: ...
    async def close_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardClosed]: ...


class SessionStopped(Exception):
    """The backend stopped at a complete execution boundary."""


class GameReadError(Exception):
    pass


class ControlWriteError(Exception):
    def __init__(self, reason: Reason) -> None:
        self.reason = reason
        super().__init__(reason.message)


class GameLifetimeEnded(Exception):
    def __init__(self, location: native.Location | None) -> None:
        self.location = location
        super().__init__("The bound run has ended or changed.")


def unwrap[T](reply: GameReply[T]) -> T:
    outcome = reply.outcome
    if isinstance(outcome, IOFailure):
        raise ClientUnavailable(outcome.reason)
    if isinstance(outcome, ReadFailure):
        raise GameReadError(outcome.message)
    if isinstance(outcome, ControlFailure):
        raise ControlWriteError(outcome.reason)
    if isinstance(outcome, Stopped):
        raise SessionStopped
    if isinstance(outcome, LifetimeEnded):
        raise GameLifetimeEnded(outcome.location)
    return outcome


class LiveGame:
    def __init__(
        self,
        client: ModClient,
        *,
        namespace: str,
        audit: NativeAudit | None = None,
        game_instance_id: str,
        run_id: str,
        wait_for_start: bool = False,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
        stop_requested: Callable[[], bool] | None = None,
        on_status: Callable[[native.Status, bool], None] | None = None,
        settle_confirmation_seconds: float | None = None,
        present_card_rewards: bool = False,
        event_driven_settle: bool = True,
    ) -> None:
        if not namespace:
            raise ValueError("A game session namespace is required.")
        self._client = client
        self._audit = audit
        self._namespace = namespace
        self._step_number = 0
        self._presentation_number = 0
        self._game_instance_id = game_instance_id
        self._run_id = run_id
        self._wait_for_start = wait_for_start
        self._wait = wait
        self._stop_requested = stop_requested
        self._on_status = on_status
        self._present_card_rewards = present_card_rewards
        self._long_poll_supported = event_driven_settle
        self._prefetched_reward_open: (
            tuple[native.RouteKey, str, list[bool], asyncio.Task[RewardOpenResult]] | None
        ) = None
        self._settle_confirmation_seconds = (
            _SETTLE_CONFIRMATION_SECONDS
            if settle_confirmation_seconds is None
            else settle_confirmation_seconds
        )
        self._observations: list[native.Observation] = []
        self._inflight = False
        self._presentation_verifications: set[str] = set()
        self._unresolved_presentation: str | None = None

    @property
    def card_reward_preview_enabled(self) -> bool:
        return self._present_card_rewards

    def pending_card_reward_open(self) -> tuple[native.RouteKey, str] | None:
        prefetched = self._prefetched_reward_open
        if prefetched is None:
            return None
        route, offer, started, task = prefetched
        if started[0] or task.done():
            return route, offer
        return None

    def start_open_card_reward(self, route: native.RouteKey, offer: str) -> None:
        if not self._present_card_rewards:
            return
        previous = self._prefetched_reward_open
        if previous is not None and not previous[2][0] and not previous[3].done():
            previous[3].cancel()
        started = [False]

        async def dispatch() -> RewardOpenResult:
            started[0] = True
            return await self._client.open_card_reward(route, offer)

        task: asyncio.Task[RewardOpenResult] = asyncio.create_task(dispatch())
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        self._prefetched_reward_open = (route, offer, started, task)

    async def wait_prefetched_card_reward_open(self, route: native.RouteKey, offer: str) -> None:
        """Await in-flight prefetched HTTP completion without recording or consuming it."""
        prefetched = self._prefetched_reward_open
        if prefetched is None or prefetched[0] != route or prefetched[1] != offer:
            return
        task = prefetched[3]
        try:
            await asyncio.shield(task)
        except ClientUnavailable:
            return

    async def _drain_prefetched_reward_open(self) -> bool:
        prefetched = self._prefetched_reward_open
        if prefetched is None:
            return False
        _, _, started, task = prefetched
        current = asyncio.current_task()
        cancels_before = current.cancelling() if current is not None else 0
        cancelled = False
        try:
            if not started[0] and not task.done():
                task.cancel()
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        if not task.done() or (
                            current is not None and current.cancelling() > cancels_before
                        ):
                            cancelled = True
                    except ClientUnavailable:
                        break
                return cancelled
            # Once HTTP dispatch began, wait for it to finish rather than leaving an orphan
            # mutation.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
                except ClientUnavailable:
                    break
            if not task.cancelled():
                task.exception()
            return cancelled
        finally:
            if task.done() and self._prefetched_reward_open is prefetched:
                self._prefetched_reward_open = None

    async def cancel_open_card_reward(self) -> None:
        await self._drain_prefetched_reward_open()

    async def admit(self) -> GameReply[Admitted]:
        return await self._run(self._admission_result)

    async def _admission_result(self) -> Admitted:
        allowed = await self._admit()
        if allowed:
            await self._fresh_observation()
        return Admitted(allowed=allowed)

    async def observe(self) -> GameReply[Observed]:
        return await self._run(self._observation_result)

    async def _observation_result(self) -> Observed:
        return Observed(observation=await self._observe())

    async def inspect(self, query: native.InspectQuery) -> GameReply[Inspected]:
        return await self._run(lambda: self._inspection_result(query))

    async def _inspection_result(self, query: native.InspectQuery) -> Inspected:
        return Inspected(result=await self._inspect(query))

    async def catalog(self, request: native.CatalogRequest) -> GameReply[Cataloged]:
        return await self._run(lambda: self._catalog_result(request))

    async def _catalog_result(self, request: native.CatalogRequest) -> Cataloged:
        return Cataloged(
            result=await self._attempt(Endpoint.CATALOG, self._client.catalog(request))
        )

    async def settle(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> GameReply[Settlement]:
        return await self._run(lambda: self._settlement_result(route, step))

    async def _settlement_result(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> Settlement:
        if self._unresolved_presentation is not None:
            await self._ensure_presentation(await self._status())
        self._step_number += 1
        submission = native.StepRequest(
            operation_id=f"{self._namespace}:{self._step_number}", expected_route=route, step=step
        )
        if self._audit is not None:
            self._audit.submitting(submission.operation_id)
        return Settlement(request=submission, receipt=await self._settle(submission))

    async def pause_until_resumed(self, reason: Reason | None) -> GameReply[Resumed]:
        return await self._run(lambda: self._resume_result(reason))

    async def present(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> GameReply[Presented]:
        return await self._run(lambda: self._presentation_result(route, edges))

    async def open_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardOpened]:
        return await self._run(lambda: self._open_card_reward_result(route, offer))

    async def close_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardClosed]:
        return await self._run(lambda: self._close_card_reward_result(route, offer))

    async def _open_card_reward_result(
        self, route: native.RouteKey, offer: str
    ) -> CardRewardOpened:
        prefetched = self._prefetched_reward_open
        if prefetched is not None and prefetched[0] == route and prefetched[1] == offer:
            active = prefetched
        else:
            if prefetched is not None and await self._drain_prefetched_reward_open():
                raise asyncio.CancelledError
            started = [False]

            async def dispatch() -> RewardOpenResult:
                started[0] = True
                return await self._client.open_card_reward(route, offer)

            task: asyncio.Task[RewardOpenResult] = asyncio.create_task(dispatch())
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            active = (route, offer, started, task)
            self._prefetched_reward_open = active
        try:
            result = await self._attempt(Endpoint.OPEN_CARD_REWARD, asyncio.shield(active[3]))
            return CardRewardOpened(result=result)
        finally:
            if active[3].done() and self._prefetched_reward_open is active:
                self._prefetched_reward_open = None

    async def _close_card_reward_result(
        self, route: native.RouteKey, offer: str
    ) -> CardRewardClosed:
        result = await self._attempt(
            Endpoint.CLOSE_CARD_REWARD, self._client.close_card_reward(route, offer)
        )
        return CardRewardClosed(result=result)

    async def _presentation_result(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> Presented:
        self._presentation_number += 1
        request = native.PresentRequest(
            operation_id=f"{self._namespace}:presentation:{self._presentation_number}",
            expected_route=route,
            edges=edges,
        )
        if self._unresolved_presentation is not None:
            return Presented(request=request, receipt=None)
        if self._audit is not None:
            self._audit.submitting(request.operation_id)
        receipt = await self._present(request)
        if receipt is None or (
            isinstance(receipt, native.PresentationCompleted)
            and receipt.gate is native.PresentationGate.LOCKED
        ):
            self._unresolved_presentation = request.operation_id
        return Presented(request=request, receipt=receipt)

    async def _resume_result(self, reason: Reason | None) -> Resumed:
        return Resumed(observation=await self._pause_until_resumed(reason))

    async def _run[T](self, operation: Callable[[], Awaitable[T]]) -> GameReply[T]:
        if self._inflight:
            raise RuntimeError("Game operations must be sequential.")
        self._inflight = True
        self._observations = []
        try:
            outcome: T | GameFailure
            try:
                outcome = await operation()
            except ClientUnavailable as error:
                outcome = IOFailure(reason=error.reason)
            except GameReadError as error:
                outcome = ReadFailure(message=str(error))
            except ControlWriteError as error:
                outcome = ControlFailure(reason=error.reason)
            except SessionStopped:
                outcome = Stopped()
            except GameLifetimeEnded as error:
                outcome = LifetimeEnded(location=error.location)
            return GameReply[T](
                outcome=outcome,
                observations=tuple(self._observations),
            )
        finally:
            self._inflight = False

    async def _attempt[T: NativeReply](self, endpoint: Endpoint, response: Awaitable[T]) -> T:
        try:
            reply = await response
        except ClientUnavailable as error:
            self._received(NativeAttempt(endpoint=endpoint, reply=IOFailure(reason=error.reason)))
            raise
        self._received(NativeAttempt(endpoint=endpoint, reply=reply))
        if isinstance(reply, native.StateCompleted):
            self._observations.append(reply.observation)
        elif (
            isinstance(
                reply, (native.InspectCompleted, native.InspectRejected, native.InspectFailed)
            )
            and reply.observation is not None
        ):
            self._observations.append(reply.observation)
        return reply

    def _received(self, attempt: NativeAttempt) -> None:
        if self._audit is not None:
            self._audit.received(attempt)

    async def _observe(self) -> native.Observation:
        result = await self._attempt(Endpoint.STATE, self._client.state())
        if isinstance(result, native.ReadError) and result.error.code is native.ErrorCode.NO_RUN:
            raise GameLifetimeEnded(None)
        if not isinstance(result, native.StateCompleted):
            raise GameReadError(result.error.message)
        return result.observation

    async def _inspect(self, query: native.InspectQuery) -> InspectResult:
        result = await self._attempt(Endpoint.INSPECT, self._client.inspect(query))
        return result

    async def _status(
        self,
        *,
        waiting: bool = False,
        wait_op: str | None = None,
        wait_ready_after: int | None = None,
        timeout_ms: int | None = None,
    ) -> native.Status:
        result, _ = await self._status_timed(
            waiting=waiting,
            wait_op=wait_op,
            wait_ready_after=wait_ready_after,
            timeout_ms=timeout_ms,
        )
        return result

    async def _status_timed(
        self,
        *,
        waiting: bool = False,
        wait_op: str | None = None,
        wait_ready_after: int | None = None,
        timeout_ms: int | None = None,
        deadline: float | None = None,
        notify_any_run: bool = False,
    ) -> tuple[native.Status, float]:
        clock = asyncio.get_running_loop().time
        use_long_poll = self._long_poll_supported and (
            wait_op is not None or wait_ready_after is not None
        )
        started = clock()
        remaining = None if deadline is None else deadline - started
        if remaining is not None and remaining <= 0:
            self._received(
                NativeAttempt(
                    endpoint=Endpoint.STATUS,
                    reply=IOFailure(reason=ClientFailureKind.TIMEOUT),
                )
            )
            raise ClientUnavailable(ClientFailureKind.TIMEOUT)

        async def fetch() -> tuple[StatusResult, float]:
            if use_long_poll:
                bounded_ms = timeout_ms
                if remaining is not None:
                    rem_ms = max(1, min(_LONG_POLL_MAX_MS, int(remaining * 1000)))
                    bounded_ms = rem_ms if bounded_ms is None else min(bounded_ms, rem_ms)
                req_timeout = (
                    min(remaining, (bounded_ms or _LONG_POLL_MAX_MS) / 1000.0 + 2.0)
                    if remaining is not None
                    else None
                )
                try:
                    raw = await self._client.status(
                        wait_op=wait_op,
                        wait_ready_after=wait_ready_after,
                        timeout_ms=bounded_ms,
                        request_timeout_seconds=req_timeout,
                    )
                except ClientUnavailable as error:
                    self._received(
                        NativeAttempt(
                            endpoint=Endpoint.STATUS,
                            reply=IOFailure(reason=error.reason),
                        )
                    )
                    raise
                if isinstance(raw, native.InvalidRequestReply):
                    # Older Mod rejecting query parameters on /status: downgrade to plain polling.
                    self._long_poll_supported = False
                    fallback_timeout = None if deadline is None else deadline - clock()
                    if fallback_timeout is not None and fallback_timeout <= 0:
                        self._received(
                            NativeAttempt(
                                endpoint=Endpoint.STATUS,
                                reply=IOFailure(reason=ClientFailureKind.TIMEOUT),
                            )
                        )
                        raise ClientUnavailable(ClientFailureKind.TIMEOUT)
                    downgraded = await self._attempt(
                        Endpoint.STATUS,
                        self._client.status(request_timeout_seconds=fallback_timeout),
                    )
                    return downgraded, 0.0
                self._received(NativeAttempt(endpoint=Endpoint.STATUS, reply=raw))
                return raw, clock() - started
            plain = await self._attempt(
                Endpoint.STATUS,
                self._client.status(request_timeout_seconds=remaining),
            )
            return plain, 0.0

        if remaining is not None:
            try:
                async with asyncio.timeout(remaining):
                    result, elapsed = await fetch()
            except TimeoutError:
                self._received(
                    NativeAttempt(
                        endpoint=Endpoint.STATUS,
                        reply=IOFailure(reason=ClientFailureKind.TIMEOUT),
                    )
                )
                raise ClientUnavailable(ClientFailureKind.TIMEOUT) from None
        else:
            result, elapsed = await fetch()

        if not isinstance(result, native.Status):
            raise GameReadError(result.error.message)
        if self._on_status is not None and (notify_any_run or self._same_run(result.location)):
            self._on_status(result, waiting)
        return result, elapsed

    def _same_run(self, location: native.Location) -> bool:
        return (
            location.game_instance_id == self._game_instance_id and location.run_id == self._run_id
        )

    def _check_stop(self) -> None:
        if self._stop_requested is not None and self._stop_requested():
            raise SessionStopped

    async def _admit(self) -> bool:
        clock = asyncio.get_running_loop().time
        waiting_since = clock()
        wait_ready = False
        last_readiness = native.InputReadiness.BUSY
        while True:
            self._check_stop()
            readiness_deadline = waiting_since + _INPUT_READINESS_SECONDS
            if wait_ready:
                remaining = readiness_deadline - clock()
                if remaining <= 0:
                    raise GameReadError(
                        f"Native input stayed {last_readiness.value} while running."
                    )
                try:
                    if self._long_poll_supported:
                        timeout_ms = max(1, min(_LONG_POLL_MAX_MS, int(remaining * 1000)))
                        status, elapsed = await self._status_timed(
                            waiting=True,
                            wait_ready_after=-1,
                            timeout_ms=timeout_ms,
                            deadline=readiness_deadline,
                        )
                    else:
                        status, elapsed = await self._status_timed(
                            waiting=True,
                            deadline=readiness_deadline,
                        )
                except ClientUnavailable as error:
                    if error.reason is ClientFailureKind.TIMEOUT and clock() >= readiness_deadline:
                        raise GameReadError(
                            f"Native input stayed {last_readiness.value} while running."
                        ) from None
                    raise
            else:
                remaining = readiness_deadline - clock()
                if remaining <= 0:
                    raise GameReadError(
                        f"Native input stayed {last_readiness.value} while running."
                    )
                status, elapsed = await self._status_timed(
                    waiting=True,
                    deadline=readiness_deadline,
                )
            last_readiness = status.input_readiness
            status = await self._ensure_presentation(status)
            if status.location.run_id is None:
                raise GameLifetimeEnded(status.location)
            if (
                not self._same_run(status.location)
                or status.input_readiness is native.InputReadiness.TERMINAL
            ):
                return True
            if status.control_intent is native.ControlIntent.PAUSED:
                if not self._wait_for_start:
                    return False
                waiting_since = clock()
                wait_ready = False
                await self._wait(1.0)
                continue
            if status.input_readiness in (
                native.InputReadiness.READY,
                native.InputReadiness.SELECTION,
            ):
                return True
            remaining_after = readiness_deadline - clock()
            if remaining_after <= 0:
                raise GameReadError(
                    f"Native input stayed {status.input_readiness.value} while running."
                )
            if not wait_ready and self._long_poll_supported:
                # Immediately transition into long-poll without burning 100ms first.
                wait_ready = True
                continue
            was_long_poll = wait_ready and self._long_poll_supported
            wait_ready = True
            if not was_long_poll or elapsed < _LONG_POLL_MIN_ELAPSED_SECONDS:
                await self._wait(min(0.1, remaining_after))

    async def _fresh_observation(self) -> native.Observation:
        observation = await self._observe()
        clock = asyncio.get_running_loop().time
        deadline = clock() + _INPUT_READINESS_SECONDS
        while (
            self._same_run(observation.location)
            and observation.state.phase is not native.Phase.TERMINAL
            and observation.input_readiness
            not in (
                native.InputReadiness.READY,
                native.InputReadiness.SELECTION,
            )
        ):
            self._check_stop()
            remaining = deadline - clock()
            if remaining <= 0:
                raise GameReadError(
                    f"Native input stayed {observation.input_readiness.value} after admission."
                )
            try:
                if self._long_poll_supported:
                    timeout_ms = max(1, min(_LONG_POLL_MAX_MS, int(remaining * 1000)))
                    status, elapsed = await self._status_timed(
                        wait_ready_after=observation.stamp.observation_sequence,
                        timeout_ms=timeout_ms,
                        deadline=deadline,
                    )
                else:
                    await self._wait(min(0.1, remaining))
                    status, elapsed = await self._status_timed(deadline=deadline)
            except ClientUnavailable as error:
                if error.reason is ClientFailureKind.TIMEOUT and clock() >= deadline:
                    raise GameReadError(
                        f"Native input stayed {observation.input_readiness.value} after admission."
                    ) from None
                raise
            status = await self._ensure_presentation(status)
            if status.location.run_id is None:
                raise GameLifetimeEnded(status.location)
            if not self._same_run(status.location):
                return await self._observe()
            if status.input_readiness in (
                native.InputReadiness.BUSY,
                native.InputReadiness.UNAVAILABLE,
            ):
                remaining_after = deadline - clock()
                if remaining_after <= 0:
                    raise GameReadError(
                        f"Native input stayed {status.input_readiness.value} after admission."
                    )
                if self._long_poll_supported and elapsed < _LONG_POLL_MIN_ELAPSED_SECONDS:
                    await self._wait(min(0.1, remaining_after))
                continue
            observe_remaining = deadline - clock()
            if observe_remaining <= 0:
                raise GameReadError(
                    f"Native input stayed {observation.input_readiness.value} after admission."
                )
            try:
                async with asyncio.timeout(observe_remaining):
                    observation = await self._observe()
            except TimeoutError:
                raise GameReadError(
                    f"Native input stayed {observation.input_readiness.value} after admission."
                ) from None
            if (
                clock() >= deadline
                and self._same_run(observation.location)
                and observation.state.phase is not native.Phase.TERMINAL
                and observation.input_readiness
                not in (native.InputReadiness.READY, native.InputReadiness.SELECTION)
            ):
                raise GameReadError("Native input and observation did not agree after admission.")
            remaining_after = deadline - clock()
            if (
                self._long_poll_supported
                and observation.input_readiness
                not in (native.InputReadiness.READY, native.InputReadiness.SELECTION)
                and elapsed < _LONG_POLL_MIN_ELAPSED_SECONDS
                and remaining_after > 0
            ):
                await self._wait(min(0.1, remaining_after))
        return observation

    async def _ensure_presentation(
        self, status: native.Status, *, retry_verification: bool = False
    ) -> native.Status:
        presentation = status.presentation
        if self._unresolved_presentation is not None and (
            presentation is None or presentation.operation_id != self._unresolved_presentation
        ):
            raise GameReadError("The current map presentation could not be confirmed.")
        if presentation is None:
            return status
        if presentation.phase is native.PresentationPhase.RESTORED:
            self._unresolved_presentation = None
            return status
        operation_id = presentation.operation_id
        deadline = asyncio.get_running_loop().time() + 10.0
        while presentation.phase in (
            native.PresentationPhase.RUNNING,
            native.PresentationPhase.VERIFYING,
        ):
            self._check_stop()
            if asyncio.get_running_loop().time() >= deadline:
                raise GameReadError(
                    "The map presentation is still active; native input remains locked."
                )
            await self._wait(0.1)
            status = await self._status()
            if status.presentation is None or status.presentation.operation_id != operation_id:
                raise GameReadError("The current map presentation could not be confirmed.")
            presentation = status.presentation
        if presentation.phase is native.PresentationPhase.RESTORED:
            self._unresolved_presentation = None
            return status
        if operation_id in self._presentation_verifications and not retry_verification:
            raise GameReadError("Map restoration remains unconfirmed; native input is locked.")
        location = status.location
        if location.run_id is None or location.node_id is None or location.owner is None:
            raise GameReadError("The original map presentation location is unavailable.")
        self._presentation_verifications.add(operation_id)
        request = native.VerifyPresentationRequest(
            operation_id=operation_id,
            expected_route=native.RouteKey(
                game_instance_id=location.game_instance_id,
                run_id=location.run_id,
                node_id=location.node_id,
                owner=location.owner,
            ),
        )
        reply = await self._attempt(
            Endpoint.VERIFY_PRESENTATION, self._client.verify_presentation(request)
        )
        if (
            not isinstance(
                reply, (native.PresentationPending, native.PresentationVerificationCompleted)
            )
            or reply.operation_id != operation_id
        ):
            raise GameReadError("Map restoration could not be confirmed; native input is locked.")
        while True:
            if asyncio.get_running_loop().time() >= deadline:
                raise GameReadError(
                    "Map restoration verification did not settle; native input is locked."
                )
            status = await self._status()
            presentation = status.presentation
            if presentation is None or presentation.operation_id != operation_id:
                raise GameReadError("The current map presentation could not be confirmed.")
            if isinstance(reply, native.PresentationVerificationCompleted) and (
                presentation.restoration is not reply.restoration
                or presentation.gate is not reply.gate
            ):
                raise GameReadError("Map restoration response and status disagree.")
            if presentation.phase is native.PresentationPhase.RESTORED:
                self._unresolved_presentation = None
                return status
            if presentation.phase is native.PresentationPhase.SETTLED_UNVERIFIED:
                raise GameReadError("Map restoration remains unconfirmed; native input is locked.")
            if presentation.phase is not native.PresentationPhase.VERIFYING:
                raise GameReadError("The current map verification could not be confirmed.")
            await self._wait(0.1)

    async def _pause_until_resumed(self, reason: Reason | None) -> native.Observation:
        """Write Pause, await explicit Start, then refresh; a dead run raises GameLifetimeEnded."""
        clock = asyncio.get_running_loop().time
        while True:
            await self._pause()
            resume_deadline: float | None = None
            while True:
                self._check_stop()
                try:
                    status = await self._status(waiting=True)
                except (ClientUnavailable, GameReadError):
                    if resume_deadline is not None and clock() >= resume_deadline:
                        break
                    await self._wait(1.0)
                    continue
                if (
                    not self._same_run(status.location)
                    or status.input_readiness is native.InputReadiness.TERMINAL
                ):
                    raise GameLifetimeEnded(status.location)
                if status.control_intent is native.ControlIntent.RUNNING:
                    if resume_deadline is None:
                        resume_deadline = clock() + _INPUT_READINESS_SECONDS
                    try:
                        await self._ensure_presentation(status, retry_verification=True)
                    except (ClientUnavailable, GameReadError):
                        break
                    try:
                        observation = await self._fresh_observation()
                    except (ClientUnavailable, GameReadError):
                        if clock() >= resume_deadline:
                            break
                        await self._wait(1.0)
                        continue
                    if (
                        not self._same_run(observation.location)
                        or observation.state.phase is native.Phase.TERMINAL
                    ):
                        raise GameLifetimeEnded(observation.location)
                    return observation
                resume_deadline = None
                await self._wait(1.0)

    async def _pause(self) -> None:
        while True:
            self._check_stop()
            try:
                result = await self._attempt(
                    Endpoint.CONTROL, self._client.control(native.ControlIntent.PAUSED)
                )
            except ClientUnavailable as error:
                if error.reason not in (ClientFailureKind.CONNECTION, ClientFailureKind.TIMEOUT):
                    raise ControlWriteError(
                        Reason(
                            code=ReasonCode.CONTROL_UNAVAILABLE,
                            message=f"Pause could not be confirmed: {error}",
                        )
                    ) from error
                while True:
                    self._check_stop()
                    await self._wait(1.0)
                    try:
                        status = await self._status()
                    except (ClientUnavailable, GameReadError):
                        continue
                    if (
                        not self._same_run(status.location)
                        or status.input_readiness is native.InputReadiness.TERMINAL
                    ):
                        raise GameLifetimeEnded(status.location) from error
                    break
                continue
            if not isinstance(result, native.ControlReply):
                raise ControlWriteError(
                    Reason(
                        code=ReasonCode.CONTROL_UNAVAILABLE,
                        message=result.error.message,
                    )
                )
            if result.mode is not native.ControlIntent.PAUSED:
                raise ControlWriteError(
                    Reason(
                        code=ReasonCode.CONTROL_UNAVAILABLE,
                        message="The Mod did not confirm the requested Pause control intent.",
                    )
                )
            break

    async def _settle(self, request: native.StepRequest) -> SettledReceipt | None:
        try:
            reply = await self._attempt(Endpoint.SUBMIT, self._client.submit(request))
        except ClientUnavailable:
            reply = None
        clock = asyncio.get_running_loop().time
        confirmation_deadline = clock() + self._settle_confirmation_seconds
        if isinstance(reply, native.InvalidRequestReply):
            return native.ReceiptRejected(
                operation_id=request.operation_id,
                status=native.ResultStatus.REJECTED,
                error=reply.error,
            )
        if isinstance(reply, native.TechnicalError):
            reply = None
        if reply is not None and reply.operation_id != request.operation_id:
            reply = None
        if reply is not None and not isinstance(reply, native.ReceiptPending):
            return reply
        while True:
            remaining = confirmation_deadline - clock()
            if remaining <= 0:
                return None
            timeout_ms = max(1, min(_LONG_POLL_MAX_MS, int(remaining * 1000)))
            try:
                status, elapsed = await self._status_timed(
                    wait_op=request.operation_id,
                    timeout_ms=timeout_ms,
                    deadline=confirmation_deadline,
                    notify_any_run=True,
                )
            except (ClientUnavailable, GameReadError):
                return None
            receipt = status.receipt
            if receipt is None or receipt.operation_id != request.operation_id:
                return None
            if not isinstance(receipt, native.ReceiptPending):
                return receipt
            if not self._long_poll_supported or elapsed < _LONG_POLL_MIN_ELAPSED_SECONDS:
                wait_remaining = confirmation_deadline - clock()
                if wait_remaining <= 0:
                    return None
                await self._wait(min(0.1, wait_remaining))

    async def _present(
        self, request: native.PresentRequest
    ) -> (
        native.PresentationCompleted
        | native.PresentationRejected
        | native.InvalidRequestReply
        | None
    ):
        try:
            reply = await self._attempt(Endpoint.PRESENT, self._client.present(request))
        except ClientUnavailable:
            reply = None
        if isinstance(reply, native.InvalidRequestReply):
            return reply
        if (
            isinstance(reply, native.PresentationRejected)
            and reply.operation_id == request.operation_id
        ):
            return reply
        terminal = (
            reply
            if isinstance(reply, native.PresentationCompleted)
            and reply.operation_id == request.operation_id
            else None
        )
        clock = asyncio.get_running_loop().time
        deadline = clock() + 10.0
        while True:
            remaining = deadline - clock()
            if remaining <= 0:
                break
            self._check_stop()
            try:
                if self._long_poll_supported:
                    timeout_ms = max(1, min(500, int(remaining * 1000)))
                    status, elapsed = await self._status_timed(
                        wait_ready_after=-1,
                        timeout_ms=timeout_ms,
                        deadline=deadline,
                    )
                else:
                    status, elapsed = await self._status_timed(deadline=deadline)
            except (ClientUnavailable, GameReadError):
                return None
            self._check_stop()
            presentation = status.presentation
            if presentation is None or presentation.operation_id != request.operation_id:
                return None
            if presentation.phase in (
                native.PresentationPhase.RESTORED,
                native.PresentationPhase.SETTLED_UNVERIFIED,
            ):
                resolved = native.PresentationCompleted.model_validate(
                    {
                        "operation_id": request.operation_id,
                        "status": native.ResultStatus.COMPLETED,
                        "drawing": presentation.drawing,
                        "restoration": presentation.restoration,
                        "gate": presentation.gate,
                    }
                )
                if terminal is not None and resolved != terminal:
                    return None
                return resolved
            remaining_after = deadline - clock()
            if remaining_after <= 0:
                break
            if not self._long_poll_supported or elapsed < _LONG_POLL_MIN_ELAPSED_SECONDS:
                await self._wait(min(0.1, remaining_after))
        return None
