"""Own external gameplay resources independently of built-in roles and histories."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from types import TracebackType
from typing import Self
from uuid import uuid4

from pydantic import MISSING

from sts2_harness.client import ClientFailureKind, ClientUnavailable, ModClient
from sts2_harness.client import models as native
from sts2_harness.decisions import ActionDecision, ActionProposal, ActTask, DecisionTask
from sts2_harness.diagnostics import Diagnostics, Event, EventKind, ExceptionDetails, Lifecycle
from sts2_harness.entry_materials import EntryMaterials, MaterialContext, entry_materials
from sts2_harness.execution import Execution, RouteChanged
from sts2_harness.execution import Rejected as UnitRejected
from sts2_harness.execution.recovery import DecisionInterrupted
from sts2_harness.game import Endpoint, GameLifetimeEnded, GameReadError, LiveGame
from sts2_harness.knowledge import Documents, MaterialRole
from sts2_harness.llm.messages import ToolCall
from sts2_harness.material_text import MaterialUnavailable
from sts2_harness.notes import Notes
from sts2_harness.raw import ExternalGuidance, RawResult, render
from sts2_harness.results import (
    ActionToolResult,
    ExecutionResult,
    Failed,
    QueryToolResult,
    Reason,
    ReasonCode,
    Rejected,
    Suggestion,
)
from sts2_harness.shop_review import review_shop_proposal
from sts2_harness.tools import QueryView, ToolCatalog, ToolName


class GuidanceMode(StrEnum):
    ALL = "all"
    SAME_ROLE = "same_role"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class ExternalReply:
    result: RawResult
    route: native.Location | None
    shop_reviewed_node: native.Location | None = None
    terminal_observation: native.Observation | None = None


def _empty_order() -> dict[str, int]:
    return {}


@dataclass(frozen=True, slots=True)
class ExternalRun:
    identity: tuple[str, str]
    execution: Execution
    run_tools: ToolCatalog
    combat_tools: ToolCatalog
    documents: Documents | None = None
    document_order: dict[str, int] = field(default_factory=_empty_order)
    ascension: int | None = None


class _SubmittedDecision:
    def __init__(self, proposal: ActionProposal) -> None:
        self._proposal = proposal
        self.feedback: ActionToolResult | None = None

    async def decide(self, task: DecisionTask, observation: native.Observation) -> ActionDecision:
        return ActionDecision(self._proposal)

    async def accept(self, outcome: ExecutionResult) -> None:
        assert isinstance(outcome, ActionToolResult)
        self.feedback = outcome


class ExternalBackend:
    def __init__(
        self,
        client: ModClient,
        *,
        diagnostics: Diagnostics | None = None,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
        display_reasons: bool = False,
        pile_showcase: bool = False,
        materials: EntryMaterials | None = None,
        auto_pause: bool = True,
        shop_review: bool = True,
        default_ascension: int | None = None,
        on_terminal: Callable[[native.Observation | None], None] | None = None,
    ) -> None:
        self._client = client
        self._diagnostics = diagnostics
        self._wait = wait
        self._display_reasons = display_reasons
        self._pile_showcase = pile_showcase
        self._materials = materials
        self._auto_pause = auto_pause
        self._shop_review = shop_review
        self._default_ascension = default_ascension
        self._on_terminal = on_terminal
        self._status_lock = asyncio.Lock()
        self._run: ExternalRun | None = None
        self._paused_instance: str | None = None
        self._last_exposed: native.Location | None = None
        self._shop_reviewed_node: native.Location | None = None
        self._active: asyncio.Task[ExternalReply] | None = None
        self._response_pending_task: asyncio.Task[ExternalReply] | None = None
        self._terminal_notified = False
        self._closing = False
        self._discovery_failures = 0
        self._discovery_cause: ClientFailureKind | ReasonCode | None = None

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._closing = True
        if self._active is not None:
            await asyncio.shield(self._active)
        await self._client.__aexit__(exc_type, exc_value, traceback)

    @property
    def pile_showcase_enabled(self) -> bool:
        return self._pile_showcase

    def exposed(self, reply: ExternalReply) -> None:
        if reply.route is not None and reply.result.state is not None:
            self._last_exposed = reply.route
        if reply.shop_reviewed_node is not None:
            self._shop_reviewed_node = reply.shop_reviewed_node

    def _notify_terminal(self, observation: native.Observation | None) -> None:
        if self._terminal_notified or self._on_terminal is None:
            return
        self._terminal_notified = True
        self._on_terminal(observation)

    def accept(
        self,
        name: ToolName,
        arguments: str,
        *,
        guidance_mode: GuidanceMode = GuidanceMode.ALL,
        hold_until_exposed: bool = False,
    ) -> asyncio.Task[ExternalReply] | ExternalReply:
        if self._active is not None or self._response_pending_task is not None or self._closing:
            reply = reject(ReasonCode.BUSY, "Another call is active or the backend is stopping.")
            if self._diagnostics is not None:
                self._diagnostics.tool_finished(name.value, reply.result.outcome)
            return reply
        task = asyncio.create_task(
            self._call_boundary(name, arguments, guidance_mode=guidance_mode)
        )
        self._active = task
        if hold_until_exposed:
            self._response_pending_task = task
        task.add_done_callback(self._settled)
        return task

    def _settled(self, task: asyncio.Task[ExternalReply]) -> None:
        reply: ExternalReply | None = None
        try:
            reply = task.result()
        finally:
            if self._active is task:
                self._active = None
            if (
                self._response_pending_task is not task
                and reply is not None
                and reply.terminal_observation is not None
            ):
                self._notify_terminal(reply.terminal_observation)

    def finish_response(self, task: asyncio.Task[ExternalReply], reply: ExternalReply) -> None:
        if self._response_pending_task is task:
            self._response_pending_task = None
        if reply.terminal_observation is not None:
            self._notify_terminal(reply.terminal_observation)

    def detach_response(self, task: asyncio.Task[ExternalReply]) -> None:
        if self._response_pending_task is not task:
            return
        self._response_pending_task = None
        if task.done() and not task.cancelled() and task.exception() is None:
            reply = task.result()
            if reply.terminal_observation is not None:
                self._notify_terminal(reply.terminal_observation)

    def stop_accepting(self) -> None:
        self._closing = True

    async def maintain(self) -> None:
        while not self._closing:
            if self._active is None and self._response_pending_task is None:
                try:
                    status = await self._status()
                except (ClientUnavailable, GameReadError) as error:
                    self._discovery_failures += 1
                    self._discovery_cause = (
                        error.reason
                        if isinstance(error, ClientUnavailable)
                        else ReasonCode.QUERY_FAILED
                    )
                    if self._diagnostics is not None:
                        self._diagnostics.lifecycle(Lifecycle.WAITING_GAME)
                        self._diagnostics.emit(
                            Event(
                                event=EventKind.DISCOVERY_RETRY,
                                endpoint=Endpoint.STATUS,
                                error=self._discovery_cause.value,
                                failures=self._discovery_failures,
                            )
                        )
                else:
                    if (
                        status.input_readiness is native.InputReadiness.TERMINAL
                        and self._active is None
                        and self._response_pending_task is None
                    ):
                        self._notify_terminal(None)
                        if self._closing:
                            return
            await self._wait(1.0)

    async def _status(self) -> native.Status:
        async with self._status_lock:
            return await self._connected_status()

    async def _connected_status(self) -> native.Status:
        status = await self._client.status()
        if not isinstance(status, native.Status):
            raise GameReadError("The Mod status is unavailable.")
        instance = status.location.game_instance_id
        if self._auto_pause and self._paused_instance != instance:
            control = await self._client.control(native.ControlIntent.PAUSED)
            if (
                not isinstance(control, native.ControlReply)
                or control.mode is not native.ControlIntent.PAUSED
            ):
                raise GameReadError("The Mod did not confirm Pause.")
            self._paused_instance = instance
            status = status.model_copy(update={"control_intent": native.ControlIntent.PAUSED})
        if self._diagnostics is not None:
            self._diagnostics.bind_recording(None, status.location, None)
            self._diagnostics.native_status(status, True)
            if status.location.run_id is None:
                self._diagnostics.lifecycle(Lifecycle.WAITING_RUN)
            elif status.input_readiness is native.InputReadiness.TERMINAL:
                self._diagnostics.lifecycle(Lifecycle.TERMINAL)
        if self._discovery_failures:
            if self._diagnostics is not None:
                self._diagnostics.emit(
                    Event(
                        event=EventKind.DISCOVERY_RECOVERED,
                        endpoint=Endpoint.STATUS,
                        failures=self._discovery_failures,
                        recovered_from=self._discovery_cause.value
                        if self._discovery_cause is not None
                        else None,
                    )
                )
            self._discovery_failures = 0
            self._discovery_cause = None
        return status

    async def _call_boundary(
        self,
        name: ToolName,
        arguments: str,
        *,
        guidance_mode: GuidanceMode = GuidanceMode.ALL,
    ) -> ExternalReply:
        exception: ExceptionDetails | None = None
        try:
            reply = await self._call(name, arguments, guidance_mode=guidance_mode)
        except (ClientUnavailable, GameReadError, GameLifetimeEnded):
            reply = self._failed_call("The current game could not be read.")
        except Exception as error:
            exception = ExceptionDetails.capture(error)
            reply = self._failed_call("The external tool could not finish.")
        if self._diagnostics is not None:
            self._diagnostics.tool_finished(name.value, reply.result.outcome, exception=exception)
        return reply

    @staticmethod
    def _failed_call(message: str) -> ExternalReply:
        return ExternalReply(
            render(
                QueryToolResult(
                    Failed(
                        reason=Reason(code=ReasonCode.QUERY_FAILED, message=message),
                        suggested_actions=(
                            Suggestion(message="Inspect the current state before deciding again."),
                        ),
                    ),
                    None,
                )
            ),
            None,
        )

    def _build_run(
        self,
        identity: tuple[str, str],
        execution: Execution,
        documents: Documents | None,
        *,
        notes: Notes | None,
        ascension: int | None,
        document_order: dict[str, int] | None = None,
    ) -> ExternalRun:
        return ExternalRun(
            identity,
            execution,
            ToolCatalog(
                native.DecisionOwner.RUN,
                observe=execution.observe,
                inspect=execution.inspect,
                catalog=execution.catalog,
                supplements=documents,
                skills=documents,
                notes=notes,
                query_view=QueryView.PUBLIC,
                notes_write_guard=self._notes_write_guard,
                pile_showcase=self._pile_showcase,
            ),
            ToolCatalog(
                native.DecisionOwner.COMBAT,
                observe=execution.observe,
                inspect=execution.inspect,
                catalog=execution.catalog,
                supplements=documents,
                skills=documents,
                query_view=QueryView.PUBLIC,
                pile_showcase=self._pile_showcase,
            ),
            documents=documents,
            document_order=document_order if document_order is not None else _empty_order(),
            ascension=ascension,
        )

    def _bind(self, location: native.Location, *, ascension: int | None = None) -> ExternalRun:
        if location.run_id is None:
            raise GameReadError("There is no current run.")
        identity = (location.game_instance_id, location.run_id)
        resolved_ascension = ascension if ascension is not None else self._default_ascension
        current = self._run
        if current is not None and current.identity == identity:
            if (
                self._materials is not None
                and current.ascension is None
                and resolved_ascension is not None
            ):
                documents = self._materials.documents(
                    MaterialContext(ascension=resolved_ascension, minimal=False)
                )
                refreshed = self._build_run(
                    current.identity,
                    current.execution,
                    documents,
                    notes=current.run_tools.notes,
                    ascension=resolved_ascension,
                    document_order=current.document_order,
                )
                self._run = refreshed
                return refreshed
            return current
        execution = Execution(
            LiveGame(
                self._client,
                namespace=uuid4().hex,
                game_instance_id=identity[0],
                run_id=identity[1],
                wait=self._wait,
                on_status=self._diagnostics.native_status
                if self._diagnostics is not None
                else None,
            ),
            game_instance_id=identity[0],
            run_id=identity[1],
            diagnostics=self._diagnostics,
            display=self._client.display if self._display_reasons else None,
            present_pile=self._client.present_pile if self._pile_showcase else None,
            read_status=self._client.status if self._pile_showcase else None,
            wait=self._wait,
        )
        documents = (
            self._materials.documents(MaterialContext(ascension=resolved_ascension, minimal=False))
            if self._materials is not None
            else None
        )
        current = self._build_run(
            identity,
            execution,
            documents,
            notes=Notes(""),
            ascension=resolved_ascension,
        )
        self._run = current
        self._shop_reviewed_node = None
        return current

    async def _resolve_guidance(
        self,
        current: ExternalRun,
        observation: native.Observation | None,
        *,
        tool_role: MaterialRole,
        guidance_mode: GuidanceMode,
    ) -> tuple[ExternalGuidance, ...] | MISSING:
        if (
            guidance_mode is GuidanceMode.NONE
            or self._materials is None
            or not self._materials.settings.entry_documents_enabled
            or observation is None
            or observation.state.phase is native.Phase.TERMINAL
        ):
            return MISSING
        state_role = (
            MaterialRole.COMBAT
            if isinstance(observation.state, native.CombatState)
            else MaterialRole.RUN
        )
        if guidance_mode is GuidanceMode.SAME_ROLE and state_role is not tool_role:
            return MISSING
        try:
            if current.ascension is None:
                current = self._bind(
                    observation.location, ascension=observation.run_rules.ascension
                )
            if current.documents is None:
                return MISSING
            act = observation.state.progress.act
            configured: tuple[str, ...] = (
                self._materials.settings.battle_guidance
                if state_role is MaterialRole.COMBAT
                else (self._materials.settings.act_guidance.get(act, ()) if act is not None else ())
            )
            views = await entry_materials(
                current.execution,
                current.documents,
                state_role,
                observation,
                configured,
                document_order=current.document_order,
            )
        except (MaterialUnavailable, DecisionInterrupted, GameLifetimeEnded):
            return MISSING
        if not views:
            return MISSING
        return tuple(
            ExternalGuidance(id=view.id, name=view.name.body, body=view.text.body) for view in views
        )

    async def _reply_with_guidance(
        self,
        current: ExternalRun,
        result: QueryToolResult | ActionToolResult,
        *,
        tool_role: MaterialRole,
        guidance_mode: GuidanceMode = GuidanceMode.ALL,
        expose_route: bool = True,
    ) -> ExternalReply:
        guidance = (
            await self._resolve_guidance(
                current, result.observation, tool_role=tool_role, guidance_mode=guidance_mode
            )
            if guidance_mode is not GuidanceMode.NONE
            else MISSING
        )
        return _reply(result, guidance=guidance, expose_route=expose_route)

    async def _call(
        self,
        name: ToolName,
        arguments: str,
        *,
        guidance_mode: GuidanceMode = GuidanceMode.ALL,
    ) -> ExternalReply:
        status = await self._status()
        current = self._bind(status.location, ascension=status.ascension)
        is_run_tool = name.value.startswith("run_")
        tool_role = MaterialRole.RUN if is_run_tool else MaterialRole.COMBAT
        tools = current.run_tools if is_run_tool else current.combat_tools
        call = ToolCall("external", name.value, arguments)
        if name not in (ToolName.RUN_ACT, ToolName.COMBAT_ACT):
            result = await tools.dispatch(call)
            if result.observation is not None and current.identity != (
                result.observation.location.game_instance_id,
                result.observation.location.run_id,
            ):
                current = self._bind(
                    result.observation.location,
                    ascension=result.observation.run_rules.ascension,
                )
                return reject(
                    ReasonCode.REFERENCE_EXPIRED,
                    "The current run changed.",
                    result.observation,
                    expose_route=name is not ToolName.RUN_NOTES,
                )
            effective_mode = (
                guidance_mode
                if name in (ToolName.RUN_INSPECT, ToolName.COMBAT_INSPECT)
                else GuidanceMode.NONE
            )
            return await self._reply_with_guidance(
                current,
                result,
                tool_role=tool_role,
                guidance_mode=effective_mode,
                expose_route=name is not ToolName.RUN_NOTES,
            )
        observation = await current.execution.observe()
        refused = self._write_problem(status, observation)
        if refused is not None:
            return _reply(refused)
        owner = (
            native.DecisionOwner.RUN if name is ToolName.RUN_ACT else native.DecisionOwner.COMBAT
        )
        location = observation.location
        if location.owner is not owner:
            return reject(
                ReasonCode.WRONG_ROLE, "This action tool belongs to the other role.", observation
            )
        assert location.run_id is not None and location.node_id is not None
        task = ActTask(
            native.RouteKey(
                game_instance_id=location.game_instance_id,
                run_id=location.run_id,
                node_id=location.node_id,
                owner=owner,
            )
        )

        shop_reviewed_node: native.Location | None = None

        async def review_shop(proposal: ActionProposal) -> QueryToolResult | None:
            nonlocal shop_reviewed_node
            if not self._shop_review or owner is not native.DecisionOwner.RUN:
                return None
            if self._shop_reviewed_node == observation.location:
                return None
            review = review_shop_proposal(observation, proposal)
            if review is None:
                return None
            shop_reviewed_node = observation.location
            return QueryToolResult(
                Rejected(
                    reason=Reason(
                        code=ReasonCode.SHOP_REVIEW_REQUIRED,
                        message=(
                            "Shop steps and notes were not applied; one-time factual summary "
                            "of the proposed shop transaction and remaining shop options."
                        ),
                    ),
                    suggested_actions=(
                        Suggestion(
                            message=(
                                "Submit run_act (unchanged or revised, including any notes "
                                "update); this shop node will not trigger "
                                "shop_review_required again."
                            )
                        ),
                    ),
                ),
                observation,
                review,
            )

        proposal = await tools.dispatch_action(
            call,
            task,
            observation,
            before_commit=review_shop if owner is native.DecisionOwner.RUN else None,
        )
        if isinstance(proposal, QueryToolResult):
            return _reply(proposal, shop_reviewed_node=shop_reviewed_node)
        source = _SubmittedDecision(proposal)
        unit = await current.execution.run_unit(source, task)
        if source.feedback is not None:
            effective_mode = (
                GuidanceMode.NONE
                if isinstance(source.feedback.outcome, (Rejected, Failed))
                else guidance_mode
            )
            return await self._reply_with_guidance(
                current, source.feedback, tool_role=tool_role, guidance_mode=effective_mode
            )
        if isinstance(unit, RouteChanged):
            return _reply(
                _refusal(
                    ReasonCode.REFERENCE_EXPIRED,
                    "The current decision changed.",
                    unit.observation,
                )
            )
        if isinstance(unit, UnitRejected):
            return _reply(
                _refusal(
                    unit.reason.code,
                    unit.reason.message,
                    await current.execution.observe(),
                )
            )
        raise GameReadError("The action could not be admitted.")

    def _write_problem(
        self, status: native.Status, observation: native.Observation
    ) -> QueryToolResult | None:
        if status.control_intent is native.ControlIntent.PAUSED:
            return _refusal(
                ReasonCode.CONTROL_UNAVAILABLE,
                "The game is paused. Use in-game Start first.",
                observation,
            )
        if (
            self._last_exposed != observation.location
            or status.location != observation.location
            or self._run is None
            or self._run.identity
            != (observation.location.game_instance_id, observation.location.run_id)
        ):
            return _refusal(
                ReasonCode.REFERENCE_EXPIRED,
                "The decision changed or has not been exposed.",
                observation,
            )
        return None

    async def _notes_write_guard(
        self, observation: native.Observation | None
    ) -> QueryToolResult | None:
        status = await self._status()
        refreshed = observation is None or status.location != observation.location
        if refreshed:
            state = await self._client.state()
            observation = state.observation if isinstance(state, native.StateCompleted) else None
        if observation is None:
            return QueryToolResult(
                Failed(
                    reason=Reason(
                        code=ReasonCode.QUERY_FAILED, message="The current game could not be read."
                    ),
                    suggested_actions=(
                        Suggestion(message="Inspect the current state before deciding again."),
                    ),
                ),
                None,
            )
        if refreshed:
            return _refusal(
                ReasonCode.REFERENCE_EXPIRED,
                "Inspect the refreshed state before editing notes.",
                observation,
            )
        return self._write_problem(status, observation)


def _reply(
    result: QueryToolResult | ActionToolResult,
    *,
    guidance: tuple[ExternalGuidance, ...] | MISSING = MISSING,
    shop_reviewed_node: native.Location | None = None,
    expose_route: bool = True,
) -> ExternalReply:
    terminal_observation = (
        result.observation
        if result.observation is not None
        and result.observation.state.phase is native.Phase.TERMINAL
        else None
    )
    return ExternalReply(
        render(result, guidance=guidance),
        result.observation.location if (expose_route and result.observation) else None,
        shop_reviewed_node=shop_reviewed_node,
        terminal_observation=terminal_observation,
    )


def reject(
    code: ReasonCode,
    message: str,
    observation: native.Observation | None = None,
    *,
    expose_route: bool = True,
) -> ExternalReply:
    return _reply(_refusal(code, message, observation), expose_route=expose_route)


def _refusal(
    code: ReasonCode, message: str, observation: native.Observation | None
) -> QueryToolResult:
    return QueryToolResult(
        Rejected(
            reason=Reason(code=code, message=message),
            suggested_actions=(
                Suggestion(message="Inspect the current state before deciding again."),
            ),
        ),
        observation,
    )
