"""Admit and close one model-independent decision and its ordered actions."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import assert_never

from pydantic import MISSING, ValidationError

from sts2_harness.client import ClientUnavailable
from sts2_harness.client import models as native
from sts2_harness.client.http import (
    CatalogResult,
    DisplayResult,
    InspectResult,
    PilePresentResult,
    RewardCloseResult,
    RewardOpenResult,
    StatusResult,
)
from sts2_harness.decisions import (
    ActionDecision,
    ActionKind,
    ActionProposal,
    ActionStep,
    ActTask,
    CardRewardPlan,
    DecisionSource,
    DecisionTask,
    RerollCardRewardStep,
    ReviewTask,
    RewardDecision,
    SelectStep,
    TaskComplete,
)
from sts2_harness.deck_stats import DeckStatistics
from sts2_harness.diagnostics import BatchSettled, BatchStatus, BatchSubmitted, Diagnostics
from sts2_harness.execution.reason_display import (
    ReasonDisplaySanitizer,
    ViewerReason,
    ViewerReasonKind,
)
from sts2_harness.execution.recovery import DecisionInterrupted, Interrupted, ToolRecoveryBudget
from sts2_harness.execution.rewards import reward_batch_stopped, reward_steps, reward_stopped
from sts2_harness.fights import FightHistory
from sts2_harness.game import (
    ControlWriteError as ControlWriteError,
)
from sts2_harness.game import (
    GameIO,
    Presented,
    RunEnded,
    RunEndReason,
    unwrap,
)
from sts2_harness.game import (
    GameLifetimeEnded as GameLifetimeEnded,
)
from sts2_harness.game import (
    GameReadError as GameReadError,
)
from sts2_harness.results import (
    ActionCompleted,
    ActionOutcome,
    ActionStopped,
    ActionToolResult,
    ActionUnknown,
    CardRewardBatchResult,
    CardRewardResult,
    ExecutionResult,
    Reason,
    ReasonCode,
    RewardBatchCompleted,
    RewardBatchOutcome,
    RewardBatchStopped,
    RewardBatchUnknown,
    Suggestion,
)
from sts2_harness.results import (
    Rejected as OutcomeRejected,
)


@dataclass(frozen=True, slots=True)
class Executed:
    proposal: ActionProposal | CardRewardPlan
    outcome: ExecutionResult
    pause_required: bool = False
    handoff_processed: bool = False
    ended: RunEnded | None = None


@dataclass(frozen=True, slots=True)
class RouteChanged:
    observation: native.Observation


@dataclass(frozen=True, slots=True)
class Rejected:
    reason: Reason
    observation: native.Observation | None
    pause_required: bool = False


type UnitResult = Executed | TaskComplete | RouteChanged | Rejected | Interrupted


def resolve_pile_showcase(
    showcase: native.PileShowcase, observation: native.Observation
) -> tuple[native.ShowcasePile, tuple[str, ...]] | None:
    """Resolve requested pile showcase against the current observation, or None to skip."""
    state = observation.state
    refs: tuple[str, ...]
    if showcase.pile is native.ShowcasePile.DECK:
        if not isinstance(state, native.RunState):
            return None
        refs = state.deck
    elif isinstance(state, native.CombatState):
        if showcase.pile is native.ShowcasePile.DRAW:
            refs = state.piles.draw
        elif showcase.pile is native.ShowcasePile.DISCARD:
            refs = state.piles.discard
        else:
            refs = state.piles.exhaust
    else:
        return None
    if not refs:
        return None
    if showcase.cards is MISSING or not showcase.cards:
        return showcase.pile, ()
    present_ids = {
        entry.definition_id
        for ref in refs
        if isinstance((entry := observation.objects.get(ref)), native.CardEntry)
    }
    seen: set[str] = set()
    resolved: list[str] = []
    for card_id in showcase.cards:
        if card_id in present_ids and card_id not in seen:
            seen.add(card_id)
            resolved.append(card_id)
    if not resolved:
        return None
    return showcase.pile, tuple(resolved)


_PILE_RECOVERY_TIMEOUT_SECONDS = 2.0
_PILE_RECOVERY_POLL_SECONDS = 0.1


async def wait_after_pile_showcase_unavailable(
    read_status: Callable[[], Awaitable[StatusResult]],
    *,
    timeout_seconds: float = _PILE_RECOVERY_TIMEOUT_SECONDS,
    poll_interval_seconds: float = _PILE_RECOVERY_POLL_SECONDS,
    wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Wait briefly after a /pile/present transport failure until native input is no longer busy."""
    clock = asyncio.get_running_loop().time
    deadline = clock() + timeout_seconds
    while True:
        try:
            reply = await read_status()
        except ClientUnavailable:
            reply = None
        if (
            isinstance(reply, native.Status)
            and reply.input_readiness is not native.InputReadiness.BUSY
        ):
            return
        remaining = deadline - clock()
        if remaining <= 0:
            return
        await wait(min(poll_interval_seconds, remaining))


class Execution:
    def __init__(
        self,
        game: GameIO,
        *,
        game_instance_id: str,
        run_id: str,
        recovery: ToolRecoveryBudget | None = None,
        diagnostics: Diagnostics | None = None,
        display: Callable[[str], Awaitable[DisplayResult]] | None = None,
        present_pile: Callable[
            [native.RouteKey, native.ShowcasePile, tuple[str, ...]], Awaitable[PilePresentResult]
        ]
        | None = None,
        read_status: Callable[[], Awaitable[StatusResult]] | None = None,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_viewer_reason: Callable[[ViewerReason], None] | None = None,
        deck_stats: DeckStatistics | None = None,
    ) -> None:
        self._diagnostics = diagnostics
        self._game = game
        self._recovery = recovery
        self._game_instance_id = game_instance_id
        self._run_id = run_id
        self._display = display
        self._present_pile = present_pile
        self._read_status = read_status
        self._wait = wait
        self._on_viewer_reason = on_viewer_reason
        self._last_displayed_reason: str | None = None
        self._last_recorded_reason: str | None = None
        self._last_observation: native.Observation | None = None
        self._reason_display = ReasonDisplaySanitizer()
        self.fights = FightHistory()
        self._deck_stats = deck_stats
        self._observed: Callable[[native.Observation], None] | None = None

    def sanitize_reason(self, reason: str, *, observation: native.Observation | None = None) -> str:
        if observation is not None:
            self._last_observation = observation
            self._reason_display.observe(observation)
        return self._reason_display.sanitize(reason)

    async def display_route_reason(self, reason: str | None) -> None:
        await self.display_reason(reason, kind=ViewerReasonKind.ROUTE)

    async def display_reason(
        self,
        reason: str | None,
        *,
        repeat: bool = False,
        observation: native.Observation | None = None,
        kind: ViewerReasonKind = ViewerReasonKind.ACTION,
        offer_ref: str | None = None,
        call_id: str | None = None,
        batch_index: int | None = None,
    ) -> None:
        if observation is not None:
            self._last_observation = observation
            self._reason_display.observe(observation)
        if reason is None:
            return
        text = self._reason_display.sanitize(reason)
        if not text:
            return
        if self._on_viewer_reason is not None and (repeat or text != self._last_recorded_reason):
            current = observation if observation is not None else self._last_observation
            self._on_viewer_reason(
                ViewerReason(
                    kind=kind,
                    display_reason=text,
                    game_language=(
                        current.game_language
                        if current is not None
                        else self._reason_display.language
                    ),
                    role=current.location.owner if current is not None else None,
                    node_id=current.location.node_id if current is not None else None,
                    offer_ref=offer_ref,
                    call_id=call_id,
                    batch_index=batch_index,
                    native_card_preview=self.card_reward_preview_enabled,
                )
            )
            self._last_recorded_reason = text
        if self._display is None or (not repeat and text == self._last_displayed_reason):
            return
        try:
            reply = await self._display(text)
        except ClientUnavailable:
            return
        if isinstance(reply, native.DisplayReply):
            self._last_displayed_reason = text

    async def present_pile_showcase(
        self,
        route: native.RouteKey,
        showcase: native.PileShowcase | None,
        *,
        observation: native.Observation | None = None,
    ) -> None:
        if self._present_pile is None or showcase is None:
            return
        current = observation if observation is not None else self._last_observation
        if current is None:
            return
        resolved = resolve_pile_showcase(showcase, current)
        if resolved is None:
            return
        pile, cards = resolved
        try:
            await self._present_pile(route, pile, cards)
        except ClientUnavailable:
            if self._read_status is not None:
                await wait_after_pile_showcase_unavailable(
                    self._read_status,
                    wait=self._wait,
                )
            return

    def end_reason(self, location: native.Location | None) -> RunEndReason:
        """Classify a confirmed lifetime end against this execution's bound run."""
        if location is None or location.run_id is None:
            return RunEndReason.NO_RUN
        if location.game_instance_id != self._game_instance_id or location.run_id != self._run_id:
            return RunEndReason.RUN_CHANGED
        return RunEndReason.TERMINAL

    def run_ended(self, observation: native.Observation) -> RunEnded | None:
        reason = self.end_reason(observation.location)
        if reason is not RunEndReason.TERMINAL or observation.state.phase is native.Phase.TERMINAL:
            return RunEnded(reason, observation)
        return None

    async def observe(self) -> native.Observation:
        result = unwrap(await self._game.observe())
        self._record_observation(result.observation)
        return result.observation

    async def inspect(self, query: native.InspectQuery) -> InspectResult:
        reply = await self._game.inspect(query)
        for observation in reply.observations:
            self._record_observation(observation)
        result = unwrap(reply).result
        self._reason_display.observe_inspect(result)
        return result

    async def catalog(self, request: native.CatalogRequest) -> CatalogResult:
        result = unwrap(await self._game.catalog(request)).result
        self._reason_display.observe_catalog(result)
        return result

    async def present(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> Presented:
        reply = await self._game.present(route, edges)
        for observation in reply.observations:
            self._record_observation(observation)
        return unwrap(reply)

    @property
    def card_reward_preview_enabled(self) -> bool:
        return self._game.card_reward_preview_enabled

    def start_open_card_reward(self, route: native.RouteKey, offer: str) -> None:
        self._game.start_open_card_reward(route, offer)

    async def cancel_open_card_reward(self) -> None:
        await self._game.cancel_open_card_reward()

    async def open_card_reward(self, route: native.RouteKey, offer: str) -> RewardOpenResult:
        reply = await self._game.open_card_reward(route, offer)
        for observation in reply.observations:
            self._record_observation(observation)
        return unwrap(reply).result

    async def close_card_reward(self, route: native.RouteKey, offer: str) -> RewardCloseResult:
        reply = await self._game.close_card_reward(route, offer)
        for observation in reply.observations:
            self._record_observation(observation)
        return unwrap(reply).result

    async def pause_until_resumed(self, reason: Reason | None) -> None:
        unwrap(await self._game.pause_until_resumed(reason))
        if self._recovery is not None:
            self._recovery.reset()

    def _observe_telemetry(self, observation: native.Observation) -> None:
        self._last_observation = observation
        self._reason_display.observe(observation)
        self.fights.observe(observation)
        if self._deck_stats is not None:
            self._deck_stats.observe(observation)

    def _record_observation(self, observation: native.Observation) -> None:
        self._observe_telemetry(observation)
        if self._observed is not None:
            self._observed(observation)

    async def run_unit(
        self,
        source: DecisionSource,
        task: DecisionTask,
        *,
        observed: Callable[[native.Observation], None] | None = None,
    ) -> UnitResult:
        self._observed = observed
        try:
            return await self._run_unit(source, task)
        finally:
            self._observed = None

    async def admit(self) -> native.Observation | RouteChanged | Rejected | Interrupted:
        """Admit initialization or routing with the shared gate and read-failure budget."""
        try:
            admission = await self._game.admit()
            for observation in admission.observations:
                self._record_observation(observation)
            result = unwrap(admission)
            if not result.allowed:
                return Rejected(
                    Reason(
                        code=ReasonCode.CONTROL_UNAVAILABLE,
                        message="The game is paused. Start it before submitting another action.",
                    ),
                    None,
                )
            observation = admission.observations[-1]
        except (ClientUnavailable, GameReadError) as error:
            return Interrupted(
                Reason(code=ReasonCode.QUERY_FAILED, message=str(error)),
                self._recovery.record_failure() if self._recovery is not None else False,
            )
        if self.run_ended(observation) is not None:
            return RouteChanged(observation)
        return observation

    async def _reject_decision(
        self,
        source: DecisionSource,
        rejected: ExecutionResult,
        problem: Reason,
        observation: native.Observation,
    ) -> Rejected:
        await source.accept(rejected)
        pause_required = (
            self._recovery.record_outcome(rejected) if self._recovery is not None else False
        )
        return Rejected(problem, observation, pause_required)

    async def _run_unit(self, source: DecisionSource, task: DecisionTask) -> UnitResult:
        """Close feedback; no-run raises GameLifetimeEnded without retry cost."""
        admitted = await self.admit()
        if not isinstance(admitted, native.Observation):
            return admitted
        observation = admitted
        location = observation.location
        if isinstance(task, ActTask) and location != native.Location.model_validate(
            task.expected_route.model_dump()
        ):
            return RouteChanged(observation)
        try:
            decision = await source.decide(task, observation)
        except DecisionInterrupted as error:
            return Interrupted(error.reason, error.pause_required)
        match decision:
            case TaskComplete():
                if isinstance(task, ActTask):
                    raise TypeError("An action task requires an action proposal.")
                return decision
            case ActionDecision():
                if isinstance(task, ActTask):
                    problem = _proposal_problem(decision.proposal, task.expected_route.owner)
                    suggestion = "Submit a complete valid action proposal."
                else:
                    problem, suggestion = _non_action_problem(task, "game actions")
                if problem is not None:
                    return await self._reject_decision(
                        source,
                        ActionToolResult(
                            OutcomeRejected(
                                reason=problem,
                                suggested_actions=(Suggestion(message=suggestion),),
                            ),
                            observation,
                        ),
                        problem,
                        observation,
                    )
                assert isinstance(task, ActTask)
                result, final_read_failed, ended = await self._execute_plan(
                    decision.proposal, task.expected_route, initial_observation=observation
                )
                proposal: ActionProposal | CardRewardPlan = decision.proposal
                execution_result: ExecutionResult = result
                handoff_processed = decision.handoff_processed
            case RewardDecision():
                if isinstance(task, ActTask):
                    problem = _reward_plan_problem(decision.plan, task.expected_route.owner)
                    suggestion = "Submit a complete valid card reward plan."
                else:
                    problem, suggestion = _non_action_problem(task, "card rewards")
                if problem is not None:
                    return await self._reject_decision(
                        source,
                        CardRewardBatchResult(
                            OutcomeRejected(
                                reason=problem,
                                suggested_actions=(Suggestion(message=suggestion),),
                            ),
                            observation,
                        ),
                        problem,
                        observation,
                    )
                assert isinstance(task, ActTask)
                reward_result, final_read_failed, ended = await self._execute_rewards(
                    decision.plan, task.expected_route
                )
                proposal = decision.plan
                execution_result = reward_result
                handoff_processed = False
            case _:
                assert_never(decision)
        await source.accept(execution_result)
        pause_required = False
        if self._recovery is not None:
            pause_required = (
                self._recovery.record_failure()
                if final_read_failed
                else self._recovery.record_outcome(execution_result)
            )
        return Executed(proposal, execution_result, pause_required, handoff_processed, ended)

    async def _execute_rewards(
        self, plan: CardRewardPlan, route: native.RouteKey
    ) -> tuple[CardRewardBatchResult, bool, RunEnded | None]:
        reports: list[CardRewardResult] = []
        current: native.Observation | None = plan.before
        for index, choice in enumerate(plan.choices):
            if current is None:
                break
            before = current
            steps = reward_steps(plan, index, before)
            if steps is None:
                break
            offer_ref = choice.offer.ref if choice.offer is not None else None
            sanitized_reason = self.sanitize_reason(choice.reason, observation=before) or None
            if not steps:
                await self.display_reason(
                    choice.reason,
                    repeat=True,
                    observation=before,
                    kind=ViewerReasonKind.CARD_CHOICE,
                    offer_ref=offer_ref,
                    batch_index=index + 1,
                )
                reports.append(
                    CardRewardResult(
                        offer_ref,
                        before,
                        before,
                        ActionCompleted(completed_steps=0),
                        True,
                        sanitized_reason,
                    )
                )
                continue
            result, read_failed, ended = await self._execute_plan(
                ActionProposal(steps, choice.reason, allow_map_travel=False),
                route,
                reward=(plan, index),
            )
            current = result.observation
            outcome = result.outcome
            reports.append(
                CardRewardResult(
                    offer_ref,
                    before,
                    current,
                    outcome,
                    False,
                    sanitized_reason,
                    rerolled=choice.reroll,
                )
            )
            if isinstance(outcome, ActionCompleted):
                if ended is not None or index + 1 == len(plan.choices):
                    completed = RewardBatchCompleted(completed_groups=index + 1)
                    return (
                        CardRewardBatchResult(completed, current, tuple(reports)),
                        read_failed,
                        ended,
                    )
                if read_failed:
                    return (
                        CardRewardBatchResult(
                            reward_batch_stopped(index + 1), current, tuple(reports)
                        ),
                        True,
                        None,
                    )
                if current is not None and current.input_readiness not in (
                    native.InputReadiness.READY,
                    native.InputReadiness.SELECTION,
                ):
                    admitted = await self.admit()
                    if isinstance(admitted, RouteChanged):
                        current = admitted.observation
                        ended = self.run_ended(current)
                        return (
                            CardRewardBatchResult(
                                reward_batch_stopped(index + 1), current, tuple(reports)
                            ),
                            False,
                            ended,
                        )
                    if not isinstance(admitted, native.Observation):
                        return (
                            CardRewardBatchResult(
                                reward_batch_stopped(index + 1), current, tuple(reports)
                            ),
                            isinstance(admitted, Interrupted),
                            None,
                        )
                    current = admitted
                continue
            if isinstance(outcome, ActionUnknown):
                batch_outcome: RewardBatchOutcome = RewardBatchUnknown(
                    confirmed_groups=index,
                    uncertain_group=index + 1,
                    reason=outcome.reason,
                    suggested_actions=outcome.suggested_actions,
                )
            elif isinstance(outcome, ActionStopped):
                batch_outcome = RewardBatchStopped(
                    completed_groups=index,
                    next_group=index + 1,
                    reason=outcome.reason,
                    suggested_actions=outcome.suggested_actions,
                )
            else:
                batch_outcome = outcome
            return CardRewardBatchResult(batch_outcome, current, tuple(reports)), read_failed, ended
        batch_result_outcome: RewardBatchOutcome = (
            RewardBatchCompleted(completed_groups=len(reports))
            if len(reports) == len(plan.choices)
            else reward_batch_stopped(len(reports))
        )
        return CardRewardBatchResult(batch_result_outcome, current, tuple(reports)), False, None

    async def _execute_plan(
        self,
        proposal: ActionProposal,
        route: native.RouteKey,
        *,
        reward: tuple[CardRewardPlan, int] | None = None,
        initial_observation: native.Observation | None = None,
    ) -> tuple[ActionToolResult, bool, RunEnded | None]:
        steps = tuple(_native_step(step) for step in proposal.steps)
        confirmed = 0
        status = BatchStatus.INTERRUPTED
        reason: ReasonCode | None = None
        uncertain_step: int | None = None
        ended: RunEnded | None = None
        if self._diagnostics is not None:
            self._diagnostics.emit(BatchSubmitted(planned=len(steps)))
        try:
            outcome: ActionOutcome = ActionCompleted(completed_steps=len(steps))
            for index, step in enumerate(steps):
                uncertain_step = index + 1
                if reward is not None and isinstance(
                    step, (native.Select, native.RerollCardReward)
                ):
                    plan, group = reward
                    admitted = await self.admit()
                    ready = (
                        reward_steps(plan, group, admitted)
                        if isinstance(admitted, native.Observation)
                        else None
                    )
                    expected_step: SelectStep | RerollCardRewardStep = (
                        SelectStep(step.refs)
                        if isinstance(step, native.Select)
                        else RerollCardRewardStep()
                    )
                    if ready != (expected_step,):
                        outcome = reward_stopped(index)
                        reason = outcome.reason.code
                        status = BatchStatus.STOPPED
                        uncertain_step = None
                        break
                if not proposal.allow_map_travel and isinstance(step, native.Interact):
                    try:
                        before_step = await self.observe()
                    except (ClientUnavailable, GameReadError):
                        before_step = None
                    if reward is not None:
                        plan, group = reward
                        verified = reward_steps(plan, group, before_step) if before_step else None
                        if verified != proposal.steps:
                            outcome = reward_stopped(index)
                            reason = outcome.reason.code
                            status = BatchStatus.STOPPED
                            uncertain_step = None
                            break
                    state = before_step.state if before_step is not None else None
                    action = (
                        next((item for item in state.actions if item.ref == step.action), None)
                        if isinstance(state, native.RunState)
                        else None
                    )
                    if (
                        not isinstance(state, native.RunState)
                        or (state.screen is native.RunScreen.MAP and action is None)
                        or (action is not None and action.destination is not MISSING)
                    ):
                        outcome = ActionStopped(
                            completed_steps=index,
                            next_step=index + 1,
                            reason=Reason(
                                code=ReasonCode.ILLEGAL_ACTION,
                                message=(
                                    "This interaction could not be verified as a non-map action; "
                                    "use run_next for map travel."
                                ),
                            ),
                            suggested_actions=(
                                Suggestion(
                                    message="Inspect the current state and use run_next for travel."
                                ),
                            ),
                        )
                        reason = outcome.reason.code
                        status = BatchStatus.STOPPED
                        uncertain_step = None
                        break
                if index == 0:
                    if reward is not None:
                        plan, group = reward
                        offer = plan.choices[group].offer
                        await self.display_reason(
                            proposal.reason,
                            repeat=True,
                            kind=ViewerReasonKind.CARD_CHOICE,
                            offer_ref=offer.ref if offer is not None else None,
                            batch_index=group + 1,
                        )
                    else:
                        await self.display_reason(proposal.reason, repeat=False)
                        if proposal.pile_showcase is not None:
                            await self.present_pile_showcase(
                                route,
                                proposal.pile_showcase,
                                observation=(
                                    self._last_observation
                                    if self._last_observation is not None
                                    else initial_observation
                                ),
                            )
                settlement = await self._game.settle(route, step)
                for observation in settlement.observations:
                    self._observe_telemetry(observation)
                settled = unwrap(settlement)
                receipt = settled.receipt
                if isinstance(receipt, native.ReceiptCompleted):
                    confirmed += 1
                    uncertain_step = None
                    if receipt.boundary is native.InputReadiness.TERMINAL:
                        outcome = ActionCompleted(completed_steps=confirmed)
                        status = BatchStatus.COMPLETED
                        ended = RunEnded(RunEndReason.TERMINAL, None)
                        break
                    if (
                        receipt.boundary is native.InputReadiness.SELECTION
                        and confirmed < len(steps)
                        and not isinstance(
                            steps[confirmed], (native.Select, native.RerollCardReward)
                        )
                    ):
                        outcome = ActionStopped(
                            completed_steps=confirmed,
                            next_step=confirmed + 1,
                            reason=Reason(
                                code=ReasonCode.SELECTION_REQUIRED,
                                message="Complete the opened selection before continuing.",
                            ),
                            suggested_actions=(
                                Suggestion(
                                    message=(
                                        "Use the current state to choose a new action; "
                                        "the remaining steps were not run."
                                    )
                                ),
                            ),
                        )
                        reason = outcome.reason.code
                        status = BatchStatus.STOPPED
                        break
                    continue
                if receipt is None or isinstance(receipt, native.ReceiptUnknown):
                    outcome = ActionUnknown(
                        confirmed_steps=index,
                        uncertain_step=index + 1,
                        reason=Reason(
                            code=ReasonCode.EXECUTION_UNCONFIRMED,
                            message=(
                                receipt.error.message
                                if isinstance(receipt, native.ReceiptUnknown)
                                else "The step's effects could not be confirmed."
                            ),
                        ),
                        suggested_actions=(
                            Suggestion(
                                message=(
                                    "Wait for native input to be ready, inspect the current state, "
                                    "and make a new decision; do not blindly replay this step "
                                    "or the remaining batch."
                                )
                            ),
                        ),
                    )
                else:
                    outcome = ActionStopped(
                        completed_steps=index,
                        next_step=index + 1,
                        reason=Reason(
                            code=_reason_code(receipt.error.code), message=receipt.error.message
                        ),
                        suggested_actions=(
                            Suggestion(
                                message=(
                                    "Use the current state to choose a new action; "
                                    "the remaining steps were not run."
                                )
                            ),
                        ),
                    )
                reason = outcome.reason.code
                status = (
                    BatchStatus.UNKNOWN
                    if isinstance(outcome, ActionUnknown)
                    else BatchStatus.STOPPED
                )
                if isinstance(outcome, ActionStopped):
                    uncertain_step = None
                break
            else:
                status = BatchStatus.COMPLETED
            final_read_failed = False
            try:
                final_observation = await self.observe()
            except GameLifetimeEnded as error:
                final_observation = None
                if ended is not None:
                    ended = RunEnded(self.end_reason(error.location), None)
            except (ClientUnavailable, GameReadError):
                final_observation = None
                final_read_failed = True
            if ended is not None and final_observation is not None:
                ended = self.run_ended(final_observation) or ended
            return ActionToolResult(outcome, final_observation), final_read_failed, ended
        finally:
            if self._diagnostics is not None:
                self._diagnostics.emit(
                    BatchSettled(
                        planned=len(steps),
                        confirmed=confirmed,
                        outcome=status,
                        reason=reason,
                        uncertain_step=uncertain_step,
                    )
                )


def _reason_code(code: native.ErrorCode) -> ReasonCode:
    if code is native.ErrorCode.INVALID_REQUEST:
        return ReasonCode.INVALID_ARGUMENTS
    if code is native.ErrorCode.ROUTE_CHANGED:
        return ReasonCode.ROLE_CHANGED
    if code is native.ErrorCode.INVALID_REFS:
        return ReasonCode.REFERENCE_EXPIRED
    if code is native.ErrorCode.WRONG_OWNER:
        return ReasonCode.WRONG_ROLE
    if code is native.ErrorCode.SELECTION_REQUIRED:
        return ReasonCode.SELECTION_REQUIRED
    if code in (native.ErrorCode.DISPATCH_FAILED, native.ErrorCode.IDENTITY_UNREGISTERED):
        return ReasonCode.CONTROL_UNAVAILABLE
    return ReasonCode.ILLEGAL_ACTION


def _native_step(step: ActionStep | SelectStep | RerollCardRewardStep) -> native.NativeStep:
    if isinstance(step, SelectStep):
        return native.Select(kind=native.StepKind.SELECT, refs=step.refs)
    if isinstance(step, RerollCardRewardStep):
        return native.RerollCardReward(kind=native.StepKind.REROLL_CARD_REWARD)
    if step.kind is ActionKind.END_TURN:
        return native.EndTurn(
            kind=native.StepKind.END_TURN,
        )
    assert step.ref is not None
    if step.kind is ActionKind.PLAY_CARD:
        return native.PlayCard(
            kind=native.StepKind.PLAY_CARD,
            card=step.ref,
            target=step.target if step.target is not None else MISSING,
        )
    if step.kind is ActionKind.USE_POTION:
        return native.UsePotion(
            kind=native.StepKind.USE_POTION,
            potion=step.ref,
            target=step.target if step.target is not None else MISSING,
        )
    if step.kind is ActionKind.DISCARD_POTION:
        return native.DiscardPotion(kind=native.StepKind.DISCARD_POTION, potion=step.ref)
    return native.Interact(kind=native.StepKind.INTERACT, action=step.ref)


def _non_action_problem(task: DecisionTask, action_label: str) -> tuple[Reason, str]:
    task_name = "review" if isinstance(task, ReviewTask) else "handoff"
    return (
        Reason(
            code=ReasonCode.WRONG_ROLE,
            message=f"This {task_name} cannot take {action_label}.",
        ),
        f"Complete this {task_name} without taking {action_label}.",
    )


def _reward_plan_problem(plan: CardRewardPlan, owner: native.DecisionOwner) -> Reason | None:
    if owner is not native.DecisionOwner.RUN or not plan.choices:
        return Reason(code=ReasonCode.WRONG_ROLE, message="Card rewards require a Run decision.")
    return None


def _proposal_problem(proposal: ActionProposal, owner: native.DecisionOwner) -> Reason | None:
    if not proposal.steps:
        return Reason(code=ReasonCode.INVALID_ARGUMENTS, message="An action proposal needs steps.")
    for step in proposal.steps:
        if isinstance(step, RerollCardRewardStep) and owner is not native.DecisionOwner.RUN:
            return Reason(
                code=ReasonCode.WRONG_ROLE,
                message="Card reward rerolls are only available to Run.",
            )
        if isinstance(step, ActionStep):
            if owner is native.DecisionOwner.RUN and step.kind in (
                ActionKind.PLAY_CARD,
                ActionKind.END_TURN,
            ):
                return Reason(
                    code=ReasonCode.WRONG_ROLE, message="This action is only available to Combat."
                )
            needs_ref = step.kind is not ActionKind.END_TURN
            permits_target = step.kind in (ActionKind.PLAY_CARD, ActionKind.USE_POTION)
            if needs_ref != (step.ref is not None) or (
                step.target is not None and not permits_target
            ):
                return Reason(
                    code=ReasonCode.INVALID_ARGUMENTS,
                    message="The action has missing or disallowed arguments.",
                )
        try:
            _native_step(step)
        except ValidationError:
            return Reason(
                code=ReasonCode.INVALID_ARGUMENTS,
                message="Use nonempty references and distinct selection candidates.",
            )
    return None
