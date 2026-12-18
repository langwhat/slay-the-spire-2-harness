"""Admit immutable, individually verified gameplay cases without model calls."""

from __future__ import annotations

import gzip
import os
import tempfile
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Never
from uuid import uuid4

import httpx2 as httpx
from pydantic import MISSING, Field, TypeAdapter, ValidationError

from sts2_harness.client import ClientUnavailable
from sts2_harness.client import models as native
from sts2_harness.game import (
    ControlWriteError,
    GameLifetimeEnded,
    GameReadError,
    Settle,
    Settlement,
)
from sts2_harness.headless import HeadlessError
from sts2_harness.journal import ArchiveError, Journal, Manifest, Record
from sts2_harness.native_template import TemplateError, digest
from sts2_harness_eval.checkpoints import (
    CheckpointRejected,
    CheckpointUncertain,
    ReloadTarget,
    Sha256,
)
from sts2_harness_eval.replay import reach
from sts2_harness_eval.results import ModelAnchor, Reached
from sts2_harness_eval.verification import (
    LOADABLE_ROOM_TYPES,
    AllowedMapDifference,
    KeyedRefs,
    Reference,
    Relation,
    VerificationFailure,
)

if TYPE_CHECKING:
    from sts2_harness_eval.native import NativeLaunch

type CaseId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$")]
type Cursor = Annotated[int, Field(ge=0)]
type Sequence = Annotated[int, Field(gt=0)]


class SourceRef(native.WireModel):
    archive: Path
    anchor: ModelAnchor
    semantic_digest: Sha256
    target_cursor: Cursor


class CheckpointRef(native.WireModel):
    sha256: Sha256
    bytes: Annotated[int, Field(gt=0)]
    boundary_sequence: Sequence
    boundary_cursor: Cursor
    target: ReloadTarget


class EndpointKind(StrEnum):
    AFTER_DECISIONS = "after_decisions"
    TARGET_BATTLE = "target_battle"
    RUN_END = "run_end"


class AfterDecisionsSpec(native.WireModel):
    kind: Literal[EndpointKind.AFTER_DECISIONS] = EndpointKind.AFTER_DECISIONS
    count: Annotated[int, Field(gt=0)]


class TargetBattle(native.WireModel):
    kind: Literal[EndpointKind.TARGET_BATTLE] = EndpointKind.TARGET_BATTLE


class RunEndSpec(native.WireModel):
    kind: Literal[EndpointKind.RUN_END] = EndpointKind.RUN_END


type CaseEndpoint = Annotated[
    AfterDecisionsSpec | TargetBattle | RunEndSpec, Field(discriminator="kind")
]


class Case(native.WireModel):
    schema_version: Literal[1] = 1
    archive_sha256: Sha256 | MISSING = MISSING
    id: CaseId
    source: SourceRef
    checkpoint: CheckpointRef
    binding: Sha256
    evidence: Sha256
    endpoint: CaseEndpoint

    def check_archive(self, digest: str) -> None:
        if self.archive_sha256 is not MISSING and self.archive_sha256 != digest:
            raise ArchiveError("The admitted case archive has changed.")


class ShortcutBinding(native.WireModel):
    suffix: tuple[KeyedRefs, ...]
    target: KeyedRefs
    follow_on: tuple[KeyedRefs, ...]
    reference: Sha256


class AdmissionRequest(native.WireModel):
    id: CaseId
    archive: Path
    anchor: ModelAnchor
    endpoint: CaseEndpoint


class UnsupportedCause(StrEnum):
    HISTORY = "history"
    INITIAL_CONDITIONS = "initial_conditions"
    TARGET = "target"
    NO_BOUNDARY = "no_boundary"
    BOUNDARY = "boundary"
    FOLLOW_ON = "follow_on"
    UNKNOWN_WRITE = "unknown_write"
    IDENTITY = "identity"
    NATIVE_REJECTED = "native_rejected"
    DEPENDENCY = "dependency"
    CASE_EXISTS = "case_exists"


class Stage(StrEnum):
    PREPARATION = "preparation"
    CAPTURE = "capture"
    LOAD = "load"
    PUBLICATION = "publication"


class IncompleteCause(StrEnum):
    NATIVE_UNCERTAIN = "native_uncertain"
    IO = "io"
    PROTOCOL = "protocol"
    STARTUP = "startup"


class Admitted(native.WireModel):
    case_id: CaseId


class Unsupported(native.WireModel):
    cause: UnsupportedCause
    sequence: int | None


class Mismatch(native.WireModel):
    relation: Relation
    sequence: int | None
    field_path: str


class Incomplete(native.WireModel):
    stage: Stage
    cause: IncompleteCause


type AdmissionResult = Admitted | Unsupported | Mismatch | Incomplete


class AdmissionEvidence(native.WireModel):
    request: AdmissionRequest
    stage: Stage
    result: AdmissionResult | None
    differences: tuple[AllowedMapDifference, ...] = ()


class AdmissionFailure(Exception):
    def __init__(self, result: Unsupported | Mismatch) -> None:
        self.result = result
        super().__init__(str(result))


@dataclass(frozen=True)
class ReplayStep:
    sequence: int
    cursor: int
    step: native.NativeStep
    boundary: native.InputReadiness


@dataclass(frozen=True)
class ReplaySpan:
    before: native.Observation
    steps: tuple[ReplayStep, ...]
    after: native.Observation


@dataclass(frozen=True)
class AdmissionPlan:
    archive_sha256: Sha256
    source: SourceRef
    manifest: Manifest
    boundary_sequence: int
    boundary_cursor: int
    boundary: native.Observation
    prefix: tuple[ReplaySpan, ...]
    suffix: tuple[ReplaySpan, ...]
    target: native.Observation
    follow_on: tuple[ReplaySpan, ...]
    staging: Path


def _unsupported(cause: UnsupportedCause, sequence: int | None = None) -> Never:
    raise AdmissionFailure(Unsupported(cause=cause, sequence=sequence))


def _confirmed_step(record: Record, before: native.Observation | None) -> ReplayStep | None:
    if not isinstance(record.request, Settle):
        return None
    reply = record.reply
    assert reply is not None
    outcome = reply.outcome
    if (
        not isinstance(outcome, Settlement)
        or outcome.receipt is None
        or isinstance(outcome.receipt, native.ReceiptUnknown)
    ):
        _unsupported(UnsupportedCause.UNKNOWN_WRITE, record.sequence)
    if (
        outcome.request.expected_route != record.request.route
        or outcome.request.step != record.request.step
        or outcome.request.operation_id != record.operation_id
        or outcome.receipt.operation_id != record.operation_id
    ):
        _unsupported(UnsupportedCause.HISTORY, record.sequence)
    if before is None or (
        record.request.route.game_instance_id != before.location.game_instance_id
        or record.request.route.run_id != before.location.run_id
        or record.request.route.node_id != before.location.node_id
        or record.request.route.owner != before.location.owner
    ):
        _unsupported(UnsupportedCause.HISTORY, record.sequence)
    if not isinstance(outcome.receipt, native.ReceiptCompleted):
        return None
    return ReplayStep(
        record.sequence,
        record.confirmed_operation_cursor,
        record.request.step,
        outcome.receipt.boundary,
    )


def _ends_follow_on(target: native.Observation, span: ReplaySpan, stopped: bool) -> bool:
    sequence = span.steps[-1].sequence
    same_node = (
        span.before.location.node_id == target.location.node_id
        and span.after.location.node_id == target.location.node_id
    )
    if isinstance(target.state, native.RunState):
        if not same_node or not _reward_follow_on(target, span):
            _unsupported(UnsupportedCause.FOLLOW_ON, sequence)
        return True
    if (
        not isinstance(span.before.state, native.CombatState)
        or not isinstance(span.after.state, native.CombatState)
        or not same_node
        or any(isinstance(item.step, native.EndTurn) for item in span.steps[:-1])
    ):
        _unsupported(UnsupportedCause.FOLLOW_ON, sequence)
    ends_turn = isinstance(span.steps[-1].step, native.EndTurn)
    if ends_turn and stopped:
        _unsupported(UnsupportedCause.FOLLOW_ON, sequence)
    return ends_turn


_RECORD_PAGE = 256


def _records(journal: Journal, first: int) -> Iterator[Record]:
    """Decode records page by page so planning stops reading once the follow-on ends."""
    last = journal.operations(limit=1, attempts=False)
    end = last[-1].sequence if last else 0
    # A checkpoint is usually just a few operations before the target.
    page = _RECORD_PAGE if first == 1 else 32
    # Keep page ends aligned so loading cannot read beyond the last admission page.
    page_start = first - (first - 1) % page
    for start in range(page_start, end + 1, page):
        yield from journal.operations(
            start=max(first, start), stop=start + page - 1, attempts=False
        )


def plan_admission(request: AdmissionRequest, staging: Path) -> AdmissionPlan:
    """Select one nearest map and the original confirmed follow-on interval."""
    return _plan(request, staging)


def plan_restore(case: Case, staging: Path) -> AdmissionPlan:
    """A sealed, previously verified archive needs only its map-to-target interval."""
    request = AdmissionRequest(
        id=case.id, archive=case.source.archive, anchor=case.source.anchor, endpoint=case.endpoint
    )
    return _plan(request, staging, case)


def _plan(request: AdmissionRequest, staging: Path, case: Case | None = None) -> AdmissionPlan:
    archive_sha256 = Journal.archive_sha256(request.archive)
    if case is not None:
        case.check_archive(archive_sha256)
    with closing(Journal.open(request.archive)) as journal:
        manifest = journal.manifest
        checkpoint = (
            case.checkpoint
            if case is not None and case.archive_sha256 is not MISSING and manifest.variant is None
            else None
        )
        records = _records(journal, checkpoint.boundary_sequence if checkpoint else 1)
        target = next(
            (
                item
                for item in journal.requests(
                    start=request.anchor.model_sequence, stop=request.anchor.model_sequence
                )
                if item.sequence == request.anchor.model_sequence
            ),
            None,
        )
        if target is None or manifest.recording_id != request.anchor.recording_id:
            _unsupported(UnsupportedCause.TARGET)
        assert target is not None
        headless = manifest.headless
        if (
            headless is None
            or manifest.template is None
            or manifest.seed is None
            or manifest.seed != headless.start_receipt.seed
        ):
            _unsupported(UnsupportedCause.INITIAL_CONDITIONS)
        latest: native.Observation | None = None
        boundary: tuple[int, int, native.Observation] | None = None
        target_observation: native.Observation | None = None
        target_selected = False
        spans: list[ReplaySpan] = []
        pending: list[ReplayStep] = []
        stopped = False
        follow: list[ReplaySpan] = []
        end_sequence: int | None = None
        cursor = checkpoint.boundary_cursor if checkpoint else 0
        for record in records:
            if record.sequence >= target.sequence and not target_selected:
                if pending or target.confirmed_operation_cursor != cursor:
                    _unsupported(UnsupportedCause.TARGET, target.sequence)
                target_observation = latest
                target_selected = True
                if target_observation is None:
                    _unsupported(UnsupportedCause.TARGET, target.sequence)
            reply = record.reply
            if reply is None:
                _unsupported(UnsupportedCause.HISTORY, record.sequence)
            assert reply is not None
            if isinstance(record.request, Settle) and stopped:
                _unsupported(UnsupportedCause.HISTORY, record.sequence)
            step = _confirmed_step(record, latest)
            if step is not None:
                if step.cursor != cursor + 1:
                    _unsupported(UnsupportedCause.HISTORY, record.sequence)
                cursor = step.cursor
                pending.append(step)
            elif isinstance(record.request, Settle):
                stopped = True
            if record.confirmed_operation_cursor != cursor:
                _unsupported(UnsupportedCause.HISTORY, record.sequence)
            if reply.observations:
                if pending:
                    assert latest is not None
                    span = ReplaySpan(latest, tuple(pending), reply.observations[-1])
                    if pending[0].sequence < target.sequence:
                        spans.append(span)
                    else:
                        assert target_observation is not None
                        if _ends_follow_on(target_observation, span, stopped):
                            end_sequence = record.sequence
                        follow.append(span)
                    pending.clear()
                stopped = False
                latest = reply.observations[-1]
                state = latest.state
                if (
                    record.sequence < target.sequence
                    and isinstance(state, native.RunState)
                    and state.screen is native.RunScreen.MAP
                    and latest.input_readiness is native.InputReadiness.READY
                    and state.selection is None
                    and state.actions
                ):
                    boundary = (record.sequence, record.confirmed_operation_cursor, latest)
            if end_sequence is not None:
                break
        if pending:
            _unsupported(UnsupportedCause.HISTORY, pending[-1].sequence)
        if target_observation is None:
            target_observation = latest
        if target_observation is None or not (
            isinstance(target_observation.state, native.CombatState)
            or (
                (
                    isinstance(request.endpoint, RunEndSpec)
                    or isinstance(request.endpoint, AfterDecisionsSpec)
                    and request.endpoint.count == 1
                )
                and (
                    _card_reward_selection(target_observation)
                    or bool(_available_card_rewards(target_observation))
                )
            )
        ):
            _unsupported(UnsupportedCause.TARGET, target.sequence)
        assert target_observation is not None
        if end_sequence is None:
            _unsupported(UnsupportedCause.FOLLOW_ON, target.sequence)
        first_gap = min((gap.first_sequence for gap in journal.gaps), default=None)
        if first_gap is not None and first_gap <= end_sequence:
            _unsupported(UnsupportedCause.HISTORY, first_gap)
        if boundary is None:
            _unsupported(UnsupportedCause.NO_BOUNDARY)
        assert boundary is not None
        sequence, cursor, observation = boundary
        if observation.state.progress.room_type not in LOADABLE_ROOM_TYPES:
            _unsupported(UnsupportedCause.BOUNDARY, sequence)
        if target.confirmed_operation_cursor < cursor:
            _unsupported(UnsupportedCause.TARGET, target.sequence)
        return AdmissionPlan(
            archive_sha256,
            SourceRef(
                archive=journal.path.resolve(),
                anchor=request.anchor,
                semantic_digest=target.semantic_digest,
                target_cursor=target.confirmed_operation_cursor,
            ),
            manifest,
            sequence,
            cursor,
            observation,
            tuple(span for span in spans if span.steps[-1].cursor <= cursor),
            tuple(
                span
                for span in spans
                if cursor < span.steps[-1].cursor <= target.confirmed_operation_cursor
            ),
            target_observation,
            tuple(follow),
            staging,
        )


def _card_reward_selection(observation: native.Observation) -> bool:
    state = observation.state
    if not isinstance(state, native.RunState) or state.screen is not native.RunScreen.REWARDS:
        return False
    selection = state.selection
    if (
        observation.input_readiness is not native.InputReadiness.SELECTION
        or selection is None
        or selection.min != 0
        or selection.max != 1
        or selection.selected
        or not selection.candidates
        or not all(
            isinstance(observation.objects.get(ref), native.CardEntry)
            for ref in selection.candidates
        )
    ):
        return False
    return any(
        offer.kind is native.OfferKind.CARD and set(offer.contents) == set(selection.candidates)
        for offer in state.offers
    )


def _available_card_rewards(observation: native.Observation) -> tuple[native.Offer, ...]:
    state = observation.state
    if (
        not isinstance(state, native.RunState)
        or state.screen is not native.RunScreen.REWARDS
        or state.selection is not None
        or observation.input_readiness is not native.InputReadiness.READY
    ):
        return ()
    return tuple(
        offer
        for offer in state.offers
        if offer.kind is native.OfferKind.CARD
        and offer.contents
        and all(
            isinstance(observation.objects.get(ref), native.CardEntry) for ref in offer.contents
        )
        and any(action.enabled and action.ref in offer.actions for action in state.actions)
    )


def _reward_follow_on(target: native.Observation, span: ReplaySpan) -> bool:
    after = span.after
    if (
        after.input_readiness is not native.InputReadiness.READY
        or not isinstance(after.state, native.RunState)
        or after.state.screen is not native.RunScreen.REWARDS
        or after.state.selection is not None
    ):
        return False
    if len(span.steps) == 2:
        opened, picked = span.steps
        if (
            not isinstance(opened.step, native.Interact)
            or opened.boundary is not native.InputReadiness.SELECTION
            or not isinstance(picked.step, native.Select)
            or len(picked.step.refs) > 1
            or picked.boundary is not native.InputReadiness.READY
        ):
            return False
        for offer in _available_card_rewards(span.before):
            if (
                opened.step.action not in offer.actions
                or not set(picked.step.refs) <= set(offer.contents)
                or not any(
                    prior.ref == offer.ref and prior.contents == offer.contents
                    for prior in _available_card_rewards(target)
                )
            ):
                continue
            if picked.step.refs:
                return all(remaining.ref != offer.ref for remaining in after.state.offers)
            # Native Skip closes the selection and offers the same card reward again.
            return any(
                prior.ref == offer.ref and prior.contents == offer.contents
                for prior in _available_card_rewards(after)
            )
        return False
    if (
        len(span.steps) != 1
        or not _card_reward_selection(target)
        or not _card_reward_selection(span.before)
    ):
        return False
    state = span.before.state
    assert isinstance(state, native.RunState) and state.selection is not None
    step = span.steps[0].step
    if isinstance(step, native.Select):
        valid_choice = len(step.refs) <= 1 and set(step.refs) <= set(state.selection.candidates)
    elif isinstance(step, native.Interact):
        valid_choice = any(
            action.ref == step.action
            and action.enabled
            and action.subject in state.selection.candidates
            for action in state.actions
        )
    else:
        return False
    return valid_choice


class Artifact(StrEnum):
    REFERENCES = "references"
    BINDINGS = "bindings"
    EVIDENCE = "evidence"


class CaseStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()

    def artifact_path(self, group: Artifact, key: str) -> Path:
        path = self.directory / group / (key + ".json")
        if group is Artifact.EVIDENCE or path.exists():
            return path
        return path.with_suffix(".json.gz")

    def _immutable(self, path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / ("." + uuid4().hex)
        try:
            with temporary.open("xb") as destination:
                destination.write(content)
                destination.flush()
                os.fsync(destination.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != content:
                    raise ArchiveError(
                        "An immutable case dependency already has different content."
                    ) from None
        finally:
            temporary.unlink(missing_ok=True)

    def content(self, group: Artifact, value: native.WireModel) -> str:
        content = value.model_dump_json().encode()
        if group is not Artifact.EVIDENCE:
            # Neighboring reads repeat the deck, descriptions and native identity bindings.
            content = gzip.compress(content, compresslevel=3, mtime=0)
        key = sha256(content).hexdigest()
        self._immutable(self.artifact_path(group, key), content)
        return key

    def _read(self, group: Artifact, key: str) -> bytes:
        path = self.artifact_path(group, key)
        content = path.read_bytes()
        if sha256(content).hexdigest() != key:
            raise ArchiveError("A case dependency has changed.")
        return gzip.decompress(content) if path.suffix == ".gz" else content

    def checkpoint_path(self, checkpoint: CheckpointRef) -> Path:
        path = self.directory / "checkpoints" / checkpoint.sha256 / "current_run.save"
        if path.stat().st_size != checkpoint.bytes or digest(path) != checkpoint.sha256:
            raise ArchiveError("A case checkpoint has changed.")
        return path

    def retain_checkpoint(self, checkpoint: CheckpointRef, path: Path) -> None:
        if path.stat().st_size != checkpoint.bytes or digest(path) != checkpoint.sha256:
            raise ArchiveError("The captured checkpoint does not match its native proof.")
        self._immutable(
            self.directory / "checkpoints" / checkpoint.sha256 / "current_run.save",
            path.read_bytes(),
        )

    def binding(self, case: Case) -> ShortcutBinding:
        return ShortcutBinding.model_validate_json(self._read(Artifact.BINDINGS, case.binding))

    def reference(self, binding: ShortcutBinding) -> Reference:
        return Reference.model_validate_json(self._read(Artifact.REFERENCES, binding.reference))

    def load(self, case_id: str) -> Case:
        case_id = TypeAdapter(CaseId).validate_python(case_id)
        case = Case.model_validate_json((self.directory / "cases" / f"{case_id}.json").read_bytes())
        if case.id != case_id:
            raise ArchiveError("The requested case identity has changed.")
        if case.archive_sha256 is not MISSING:
            case.check_archive(Journal.archive_sha256(case.source.archive))
        self.checkpoint_path(case.checkpoint)
        self.reference(self.binding(case))
        self._read(Artifact.EVIDENCE, case.evidence)
        with closing(Journal.open(case.source.archive)) as journal:
            if journal.manifest.recording_id != case.source.anchor.recording_id:
                raise ArchiveError("The referenced source recording has changed.")
            target = journal.request(case.source.anchor.model_sequence)
            if (
                target.semantic_digest != case.source.semantic_digest
                or target.confirmed_operation_cursor != case.source.target_cursor
            ):
                raise ArchiveError("The referenced source request has changed.")
        return case

    def existing(self, source: SourceRef, sequence: int) -> CheckpointRef | None:
        for path in sorted((self.directory / "cases").glob("*.json")):
            case = Case.model_validate_json(path.read_bytes())
            if (
                case.source.anchor.recording_id == source.anchor.recording_id
                and case.checkpoint.boundary_sequence == sequence
            ):
                return self.load(path.stem).checkpoint
        return None

    def publish(self, case: Case) -> None:
        self.checkpoint_path(case.checkpoint)
        self.reference(self.binding(case))
        self._read(Artifact.EVIDENCE, case.evidence)
        self._immutable(
            self.directory / "cases" / f"{case.id}.json", case.model_dump_json().encode()
        )


async def admit_case(
    request: AdmissionRequest, launch: NativeLaunch, store: CaseStore
) -> AdmissionResult:
    from sts2_harness_eval.native import NativeRestorer

    stage = Stage.PREPARATION
    result: AdmissionResult
    try:
        if (store.directory / "cases" / f"{request.id}.json").exists():
            return Unsupported(cause=UnsupportedCause.CASE_EXISTS, sequence=None)
        store.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".admission-", dir=store.directory) as temporary:
            plan = plan_admission(request, Path(temporary))
            async with reach(request.archive, request.anchor) as reached:
                if not isinstance(reached, Reached):
                    _unsupported(UnsupportedCause.HISTORY, reached.sequence)
                assert isinstance(reached, Reached)
                if (
                    reached.confirmed_operation_cursor != plan.source.target_cursor
                    or reached.semantic_digest != plan.source.semantic_digest
                ):
                    _unsupported(UnsupportedCause.HISTORY, request.anchor.model_sequence)
            restorer = NativeRestorer(launch, store)
            stage = Stage.CAPTURE
            captured = await restorer.capture(
                plan, store.existing(plan.source, plan.boundary_sequence)
            )
            store.retain_checkpoint(captured.checkpoint, captured.save)
            reference_key = store.content(Artifact.REFERENCES, captured.reference)
            binding = ShortcutBinding(
                suffix=captured.suffix,
                target=captured.target,
                follow_on=captured.follow_on,
                reference=reference_key,
            )
            binding_key = store.content(Artifact.BINDINGS, binding)
            captured_evidence = store.content(
                Artifact.EVIDENCE, AdmissionEvidence(request=request, stage=Stage.LOAD, result=None)
            )
            provisional = Case(
                archive_sha256=plan.archive_sha256,
                id=request.id,
                source=plan.source,
                checkpoint=captured.checkpoint,
                binding=binding_key,
                evidence=captured_evidence,
                endpoint=request.endpoint,
            )
            stage = Stage.LOAD
            async with restorer.loaded(provisional) as loaded:
                await restorer.verify_follow_on(loaded, plan, captured.reference, binding)
                differences = loaded.differences
        stage = Stage.PUBLICATION
        result = Admitted(case_id=request.id)
        evidence_key = store.content(
            Artifact.EVIDENCE,
            AdmissionEvidence(request=request, stage=stage, result=result, differences=differences),
        )
        store.publish(provisional.model_copy(update={"evidence": evidence_key}))
        return result
    except AdmissionFailure as error:
        result = error.result
    except VerificationFailure as error:
        result = (
            Unsupported(cause=UnsupportedCause.IDENTITY, sequence=error.sequence)
            if error.unsupported
            else Mismatch(
                relation=error.relation, sequence=error.sequence, field_path=error.field_path
            )
        )
    except CheckpointRejected:
        result = Unsupported(cause=UnsupportedCause.NATIVE_REJECTED, sequence=None)
    except CheckpointUncertain:
        result = Incomplete(stage=stage, cause=IncompleteCause.NATIVE_UNCERTAIN)
    except (OSError, ArchiveError, httpx.HTTPError, TimeoutError):
        result = Incomplete(stage=stage, cause=IncompleteCause.IO)
    except ValidationError:
        result = Incomplete(stage=stage, cause=IncompleteCause.PROTOCOL)
    except (HeadlessError, TemplateError):
        result = Incomplete(stage=stage, cause=IncompleteCause.STARTUP)
    except (ClientUnavailable, GameReadError, ControlWriteError, GameLifetimeEnded):
        result = Incomplete(stage=stage, cause=IncompleteCause.NATIVE_UNCERTAIN)
    try:
        store.content(
            Artifact.EVIDENCE, AdmissionEvidence(request=request, stage=stage, result=result)
        )
    except (OSError, ArchiveError):
        return Incomplete(stage=stage, cause=IncompleteCause.IO)
    return result
