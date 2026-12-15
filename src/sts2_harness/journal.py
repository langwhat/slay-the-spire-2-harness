"""One dependency sequence with compressed content-addressed game and model evidence."""

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import zlib
from collections.abc import Awaitable, Callable, Generator
from contextlib import ExitStack, closing, contextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from importlib import metadata
from pathlib import Path
from typing import Annotated, Literal, Self, TypedDict

from pydantic import (
    MISSING,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from sts2_harness.capacity import (
    CapacityClassifierConfig,
    CapacityPolicy,
    CompactionDecision,
    ModelAttemptReference,
    RecoveryComparison,
    RecoveryDecision,
)
from sts2_harness.client import ClientFailureKind
from sts2_harness.client import models as native
from sts2_harness.deck import CardChoiceCompletion
from sts2_harness.diagnostics import (
    Diagnostics,
    Event,
    EventKind,
    RecordingGap,
    RecordingSealFailed,
)
from sts2_harness.execution.reason_display import ViewerReason
from sts2_harness.game import (
    Admit,
    Admitted,
    CardRewardClosed,
    CardRewardOpened,
    Catalog,
    Cataloged,
    CloseCardReward,
    ControlFailure,
    Endpoint,
    GameFailure,
    GameIO,
    GameReply,
    GameRequest,
    GameSuccess,
    Inspect,
    Inspected,
    IOFailure,
    LifetimeEnded,
    NativeAttempt,
    NativeReply,
    Observe,
    Observed,
    OpenCardReward,
    OperationKind,
    Pause,
    Present,
    Presented,
    ReadFailure,
    Resumed,
    Settle,
    Settlement,
    Stopped,
)
from sts2_harness.journal_models import (
    MATERIAL_REPLY,
    MATERIAL_REQUEST,
    MESSAGE,
    BlobCollector,
    BlobDecoding,
    BlobEncoding,
    BlobKind,
    ConfigurationSnapshot,
    DeckContextPolicy,
    HandoffRecord,
    InputDelta,
    MaterialFailed,
    MaterialKind,
    MaterialRecord,
    MaterialReply,
    MaterialRequest,
    MaterialSnapshot,
    MessageSnapshot,
    ModelAttempt,
    ModelRecord,
    PreparationBaseline,
    PreparationEvidence,
    PreparationInput,
    PreparationReferences,
    RecordedPreparation,
    RecordedRecovery,
    RecordedVariantPrefixPreparation,
    RecoveryRecord,
    SkillListing,
    ToolSet,
    VariantPrefixOutcome,
    VariantPrefixPreparation,
)
from sts2_harness.llm.messages import FailureKind
from sts2_harness.note_values import InitialNotes
from sts2_harness.results import HandoffCompletion, Reason

_WRITE_TIMEOUT_SECONDS = 0.1
CURRENT_ARCHIVE_SCHEMA: Literal[22] = 22


class CoreIdentity(TypedDict):
    core_version: str
    core_revision: str | None


def current_core_identity() -> CoreIdentity:
    return {
        "core_version": metadata.version("sts2-harness"),
        "core_revision": _checkout_revision(),
    }


def _checkout_revision() -> str | None:
    try:
        source = Path(__file__).resolve().parent.parent
        root = source.parent
        # A wheel installed in a virtual environment may sit inside an unrelated checkout.
        if source.name != "src" or not (root / ".git").exists():
            return None
        # Callers such as Git hooks may set variables that point to a different repository.
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        head = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=root,
            env=env,
            capture_output=True,
            check=True,
            timeout=3,
        ).stdout
        status = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=normal"],
            cwd=root,
            env=env,
            capture_output=True,
            check=True,
            timeout=3,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    revision = head.strip().decode("ascii")
    return f"{revision}-dirty" if status else revision


class StandardCharacter(StrEnum):
    IRONCLAD = "IRONCLAD"
    SILENT = "SILENT"
    REGENT = "REGENT"
    NECROBINDER = "NECROBINDER"
    DEFECT = "DEFECT"
    FOOL = "FOOL"


class HeadlessGameMode(StrEnum):
    STANDARD = "standard"
    DREAD = "dread"


class NativeStartReceipt(native.WireModel):
    status: Literal["completed"]
    effect_verified: Literal[True]
    reason_code: str | None
    seed: native.Nonempty


class HeadlessInitialConditions(native.WireModel):
    requested_character: StandardCharacter
    requested_ascension: Annotated[int, Field(ge=0, le=10)]
    requested_game_mode: HeadlessGameMode | MISSING = MISSING
    effective_settings_sha256: str
    game_assembly_sha256: str
    mod_version: str
    mod_sha256: str
    start_receipt: NativeStartReceipt
    initial_control: native.ControlReply
    initial_observation_sha256: str


class ParentPrefix(native.WireModel):
    archive: Path
    recording_id: native.Nonempty
    before_sequence: Annotated[int, Field(gt=0)]
    archive_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]

    @field_validator("archive")
    @classmethod
    def _absolute_archive(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("A parent recording archive path must be absolute.")
        return value


class SessionMaterials(native.WireModel):
    entry_documents_enabled: bool
    act_guidance: dict[int, tuple[str, ...]]
    battle_guidance: tuple[str, ...]
    # Existing manifests may record this; sessions deliver no candidate links.
    candidate_links_enabled: bool = False


class Manifest(native.WireModel):
    schema_version: Literal[21, 22] = CURRENT_ARCHIVE_SCHEMA
    scope: Literal["game_model_material_control"] = "game_model_material_control"
    exact_replay_supported: Literal[False] = False
    model_requests_supported: Literal[True] = True
    recording_id: str
    core_version: str
    core_revision: str | None = None
    game_instance_id: str
    run_id: str
    materials: SessionMaterials
    capacity_policy: CapacityPolicy = CapacityPolicy()
    minimal: bool = False
    shadow_ahead: bool = False
    lookahead_policy: str | None = None
    run_context_policy: Literal["node_local_v1", "act_local_v1"] = "act_local_v1"
    deck_context_policy: DeckContextPolicy = DeckContextPolicy.NODE_LOCAL_V1
    state_format: Literal["sections_v2"] = "sections_v2"
    seed: str | None = None
    template: str | None = None
    initial_notes: InitialNotes | None = None
    game_version: str | None = None
    headless: HeadlessInitialConditions | None = None
    parent: ParentPrefix | None = None
    variant: 'Annotated[HistoricalVariant | SceneVariant, Field(discriminator="mode")] | None' = (
        None
    )

    @model_validator(mode="after")
    def archive_conditions(self) -> Self:
        if self.schema_version == 21 and self.core_revision is not None:
            raise ValueError("Core revisions require archive schema 22.")
        if not isinstance(self.variant, SceneVariant):
            return self
        initial = self.variant.initial
        location = initial.observation.location
        if (
            self.parent is not None
            or self.headless is not None
            or self.initial_notes is None
            or self.game_instance_id != location.game_instance_id
            or self.run_id != location.run_id
            or self.seed != initial.restore.canonical_seed
            or self.template != initial.template
            or self.game_version != initial.game_version
            or initial.control.mode is not native.ControlIntent.RUNNING
            or not isinstance(initial.observation.state, (native.RunState, native.CombatState))
        ):
            raise ValueError("Scene initial conditions do not match the fresh recording.")
        return self


class ArchivedReplacement(native.WireModel):
    material_id: native.Nonempty
    expected_versions: frozenset[native.Nonempty]
    replacement: MaterialSnapshot


class HistoricalVariant(native.WireModel):
    """Immutable material declaration and its original case evidence."""

    mode: Literal["historical"] = "historical"
    case_id: native.Nonempty
    case_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    source: ParentPrefix
    replacements: tuple[ArchivedReplacement, ...]


class SceneSource(native.WireModel):
    archive: Path
    recording_id: native.Nonempty
    model_sequence: Annotated[int, Field(gt=0)]
    archive_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SceneRestore(native.WireModel):
    checkpoint_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    checkpoint_bytes: Annotated[int, Field(gt=0)]
    canonical_seed: native.Nonempty
    game_mode: native.Nonempty
    character: native.Nonempty
    ascension: Annotated[int, Field(ge=0)]
    act: Annotated[int, Field(ge=1)]
    floor: Annotated[int, Field(ge=0)]
    route: native.RouteKey
    native_run_instance_id: Annotated[int, Field(ge=0)]
    native_revision: Annotated[int, Field(ge=0)]


class SceneInitialConditions(native.WireModel):
    observation: native.Observation
    control: native.ControlReply
    restore: SceneRestore
    template: str
    game_version: str
    effective_settings_sha256: str
    game_assembly_sha256: str
    mod_version: str
    mod_sha256: str


class SceneVariant(native.WireModel):
    """Fresh software history with independent restore provenance."""

    mode: Literal["scene"] = "scene"
    case_id: native.Nonempty
    case_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    source: SceneSource
    replacements: tuple[ArchivedReplacement, ...]
    initial: SceneInitialConditions
    mutation: JsonValue | MISSING = MISSING
    mutation_stage: native.Nonempty | MISSING = MISSING


class GapCause(StrEnum):
    STORAGE_UNAVAILABLE = "storage_unavailable"
    SHADOW_DIVERGENCE = "shadow_divergence"


class RecordingAvailability(native.WireModel):
    manifest_persisted: bool
    error: GapCause | None


class Gap(native.WireModel):
    first_sequence: int
    last_sequence: int
    cause: GapCause = GapCause.STORAGE_UNAVAILABLE


class RecordedResult(native.WireModel):
    outcome: GameSuccess | GameFailure
    observations: tuple[native.Observation, ...]


class AttemptEvidence(NativeAttempt):
    index: int
    encoding_digest: str


class Record(native.WireModel):
    sequence: int
    confirmed_operation_cursor: int
    operation_id: str | None
    request: GameRequest
    reply: RecordedResult | None
    attempts: tuple[AttemptEvidence, ...]


class StoredReply(native.WireModel):
    outcome: str
    observations: tuple[str, ...]


class RecordedViewerReason(ViewerReason):
    id: int
    sequence: int
    cursor: int


class ArchiveError(Exception):
    """An invalid configuration, unsupported archive, or corrupt recorded evidence."""


_REQUEST = TypeAdapter(GameRequest)
_OUTCOME = TypeAdapter(GameSuccess | GameFailure)
_NATIVE = TypeAdapter(NativeReply)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS manifest (singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blobs (digest TEXT PRIMARY KEY,
    content BLOB NOT NULL, kind TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS records (sequence INTEGER PRIMARY KEY, cursor INTEGER NOT NULL,
    kind TEXT NOT NULL, operation_id TEXT, request TEXT NOT NULL, reply TEXT);
CREATE TABLE IF NOT EXISTS attempts (sequence INTEGER NOT NULL, attempt INTEGER NOT NULL,
    endpoint TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(sequence,attempt));
CREATE TABLE IF NOT EXISTS model_requests (sequence INTEGER PRIMARY KEY, cursor INTEGER NOT NULL,
    role TEXT NOT NULL, stream TEXT NOT NULL, position INTEGER NOT NULL, input TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0, failure TEXT);
CREATE TABLE IF NOT EXISTS model_attempts (sequence INTEGER NOT NULL, attempt INTEGER NOT NULL,
    value TEXT NOT NULL, PRIMARY KEY(sequence,attempt));
CREATE TABLE IF NOT EXISTS model_recoveries (sequence INTEGER PRIMARY KEY, value TEXT NOT NULL);
-- Optional audit table in schema 22; older archives fall back to legacy ModelAttempt.handoff.
CREATE TABLE IF NOT EXISTS handoff_completions (sequence INTEGER PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS card_choices (stream TEXT NOT NULL, call_id TEXT NOT NULL,
    value TEXT NOT NULL, PRIMARY KEY(stream,call_id));
-- Optional presentation table in schema 22; sanitized viewer captions separate from raw model args.
CREATE TABLE IF NOT EXISTS viewer_reasons (id INTEGER PRIMARY KEY AUTOINCREMENT,
    sequence INTEGER NOT NULL, cursor INTEGER NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS variant_preparations (timeline_index INTEGER PRIMARY KEY,
    source_model_sequence INTEGER UNIQUE NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS materials (sequence INTEGER PRIMARY KEY, cursor INTEGER NOT NULL,
    request TEXT NOT NULL, reply TEXT);
CREATE TABLE IF NOT EXISTS summaries (sequence INTEGER PRIMARY KEY, cursor INTEGER NOT NULL,
    kind TEXT NOT NULL, role TEXT, node_id TEXT, is_error INTEGER NOT NULL, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS summary_selection ON summaries(kind,role,node_id,is_error,sequence);
CREATE TABLE IF NOT EXISTS gaps (first_sequence INTEGER PRIMARY KEY,
    last_sequence INTEGER NOT NULL, cause TEXT NOT NULL);
"""


class DependencyKind(StrEnum):
    MODEL = "model"
    MATERIAL = "material"


@dataclass
class _NativeFailures:
    cause: ClientFailureKind | native.ErrorCode
    count: int = 1
    pending: bool = True


class Journal:
    def __init__(
        self, path: Path, manifest: Manifest, *, diagnostics: Diagnostics | None = None
    ) -> None:
        self.path = path
        self.manifest = manifest
        self._resources = ExitStack()
        self.diagnostics = diagnostics or Diagnostics.console(manifest.recording_id)
        if diagnostics is None:
            self._resources.callback(self.diagnostics.close)
        self._sequence = 0
        self._stream_bases: dict[str, tuple[int, tuple[str, ...]]] = {}
        self._stream_positions: dict[str, int] = {}
        self._cursor = 0
        self._boundary: tuple[int, native.Location] | None = None
        self._pending_gaps: list[Gap] = []
        self._active_request: GameRequest | None = None
        self._active_sequence: int | None = None
        self._native_failures: dict[Endpoint, _NativeFailures] = {}
        self._active_attempt = 0
        self._read_only = False
        self._initialized = False
        self._wal_connection: sqlite3.Connection | None = None
        self._owns_path = False
        self._storage_error: GapCause | None = None
        self._parent: Journal | None = None

    @staticmethod
    def archive_sha256(path: Path) -> str:
        """Hash a standalone sealed archive without binding transient WAL pages."""
        try:
            with path.open("rb") as source:
                if source.read(20)[18:20] != b"\x01\x01":
                    raise ArchiveError("A sealed standalone recording archive is required.")
                source.seek(0)
                return hashlib.file_digest(source, "sha256").hexdigest()
        except OSError:
            raise ArchiveError("Cannot read the sealed recording archive.") from None

    @classmethod
    def create(
        cls, path: Path, manifest: Manifest, *, diagnostics: Diagnostics | None = None
    ) -> "Journal":
        if not manifest.recording_id or not manifest.core_version:
            raise ArchiveError("Recording identity and core version are required.")
        if path.exists() or path.is_symlink():
            raise ArchiveError("A recording archive already exists at that path.")
        if path.parent.exists() and not path.parent.is_dir():
            raise ArchiveError("The recording parent must be a directory.")
        supplied = diagnostics
        diagnostics = diagnostics or Diagnostics(manifest.recording_id, directory=path.parent)
        journal = cls(path, manifest, diagnostics=diagnostics)
        if supplied is None:
            journal._resources.callback(diagnostics.close)
        try:
            journal._inherit_parent()
        except ArchiveError:
            journal._resources.close()
            raise
        try:
            journal._initialize()
        except (OSError, sqlite3.OperationalError) as error:
            journal._storage_error = GapCause.STORAGE_UNAVAILABLE
            journal.diagnostics.emit(RecordingGap.capture(error))
        return journal

    def _inherit_parent(self) -> None:
        prefix = self.manifest.parent
        if prefix is None:
            return
        digest = self.archive_sha256(prefix.archive)
        if digest != prefix.archive_sha256:
            raise ArchiveError("The parent recording has changed.")
        parent = Journal.open(prefix.archive)
        self._resources.callback(parent.close)
        if parent.manifest.recording_id != prefix.recording_id:
            raise ArchiveError("The parent recording identity differs.")
        inherited = self.manifest.model_copy(
            update={
                "schema_version": parent.manifest.schema_version,
                "recording_id": parent.manifest.recording_id,
                "core_version": parent.manifest.core_version,
                "core_revision": parent.manifest.core_revision,
                "parent": parent.manifest.parent,
                "variant": parent.manifest.variant,
            }
        )
        if inherited != parent.manifest:
            raise ArchiveError("The branch initial conditions differ from its parent recording.")
        variant = self.manifest.variant
        if parent.manifest.variant is not None and variant != parent.manifest.variant:
            raise ArchiveError("A candidate branch must retain its immutable material declaration.")
        if (
            isinstance(variant, HistoricalVariant)
            and parent.manifest.variant is None
            and variant.source != prefix
        ):
            raise ArchiveError("The material declaration does not identify its original prefix.")
        targets = parent.summaries(
            kind=DependencyKind.MODEL,
            start=prefix.before_sequence,
            stop=prefix.before_sequence,
        )
        if not targets:
            raise ArchiveError("The branch target is not a recorded model request.")
        target = targets[0]
        assert isinstance(target, ModelSummary)
        self._sequence = prefix.before_sequence - 1
        self._cursor = target.confirmed_operation_cursor
        for summary in parent.summaries(kind=DependencyKind.MODEL, stop=self._sequence):
            assert isinstance(summary, ModelSummary)
            self._stream_positions[summary.stream] = max(
                self._stream_positions.get(summary.stream, 0), summary.position
            )
        for record in reversed(parent.operations(stop=self._sequence)):
            reply = record.reply
            if reply is not None:
                if (
                    isinstance(
                        reply.outcome, (LifetimeEnded, IOFailure, ReadFailure, ControlFailure)
                    )
                    or _result(reply.outcome)[0] is ResultKind.UNKNOWN
                ):
                    break
                if reply.observations:
                    location = reply.observations[-1].location
                    if (
                        location.game_instance_id == self.manifest.game_instance_id
                        and location.run_id == self.manifest.run_id
                        and not any(
                            gap.first_sequence < prefix.before_sequence
                            and gap.last_sequence >= record.sequence
                            for gap in parent.gaps
                        )
                    ):
                        self._boundary = (record.confirmed_operation_cursor, location)
                    break
            if isinstance(record.request, (Settle, Pause)):
                break
        self._parent = parent

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self._owns_path:
            try:
                with self.path.open("xb"):
                    pass
            except FileExistsError:
                raise ArchiveError("The recording path is occupied by another archive.") from None
            self._owns_path = True
        with ExitStack() as resources:
            connection = resources.enter_context(
                closing(
                    sqlite3.connect(
                        self.path, timeout=_WRITE_TIMEOUT_SECONDS, check_same_thread=False
                    )
                )
            )
            with connection:
                if connection.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                    raise sqlite3.OperationalError("Cannot enable concurrent recording reads.")
                connection.executescript(_SCHEMA)
                omitted = {"core_revision"} if self.manifest.schema_version == 21 else None
                connection.execute(
                    "INSERT OR REPLACE INTO manifest VALUES (1,?)",
                    (self.manifest.model_dump_json(exclude=omitted),),
                )
            # Only holds WAL resources after initialization; cleanup may run on another thread.
            self._wal_connection = connection
            self._resources.enter_context(resources.pop_all())
        self._initialized = True

    @property
    def availability(self) -> RecordingAvailability:
        return RecordingAvailability(
            manifest_persisted=self._initialized, error=self._storage_error
        )

    @classmethod
    def read_manifest(cls, path: Path) -> Manifest:
        """Read local metadata without following parents or expanding evidence bodies."""
        try:
            with closing(cls._read_connection(path)) as connection:
                rows = connection.execute("SELECT value FROM manifest").fetchall()
                if len(rows) != 1 or not isinstance(rows[0][0], str):
                    raise ArchiveError("The recording manifest is missing or ambiguous.")
                manifest = Manifest.model_validate_json(rows[0][0])
                cls._check_capacity_policy(manifest)
                if not manifest.recording_id or not manifest.core_version:
                    raise ArchiveError("Recording identity and core version are required.")
                cls._check_summaries(connection)
                return manifest
        except (OSError, sqlite3.Error, ValidationError):
            raise ArchiveError(
                "Cannot read the recording manifest or its schema is unsupported."
            ) from None

    @classmethod
    def open(cls, path: Path) -> "Journal":
        try:
            with closing(cls._read_connection(path)) as connection:
                row = connection.execute("SELECT value FROM manifest").fetchone()
                if row is None or not isinstance(row[0], str):
                    raise ArchiveError("The recording manifest is missing.")
                manifest = Manifest.model_validate_json(row[0])
                cls._check_capacity_policy(manifest)
                cls._check_summaries(connection)
                sequence, cursor = connection.execute(
                    "SELECT COALESCE(MAX(sequence),0), COALESCE(MAX(cursor),0) FROM ("
                    "SELECT sequence,cursor FROM records UNION ALL "
                    "SELECT sequence,cursor FROM model_requests UNION ALL "
                    "SELECT sequence,cursor FROM materials)"
                ).fetchone()
                if not isinstance(sequence, int) or not isinstance(cursor, int):
                    raise ArchiveError("Invalid recording indexes.")
        except (OSError, sqlite3.Error, ValidationError):
            raise ArchiveError(
                "Cannot read the recording archive or its schema is unsupported."
            ) from None
        journal = cls(path, manifest)
        try:
            journal._inherit_parent()
        except ArchiveError:
            journal._resources.close()
            raise
        journal._sequence = max(journal._sequence, sequence)
        journal._cursor = max(journal._cursor, cursor)
        journal._read_only = True
        journal._initialized = True
        return journal

    @staticmethod
    def _check_capacity_policy(manifest: Manifest) -> None:
        if (
            "capacity_policy" not in manifest.model_fields_set
            or manifest.capacity_policy.model_fields_set != set(CapacityPolicy.model_fields)
            or manifest.capacity_policy.capacity_classifier_config.model_fields_set
            != set(CapacityClassifierConfig.model_fields)
        ):
            raise ArchiveError("The recording capacity policy is incomplete.")

    @staticmethod
    def _read_connection(path: Path) -> sqlite3.Connection:
        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)

    def _blob(self, connection: sqlite3.Connection, value: native.WireModel) -> str:
        collector = BlobCollector()
        content = value.model_dump_json(context=BlobEncoding(collector.collect)).encode()
        for kind, block in collector.blocks.values():
            self._content_blob(connection, block, kind)
        return self._content_blob(connection, content)

    @staticmethod
    def _content_blob(
        connection: sqlite3.Connection,
        content: bytes,
        kind: BlobKind = BlobKind.VALUE,
    ) -> str:
        digest = hashlib.sha256(content).hexdigest()
        connection.execute(
            "INSERT OR IGNORE INTO blobs VALUES (?,?,?)",
            (digest, zlib.compress(content), kind.value),
        )
        return digest

    @staticmethod
    def _read_blob(connection: sqlite3.Connection, digest: str) -> bytes:
        row = connection.execute("SELECT content FROM blobs WHERE digest=?", (digest,)).fetchone()
        if row is None or not isinstance(row[0], bytes):
            raise ArchiveError("A recording content block is missing.")
        try:
            content = zlib.decompress(row[0])
        except zlib.error:
            raise ArchiveError("A recording content block is corrupt.") from None
        if hashlib.sha256(content).hexdigest() != digest:
            raise ArchiveError("A recording content block failed its integrity check.")
        return content

    def _allocate(self) -> int:
        if self._read_only:
            raise ArchiveError("An evidence reader cannot resume a recording.")
        if self._active_sequence is not None:
            raise RuntimeError("A recording dependency is already active.")
        self._sequence += 1
        self._active_sequence = self._sequence
        return self._sequence

    def record_variant_preparation(
        self,
        source: ModelRecord,
        preparation: PreparationEvidence,
        tools: ToolSet,
        *,
        protocol_encoding_digest: str | None,
        outcome: VariantPrefixOutcome,
        source_reply_sequence: int | None,
    ) -> None:
        if self._read_only or not isinstance(self.manifest.variant, HistoricalVariant):
            raise ArchiveError("Only a writable historical variant records prefix preparation.")
        with self._storage() as connection:
            if connection is None:
                raise ArchiveError("Cannot persist variant preparation.")
            # Appends need the preceding row's order and outcome. The evidence reader decodes
            # and verifies all of the stored model inputs when a recording is replayed.
            last = connection.execute(
                "SELECT timeline_index,source_model_sequence,value FROM variant_preparations "
                "ORDER BY timeline_index DESC LIMIT 1"
            ).fetchone()
            timeline_index = 1
            if last is not None:
                index, sequence, raw = last
                previous = VariantPrefixPreparation.model_validate_json(raw)
                if (
                    (index, sequence) != (previous.timeline_index, previous.source_model_sequence)
                    or source.sequence <= sequence
                    or previous.outcome is not VariantPrefixOutcome.SOURCE_REPLY
                ):
                    raise ArchiveError("Variant preparation order is inconsistent.")
                timeline_index = index + 1
            before_ref = self._blob(
                connection, PreparationInput(messages=preparation.input_before, tools=tools)
            )
            after_ref = (
                self._blob(
                    connection, PreparationInput(messages=preparation.input_after, tools=tools)
                )
                if preparation.input_after is not None
                else None
            )
            baseline_ref = (
                self._blob(connection, PreparationBaseline(message=preparation.baseline))
                if preparation.baseline is not None
                else None
            )
            collector = BlobCollector()
            encoding = BlobEncoding(collector.collect)
            encoded = (
                tuple(
                    message.model_dump_json(context=encoding).encode()
                    for message in preparation.input_after
                )
                if preparation.input_after is not None
                else None
            )
            value = VariantPrefixPreparation(
                **preparation.model_dump(exclude={"baseline", "input_before", "input_after"}),
                baseline_ref=baseline_ref,
                input_before_ref=before_ref,
                input_after_ref=after_ref,
                timeline_index=timeline_index,
                source_model_sequence=source.sequence,
                role=source.role,
                stream=source.stream,
                position=source.position,
                confirmed_operation_cursor=source.confirmed_operation_cursor,
                configuration_ref=self._blob(connection, source.configuration),
                semantic_digest=(
                    hashlib.sha256(b"[" + b",".join(encoded) + b"]").hexdigest()
                    if encoded is not None
                    else None
                ),
                protocol_encoding_digest=protocol_encoding_digest,
                outcome=outcome,
                source_reply_sequence=source_reply_sequence,
            )
            connection.execute(
                "INSERT INTO variant_preparations VALUES (?,?,?)",
                (value.timeline_index, source.sequence, value.model_dump_json()),
            )

    def variant_preparations(self) -> tuple[RecordedVariantPrefixPreparation, ...]:
        if not self.path.exists():
            return ()
        try:
            with closing(self._read_connection(self.path)) as connection:
                rows = connection.execute(
                    "SELECT timeline_index,source_model_sequence,value FROM variant_preparations "
                    "ORDER BY timeline_index"
                ).fetchall()
                decoding = BlobDecoding(lambda item: self._read_blob(connection, item))
                result: list[RecordedVariantPrefixPreparation] = []
                for index, (timeline_index, sequence, raw) in enumerate(rows, 1):
                    value = VariantPrefixPreparation.model_validate_json(raw)
                    parent = self.manifest.parent
                    if (
                        not isinstance(self.manifest.variant, HistoricalVariant)
                        or parent is None
                        or sequence > parent.before_sequence
                        or value.outcome is VariantPrefixOutcome.ANCHOR_READY
                        and sequence != parent.before_sequence
                        or value.outcome is VariantPrefixOutcome.SOURCE_REPLY
                        and (
                            sequence == parent.before_sequence
                            or value.source_reply_sequence is None
                            or value.source_reply_sequence < sequence
                            or value.source_reply_sequence >= parent.before_sequence
                        )
                    ):
                        raise ArchiveError("Variant preparation source boundary is inconsistent.")
                    if (timeline_index, sequence) != (index, value.source_model_sequence) or (
                        value.timeline_index != index
                        or result
                        and (
                            sequence <= result[-1].source_model_sequence
                            or result[-1].outcome is not VariantPrefixOutcome.SOURCE_REPLY
                        )
                    ):
                        raise ArchiveError("Variant preparation order is inconsistent.")
                    configuration = ConfigurationSnapshot.model_validate_json(
                        self._read_blob(connection, value.configuration_ref)
                    )
                    before = PreparationInput.model_validate_json(
                        self._read_blob(connection, value.input_before_ref), context=decoding
                    )
                    after = (
                        PreparationInput.model_validate_json(
                            self._read_blob(connection, value.input_after_ref), context=decoding
                        )
                        if value.input_after_ref is not None
                        else None
                    )
                    baseline = (
                        PreparationBaseline.model_validate_json(
                            self._read_blob(connection, value.baseline_ref), context=decoding
                        )
                        if value.baseline_ref is not None
                        else None
                    )
                    if after is not None:
                        collector = BlobCollector()
                        encoding = BlobEncoding(collector.collect)
                        encoded = tuple(
                            message.model_dump_json(context=encoding).encode()
                            for message in after.messages
                        )
                        digest = hashlib.sha256(b"[" + b",".join(encoded) + b"]").hexdigest()
                        if digest != value.semantic_digest:
                            raise ArchiveError("Variant semantic evidence is inconsistent.")
                    result.append(
                        RecordedVariantPrefixPreparation(
                            **value.model_dump(),
                            configuration=configuration,
                            before=before,
                            after=after,
                            baseline=baseline,
                        )
                    )
                return tuple(result)
        except (OSError, sqlite3.Error, ValidationError, ValueError):
            raise ArchiveError("Cannot decode variant preparation evidence.") from None

    def begin_model(
        self,
        role: native.DecisionOwner,
        stream: str,
        messages: tuple[MessageSnapshot, ...],
        tools: ToolSet,
        configuration: ConfigurationSnapshot,
        *,
        preparation: PreparationEvidence | None = None,
    ) -> int:
        if configuration.capacity_policy != self.manifest.capacity_policy:
            raise ArchiveError("Model capacity policy does not match the recording manifest.")
        if (
            preparation is not None
            and preparation.decision in (CompactionDecision.UNCHANGED, CompactionDecision.COMPACTED)
            and preparation.input_after is not None
        ):
            if preparation.input_after != messages:
                raise ArchiveError("Prepared model input does not match the recorded request.")
        sequence = self._allocate()
        position = self._stream_positions.get(stream, 0) + 1
        self._stream_positions[stream] = position
        collector = BlobCollector()
        encoding = BlobEncoding(collector.collect)
        encoded = tuple(message.model_dump_json(context=encoding).encode() for message in messages)
        digests = tuple(hashlib.sha256(message).hexdigest() for message in encoded)
        previous = self._stream_bases.get(stream)
        prefix = 0
        if previous is not None:
            for left, right in zip(previous[1], digests, strict=False):
                if left != right:
                    break
                prefix += 1
        with self._storage() as connection:
            if connection is not None:
                for kind, block in collector.blocks.values():
                    self._content_blob(connection, block, kind)
                suffix = tuple(
                    self._content_blob(connection, content) for content in encoded[prefix:]
                )
                preparation_ref = None
                if preparation is not None:
                    before_ref = self._blob(
                        connection, PreparationInput(messages=preparation.input_before, tools=tools)
                    )
                    after_ref = (
                        self._blob(
                            connection,
                            PreparationInput(messages=preparation.input_after, tools=tools),
                        )
                        if preparation.input_after is not None
                        else None
                    )
                    baseline_ref = (
                        self._blob(connection, PreparationBaseline(message=preparation.baseline))
                        if preparation.baseline is not None
                        else None
                    )
                    preparation_ref = self._blob(
                        connection,
                        PreparationReferences(
                            group_id=preparation.group_id,
                            baseline_ref=baseline_ref,
                            input_before_ref=before_ref,
                            estimate_before=preparation.estimate_before,
                            decision=preparation.decision,
                            input_after_ref=after_ref,
                            estimate_after=preparation.estimate_after,
                            retained_complete_group_id=preparation.retained_complete_group_id,
                            active_group_id=preparation.active_group_id,
                            validation=preparation.validation,
                        ),
                    )
                delta = InputDelta(
                    base_sequence=previous[0] if previous else None,
                    prefix_length=prefix,
                    suffix=suffix,
                    semantic_digest=hashlib.sha256(b"[" + b",".join(encoded) + b"]").hexdigest(),
                    tools=self._blob(connection, tools),
                    configuration=self._blob(connection, configuration),
                    preparation=preparation_ref,
                )
                connection.execute(
                    "INSERT INTO model_requests VALUES (?,?,?,?,?,?,0,NULL)",
                    (
                        sequence,
                        self._cursor,
                        role.value,
                        stream,
                        position,
                        self._blob(connection, delta),
                    ),
                )
                boundary = self._boundary
                self._write_summary(
                    connection,
                    ModelSummary(
                        sequence=sequence,
                        confirmed_operation_cursor=self._cursor,
                        role=role,
                        stream=stream,
                        position=position,
                        delivered=False,
                        failure=None,
                        physical_attempts=0,
                        input_messages=len(messages),
                        node_id=boundary[1].node_id
                        if boundary is not None and boundary[0] == self._cursor
                        else None,
                    ),
                )
        # A failed transaction must never become the base of a later suffix.
        if self._storage_error is None:
            self._stream_bases[stream] = (sequence, digests)
        return sequence

    def model_attempt(self, sequence: int, attempt: ModelAttempt) -> None:
        with self._storage() as connection:
            if connection is not None:
                connection.execute(
                    "INSERT OR REPLACE INTO model_attempts VALUES (?,?,?)",
                    (sequence, attempt.index, self._blob(connection, attempt)),
                )
                summary = self._read_summary(connection, sequence)
                if summary is not None:
                    self._write_summary(
                        connection, summary.model_copy(update={"physical_attempts": attempt.index})
                    )

    def record_card_choice(self, completion: CardChoiceCompletion) -> None:
        if self._read_only:
            raise ArchiveError("An evidence reader cannot record a card choice.")
        with self._storage() as connection:
            if connection is not None:
                connection.execute(
                    "INSERT INTO card_choices VALUES (?,?,?)",
                    (
                        completion.stream,
                        self._card_choice_key(completion),
                        self._blob(connection, completion),
                    ),
                )

    @staticmethod
    def _card_choice_key(completion: CardChoiceCompletion) -> str:
        if completion.batch_index is None:
            return completion.call_id
        return json.dumps((completion.call_id, completion.batch_index), separators=(",", ":"))

    def card_choices(self) -> tuple[CardChoiceCompletion, ...]:
        try:
            with closing(self._read_connection(self.path)) as connection:
                rows = connection.execute(
                    "SELECT stream,call_id,value FROM card_choices ORDER BY rowid"
                ).fetchall()
                result: list[CardChoiceCompletion] = []
                for stream, call_id, raw in rows:
                    value = CardChoiceCompletion.model_validate_json(
                        self._read_blob(connection, raw)
                    )
                    if (value.stream, self._card_choice_key(value)) != (stream, call_id):
                        raise ArchiveError("The card choice evidence identity is inconsistent.")
                    result.append(value)
                return tuple(result)
        except (OSError, sqlite3.Error, ValidationError):
            raise ArchiveError("Cannot decode the card choice evidence.") from None

    def record_viewer_reason(self, reason: ViewerReason) -> None:
        if self._read_only:
            raise ArchiveError("An evidence reader cannot record a viewer reason.")
        with self._storage() as connection:
            if connection is not None:
                connection.execute(
                    "INSERT INTO viewer_reasons(sequence,cursor,value) VALUES (?,?,?)",
                    (self._sequence, self._cursor, reason.model_dump_json()),
                )

    def viewer_reasons(self) -> tuple[RecordedViewerReason, ...]:
        try:
            with closing(self._read_connection(self.path)) as connection:
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='viewer_reasons'"
                ).fetchone()
                if exists is None:
                    return ()
                rows = connection.execute(
                    "SELECT id,sequence,cursor,value FROM viewer_reasons ORDER BY id"
                ).fetchall()
                return tuple(
                    RecordedViewerReason(
                        id=row_id,
                        sequence=sequence,
                        cursor=cursor,
                        **ViewerReason.model_validate_json(raw).model_dump(),
                    )
                    for row_id, sequence, cursor, raw in rows
                )
        except (OSError, sqlite3.Error, ValidationError):
            raise ArchiveError("Cannot decode the viewer reason presentation records.") from None

    def record_model_recovery(
        self,
        rejected: ModelAttemptReference,
        signal: str,
        candidate: PreparationInput | None,
        estimate: int | None,
        comparison: RecoveryComparison,
        decision: RecoveryDecision,
    ) -> None:
        with self._storage() as connection:
            if connection is not None:
                candidate_ref = self._blob(connection, candidate) if candidate is not None else None
                record = RecoveryRecord(
                    rejected=rejected,
                    signal=signal,
                    candidate_input_ref=candidate_ref,
                    candidate_input_digest=candidate_ref,
                    candidate_estimate=estimate,
                    comparison=comparison,
                    decision=decision,
                )
                connection.execute(
                    "INSERT INTO model_recoveries VALUES (?,?)",
                    (rejected.sequence, self._blob(connection, record)),
                )

    def link_model_recovery(self, rejected: ModelAttemptReference, retry_sequence: int) -> None:
        with self._storage() as connection:
            if connection is not None:
                row = connection.execute(
                    "SELECT value FROM model_recoveries WHERE sequence=?", (rejected.sequence,)
                ).fetchone()
                if row is None:
                    raise ArchiveError("The capacity recovery decision is missing.")
                record = RecoveryRecord.model_validate_json(self._read_blob(connection, row[0]))
                if (
                    record.rejected != rejected
                    or record.decision is not RecoveryDecision.RETRY
                    or record.retry_sequence is not None
                ):
                    raise ArchiveError("The capacity recovery link is inconsistent.")
                updated = record.model_copy(update={"retry_sequence": retry_sequence})
                connection.execute(
                    "UPDATE model_recoveries SET value=? WHERE sequence=?",
                    (self._blob(connection, updated), rejected.sequence),
                )

    def record_handoff(
        self, reference: ModelAttemptReference, completion: HandoffCompletion
    ) -> None:
        if self._read_only:
            raise ArchiveError("An evidence reader cannot record a handoff completion.")
        with self._storage() as connection:
            if connection is not None:
                record = HandoffRecord(attempt=reference, completion=completion)
                connection.execute(
                    "INSERT INTO handoff_completions VALUES (?,?)",
                    (reference.sequence, self._blob(connection, record)),
                )

    def finish_model(self, sequence: int, *, failure: FailureKind | None = None) -> None:
        with self._storage() as connection:
            if connection is not None:
                connection.execute(
                    "UPDATE model_requests SET delivered=?,failure=? WHERE sequence=?",
                    (int(failure is None), failure.value if failure else None, sequence),
                )
                summary = self._read_summary(connection, sequence)
                if summary is not None:
                    self._write_summary(
                        connection,
                        summary.model_copy(
                            update={"delivered": failure is None, "failure": failure}
                        ),
                    )

    def end_model(self) -> None:
        self._active_sequence = None

    def begin_material(self, request: MaterialRequest) -> int:
        sequence = self._allocate()
        with self._storage() as connection:
            if connection is not None:
                connection.execute(
                    "INSERT INTO materials VALUES (?,?,?,NULL)",
                    (sequence, self._cursor, self._blob(connection, request)),
                )
                self._write_summary(
                    connection,
                    MaterialSummary(
                        sequence=sequence,
                        confirmed_operation_cursor=self._cursor,
                        operation=request.kind,
                        complete=False,
                        failure=None,
                        role=request.role if isinstance(request, SkillListing) else None,
                    ),
                )
        return sequence

    def finish_material(self, sequence: int, reply: MaterialReply) -> None:
        with self._storage() as connection:
            if connection is not None:
                connection.execute(
                    "UPDATE materials SET reply=? WHERE sequence=?",
                    (self._blob(connection, reply), sequence),
                )
                summary = self._read_summary(connection, sequence)
                if summary is not None:
                    self._write_summary(
                        connection,
                        summary.model_copy(
                            update={
                                "complete": True,
                                "failure": reply.failure.value
                                if isinstance(reply, MaterialFailed)
                                else None,
                            }
                        ),
                    )

        self._active_sequence = None

    def requests(self, *, start: int = 1, stop: int | None = None) -> tuple[ModelRecord, ...]:
        prefix = self.manifest.parent
        inherited: tuple[ModelRecord, ...] = ()
        if prefix is not None:
            assert self._parent is not None
            inherited = self._parent.requests(
                start=start,
                stop=min(stop, prefix.before_sequence - 1)
                if stop is not None
                else prefix.before_sequence - 1,
            )
            start = max(start, prefix.before_sequence)
        try:
            with closing(self._read_connection(self.path)) as connection:
                has_handoffs = (
                    connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='handoff_completions'"
                    ).fetchone()
                    is not None
                )
                rows = connection.execute(
                    "SELECT sequence,cursor,role,stream,position,input,delivered,failure "
                    "FROM model_requests WHERE sequence>=? AND (? IS NULL OR sequence<=?) "
                    "ORDER BY sequence",
                    (start, stop, stop),
                ).fetchall()
                result: list[ModelRecord] = []
                for sequence, cursor, role, stream, position, digest, delivered, failure in rows:
                    delta = InputDelta.model_validate_json(self._read_blob(connection, digest))
                    chain = [delta]
                    seen = {sequence}
                    while chain[-1].base_sequence is not None:
                        base = chain[-1].base_sequence
                        if base in seen:
                            raise ArchiveError("A model input prefix has a cyclic base.")
                        seen.add(base)
                        row = connection.execute(
                            "SELECT input FROM model_requests WHERE sequence=?", (base,)
                        ).fetchone()
                        if row is None:
                            raise ArchiveError("A model input prefix base is missing.")
                        chain.append(
                            InputDelta.model_validate_json(self._read_blob(connection, row[0]))
                        )
                    messages: tuple[str, ...] = ()
                    for part in reversed(chain):
                        if part.prefix_length > len(messages):
                            raise ArchiveError("A model input prefix exceeds its durable base.")
                        messages = messages[: part.prefix_length] + part.suffix
                    content = tuple(self._read_blob(connection, item) for item in messages)
                    semantic_digest = hashlib.sha256(b"[" + b",".join(content) + b"]").hexdigest()
                    if semantic_digest != delta.semantic_digest:
                        raise ArchiveError("A model input failed its semantic integrity check.")
                    configuration = ConfigurationSnapshot.model_validate_json(
                        self._read_blob(connection, delta.configuration)
                    )
                    if (
                        "capacity_policy" not in configuration.model_fields_set
                        or configuration.capacity_policy.model_fields_set
                        != set(CapacityPolicy.model_fields)
                        or configuration.capacity_policy.capacity_classifier_config.model_fields_set
                        != set(CapacityClassifierConfig.model_fields)
                        or configuration.capacity_policy != self.manifest.capacity_policy
                    ):
                        raise ArchiveError(
                            "Model capacity policy does not match the recording manifest."
                        )
                    attempt_rows = connection.execute(
                        "SELECT attempt,value FROM model_attempts "
                        "WHERE sequence=? ORDER BY attempt",
                        (sequence,),
                    ).fetchall()
                    attempts = tuple(
                        ModelAttempt.model_validate_json(
                            self._read_blob(connection, row[1]),
                            context=BlobDecoding(
                                lambda digest: self._read_blob(connection, digest)
                            ),
                        )
                        for row in attempt_rows
                    )
                    if any(
                        row[0] != index or attempt.index != index
                        for index, (row, attempt) in enumerate(
                            zip(attempt_rows, attempts, strict=True), 1
                        )
                    ):
                        raise ArchiveError("Model attempt indices are not contiguous.")
                    input_digest = hashlib.sha256(
                        b"[" + b",".join(content) + b"]" + self._read_blob(connection, delta.tools)
                    ).hexdigest()
                    if any(
                        attempt.input_digest is not None and attempt.input_digest != input_digest
                        for attempt in attempts
                    ):
                        raise ArchiveError("A model attempt input failed its integrity check.")
                    tools = ToolSet.model_validate_json(
                        self._read_blob(connection, delta.tools),
                        context=BlobDecoding(lambda digest: self._read_blob(connection, digest)),
                    )
                    preparation = self._read_preparation(connection, delta.preparation, tools)
                    decoded_input = tuple(
                        MESSAGE.validate_json(
                            item,
                            context=BlobDecoding(
                                lambda digest: self._read_blob(connection, digest)
                            ),
                        )
                        for item in content
                    )
                    recovery_row = connection.execute(
                        "SELECT value FROM model_recoveries WHERE sequence=?", (sequence,)
                    ).fetchone()
                    recovery = None
                    if recovery_row is not None:
                        recovery_refs = RecoveryRecord.model_validate_json(
                            self._read_blob(connection, recovery_row[0])
                        )
                        candidate = (
                            PreparationInput.model_validate_json(
                                self._read_blob(connection, recovery_refs.candidate_input_ref),
                                context=BlobDecoding(
                                    lambda digest: self._read_blob(connection, digest)
                                ),
                            )
                            if recovery_refs.candidate_input_ref is not None
                            else None
                        )
                        rejected = recovery_refs.rejected
                        if (
                            rejected.sequence != sequence
                            or rejected.attempt > len(attempts)
                            or rejected.attempt != len(attempts)
                            or attempts[rejected.attempt - 1].index != rejected.attempt
                            or attempts[rejected.attempt - 1].failure is not FailureKind.CAPACITY
                            or attempts[rejected.attempt - 1].capacity_signal
                            != recovery_refs.signal
                            or failure != FailureKind.CAPACITY.value
                            or (candidate is None) != (recovery_refs.candidate_estimate is None)
                            or recovery_refs.candidate_input_digest
                            != recovery_refs.candidate_input_ref
                            or (candidate is not None and candidate.tools != tools)
                            or (
                                recovery_refs.decision is RecoveryDecision.INTERRUPT
                                and recovery_refs.retry_sequence is not None
                            )
                            or (
                                recovery_refs.decision is RecoveryDecision.RETRY
                                and recovery_refs.comparison
                                is not RecoveryComparison.STRICTLY_SMALLER
                            )
                        ):
                            raise ArchiveError("A capacity recovery record is inconsistent.")
                        recovery = RecordedRecovery(
                            **recovery_refs.model_dump(), candidate_input=candidate
                        )
                    if (
                        preparation is not None
                        and preparation.decision
                        in (CompactionDecision.UNCHANGED, CompactionDecision.COMPACTED)
                        and preparation.input_after is not None
                        and preparation.input_after != decoded_input
                    ):
                        raise ArchiveError("A prepared input differs from its model request.")
                    if any(attempt.handoff is not MISSING for attempt in attempts[:-1]):
                        raise ArchiveError("A handoff completion record is inconsistent.")
                    legacy_handoff = (
                        attempts[-1].handoff
                        if attempts and attempts[-1].handoff is not MISSING
                        else None
                    )
                    handoff_row = (
                        connection.execute(
                            "SELECT value FROM handoff_completions WHERE sequence=?", (sequence,)
                        ).fetchone()
                        if has_handoffs
                        else None
                    )
                    handoff = legacy_handoff
                    if handoff_row is not None:
                        handoff_record = HandoffRecord.model_validate_json(
                            self._read_blob(connection, handoff_row[0])
                        )
                        ref = handoff_record.attempt
                        if (
                            not delivered
                            or failure is not None
                            or not attempts
                            or ref.sequence != sequence
                            or ref.attempt != len(attempts)
                            or attempts[-1].index != ref.attempt
                            or attempts[-1].reply is None
                            or attempts[-1].failure is not None
                            or (
                                legacy_handoff is not None
                                and legacy_handoff != handoff_record.completion
                            )
                        ):
                            raise ArchiveError("A handoff completion record is inconsistent.")
                        handoff = handoff_record.completion
                    result.append(
                        ModelRecord(
                            sequence=sequence,
                            confirmed_operation_cursor=cursor,
                            role=native.DecisionOwner(role),
                            stream=stream,
                            position=position,
                            base_sequence=delta.base_sequence,
                            prefix_length=delta.prefix_length,
                            suffix_length=len(delta.suffix),
                            semantic_digest=delta.semantic_digest,
                            input=decoded_input,
                            tools=tools.tools,
                            configuration=configuration,
                            preparation=preparation,
                            attempts=attempts,
                            delivered=bool(delivered),
                            failure=FailureKind(failure) if failure else None,
                            capacity_recovery=recovery,
                            handoff=handoff,
                        )
                    )
                return inherited + tuple(result)
        except (OSError, sqlite3.Error, ValidationError, ValueError):
            raise ArchiveError("Cannot decode the requested model evidence.") from None

    def _read_preparation(
        self, connection: sqlite3.Connection, digest: str | None, tools: ToolSet
    ) -> RecordedPreparation | None:
        if digest is None:
            return None
        refs = PreparationReferences.model_validate_json(self._read_blob(connection, digest))
        decoding = BlobDecoding(lambda item: self._read_blob(connection, item))
        before = PreparationInput.model_validate_json(
            self._read_blob(connection, refs.input_before_ref), context=decoding
        )
        after = (
            PreparationInput.model_validate_json(
                self._read_blob(connection, refs.input_after_ref), context=decoding
            )
            if refs.input_after_ref is not None
            else None
        )
        if before.tools != tools or (after is not None and after.tools != tools):
            raise ArchiveError("A preparation tool set differs from its model request.")
        baseline = (
            PreparationBaseline.model_validate_json(
                self._read_blob(connection, refs.baseline_ref), context=decoding
            ).message
            if refs.baseline_ref is not None
            else None
        )
        return RecordedPreparation(
            group_id=refs.group_id,
            baseline=baseline,
            input_before=before.messages,
            estimate_before=refs.estimate_before,
            decision=refs.decision,
            input_after=after.messages if after is not None else None,
            estimate_after=refs.estimate_after,
            retained_complete_group_id=refs.retained_complete_group_id,
            active_group_id=refs.active_group_id,
            validation=refs.validation,
            baseline_ref=refs.baseline_ref,
            baseline_digest=refs.baseline_ref,
            input_before_ref=refs.input_before_ref,
            input_before_digest=refs.input_before_ref,
            input_after_ref=refs.input_after_ref,
            input_after_digest=refs.input_after_ref,
            tools=tools.tools,
        )

    def request(self, sequence: int) -> ModelRecord:
        records = self.requests(start=sequence, stop=sequence)
        if not records:
            raise ArchiveError("No recorded model request at that sequence; inspect the gaps.")
        return records[0]

    def materials(self, *, start: int = 1, stop: int | None = None) -> tuple[MaterialRecord, ...]:
        prefix = self.manifest.parent
        inherited: tuple[MaterialRecord, ...] = ()
        if prefix is not None:
            assert self._parent is not None
            inherited = self._parent.materials(
                start=start,
                stop=min(stop, prefix.before_sequence - 1)
                if stop is not None
                else prefix.before_sequence - 1,
            )
            start = max(start, prefix.before_sequence)
        try:
            with closing(self._read_connection(self.path)) as connection:
                return inherited + tuple(
                    MaterialRecord(
                        sequence=sequence,
                        confirmed_operation_cursor=cursor,
                        request=MATERIAL_REQUEST.validate_json(
                            self._read_blob(connection, request)
                        ),
                        reply=MATERIAL_REPLY.validate_json(
                            self._read_blob(connection, reply),
                            context=BlobDecoding(
                                lambda digest: self._read_blob(connection, digest)
                            ),
                        )
                        if reply is not None
                        else None,
                    )
                    for sequence, cursor, request, reply in connection.execute(
                        "SELECT sequence,cursor,request,reply FROM materials WHERE sequence>=? "
                        "AND (? IS NULL OR sequence<=?) ORDER BY sequence",
                        (start, stop, stop),
                    ).fetchall()
                )
        except (OSError, sqlite3.Error, ValidationError, ValueError):
            raise ArchiveError("Cannot decode the requested material evidence.") from None

    def begin(self, request: GameRequest) -> None:
        if self._read_only:
            raise ArchiveError("An evidence reader cannot resume a recording.")
        if self._active_request is not None:
            raise RuntimeError("A recording operation is already active.")
        self._allocate()
        self._active_request = request
        if isinstance(request, (Settle, Pause, Present, OpenCardReward, CloseCardReward)):
            self._boundary = None
        self._active_attempt = 0
        opened = False
        try:
            self.diagnostics.started(request.kind, sequence=self._sequence)
            with self._storage() as connection:
                if connection is not None:
                    connection.execute(
                        "INSERT INTO records VALUES (?,?,?,?,?,NULL)",
                        (
                            self._sequence,
                            self._cursor,
                            request.kind.value,
                            None,
                            self._blob(connection, request),
                        ),
                    )
                    self._write_summary(
                        connection,
                        OperationSummary(
                            sequence=self._sequence,
                            kind=request.kind,
                            confirmed_operation_cursor=self._cursor,
                            operation_id=None,
                            result=ResultKind.INCOMPLETE,
                            physical_attempts=0,
                            observations=0,
                            role=request.route.owner
                            if isinstance(
                                request, (Settle, Present, OpenCardReward, CloseCardReward)
                            )
                            else None,
                            node_id=request.route.node_id
                            if isinstance(
                                request, (Settle, Present, OpenCardReward, CloseCardReward)
                            )
                            else None,
                        ),
                    )
            opened = True
        finally:
            if not opened:
                self.end()

    def submitting(self, operation_id: str) -> None:
        if not isinstance(self._active_request, (Settle, Present)):
            raise RuntimeError("A native submission requires an active native operation.")
        self.diagnostics.submitting(operation_id)
        with self._storage() as connection:
            if connection is not None:
                connection.execute(
                    "UPDATE records SET operation_id=? WHERE sequence=?",
                    (operation_id, self._sequence),
                )
                summary = self._read_summary(connection, self._sequence)
                if summary is not None:
                    self._write_summary(
                        connection, summary.model_copy(update={"operation_id": operation_id})
                    )

    def received(self, attempt: NativeAttempt) -> None:
        if self._active_request is None:
            raise RuntimeError("A native attempt requires an active recording operation.")
        self._diagnose_attempt(attempt)
        self._active_attempt += 1
        with self._storage() as connection:
            if connection is not None:
                self._write_attempt(connection, self._active_attempt, attempt)

    def _diagnose_attempt(self, attempt: NativeAttempt) -> None:
        reply = attempt.reply
        if isinstance(reply, native.ReadError) and reply.error.code is native.ErrorCode.NO_RUN:
            return
        if isinstance(reply, native.InvalidRequestReply) and not isinstance(
            self._active_request, Pause
        ):
            return
        cause = (
            reply.reason
            if isinstance(reply, IOFailure)
            else reply.error.code
            if isinstance(
                reply,
                (
                    native.ReadError,
                    native.TechnicalError,
                    native.InvalidRequestReply,
                    native.InspectFailed,
                    native.CatalogFailed,
                    native.ReceiptFailed,
                    native.ReceiptUnknown,
                    native.ControlFailed,
                ),
            )
            else None
        )
        previous = self._native_failures.get(attempt.endpoint)
        if cause is not None:
            if previous is None:
                previous = _NativeFailures(cause)
                self._native_failures[attempt.endpoint] = previous
            else:
                previous.count += 1
                previous.cause = cause
                previous.pending = True
            self.diagnostics.emit(
                Event(
                    event=EventKind.NATIVE_RETRY,
                    sequence=self._sequence,
                    endpoint=attempt.endpoint,
                    error=cause.value,
                    failures=previous.count,
                )
            )
        elif previous is not None and previous.pending:
            previous.pending = False
            self.diagnostics.emit(
                Event(
                    event=EventKind.NATIVE_RECOVERED,
                    sequence=self._sequence,
                    endpoint=attempt.endpoint,
                    recovered_from=previous.cause.value,
                    failures=previous.count,
                )
            )

    def _write_attempt(
        self, connection: sqlite3.Connection, index: int, attempt: NativeAttempt
    ) -> None:
        connection.execute(
            "INSERT OR IGNORE INTO attempts VALUES (?,?,?,?)",
            (self._sequence, index, attempt.endpoint.value, self._blob(connection, attempt.reply)),
        )
        summary = self._read_summary(connection, self._sequence)
        if summary is not None:
            self._write_summary(connection, summary.model_copy(update={"physical_attempts": index}))

    def finish[T: GameSuccess](self, reply: GameReply[T]) -> None:
        request = self._active_request
        if request is None:
            raise RuntimeError("There is no active recording operation to finish.")
        outcome = reply.outcome
        if isinstance(outcome, Settlement) and isinstance(outcome.receipt, native.ReceiptCompleted):
            self._cursor += 1
        operation_id = (
            outcome.request.operation_id if isinstance(outcome, (Settlement, Presented)) else None
        )
        with self._storage() as connection:
            if connection is not None:
                stored = StoredReply(
                    outcome=self._blob(connection, outcome),
                    observations=tuple(
                        self._blob(connection, observation) for observation in reply.observations
                    ),
                )
                connection.execute(
                    "INSERT OR REPLACE INTO records VALUES (?,?,?,?,?,?)",
                    (
                        self._sequence,
                        self._cursor,
                        request.kind.value,
                        operation_id,
                        self._blob(connection, request),
                        stored.model_dump_json(),
                    ),
                )
                location: native.Location | native.RouteKey | None = (
                    reply.observations[0].location if reply.observations else None
                )
                if isinstance(request, (Settle, Present)):
                    route = request.route
                    location = route
                    for observation in reply.observations:
                        observed = observation.location
                        if (
                            observed.game_instance_id != route.game_instance_id
                            or (observed.run_id is not None and observed.run_id != route.run_id)
                            or (observed.node_id is not None and observed.node_id != route.node_id)
                            or (observed.owner is not None and observed.owner != route.owner)
                        ):
                            location = None
                            break
                elif any(observation.location != location for observation in reply.observations):
                    location = None
                self._write_summary(
                    connection,
                    OperationSummary(
                        sequence=self._sequence,
                        kind=request.kind,
                        confirmed_operation_cursor=self._cursor,
                        operation_id=operation_id,
                        result=_result(outcome)[0],
                        physical_attempts=self._active_attempt,
                        observations=len(reply.observations),
                        role=location.owner if location is not None else None,
                        node_id=location.node_id if location is not None else None,
                    ),
                )
        if (
            self._storage_error is not None
            or isinstance(outcome, (LifetimeEnded, IOFailure, ReadFailure, ControlFailure))
            or _result(outcome)[0] is ResultKind.UNKNOWN
        ):
            self._boundary = None
        elif reply.observations:
            location = reply.observations[-1].location
            if (
                location.game_instance_id == self.manifest.game_instance_id
                and location.run_id == self.manifest.run_id
            ):
                self._boundary = (self._cursor, location)
            else:
                self._boundary = None
        self._finish_native_failures()
        result, error = _result(outcome)
        self.diagnostics.emit(
            Event(
                event=EventKind.OPERATION_COMPLETED,
                sequence=self._sequence,
                operation_id=operation_id,
                result=result.value,
                error=error,
            )
        )

    def _finish_native_failures(self) -> None:
        for endpoint, failures in self._native_failures.items():
            if not failures.pending:
                continue
            self.diagnostics.emit(
                Event(
                    event=EventKind.NATIVE_FAILED,
                    sequence=self._sequence,
                    endpoint=endpoint,
                    error=failures.cause.value,
                    failures=failures.count,
                )
            )
        self._native_failures.clear()

    @property
    def current_sequence(self) -> int:
        return self._sequence

    def end(self) -> None:
        self._finish_native_failures()
        self._active_request = None
        self._active_sequence = None
        self._active_attempt = 0
        self.diagnostics.finished()

    @staticmethod
    def _upsert_gap(connection: sqlite3.Connection, gap: Gap) -> None:
        row = connection.execute(
            "SELECT last_sequence, cause FROM gaps WHERE first_sequence = ?",
            (gap.first_sequence,),
        ).fetchone()
        if row is None:
            connection.execute(
                "INSERT INTO gaps VALUES (?,?,?)",
                (gap.first_sequence, gap.last_sequence, gap.cause.value),
            )
            return
        existing_last, existing_cause = int(row[0]), str(row[1])
        merged_last = max(existing_last, gap.last_sequence)
        merged_cause = (
            GapCause.SHADOW_DIVERGENCE.value
            if (
                existing_cause == GapCause.SHADOW_DIVERGENCE.value
                or gap.cause is GapCause.SHADOW_DIVERGENCE
            )
            else existing_cause
        )
        connection.execute(
            "UPDATE gaps SET last_sequence = ?, cause = ? WHERE first_sequence = ?",
            (merged_last, merged_cause, gap.first_sequence),
        )

    def record_shadow_divergence(self, *, first_sequence: int | None = None) -> None:
        if self._read_only:
            return
        current = max(1, self._sequence)
        first = (
            max(1, min(first_sequence, current))
            if first_sequence is not None and first_sequence > 0
            else current
        )
        self._boundary = None
        gap = Gap(
            first_sequence=first,
            last_sequence=current,
            cause=GapCause.SHADOW_DIVERGENCE,
        )
        self._pending_gaps.append(gap)
        with self._storage() as connection:
            if connection is None:
                return

    def _mark_gap(self, error: OSError | sqlite3.DatabaseError) -> None:
        self._boundary = None
        self._storage_error = GapCause.STORAGE_UNAVAILABLE
        if (
            self._pending_gaps
            and self._pending_gaps[-1].cause is GapCause.STORAGE_UNAVAILABLE
            and self._pending_gaps[-1].last_sequence >= self._sequence - 1
        ):
            previous = self._pending_gaps.pop()
            self._pending_gaps.append(
                Gap(first_sequence=previous.first_sequence, last_sequence=self._sequence)
            )
        else:
            self._pending_gaps.append(
                Gap(first_sequence=self._sequence, last_sequence=self._sequence)
            )
        self.diagnostics.emit(RecordingGap.capture(error, self._sequence))

    @contextmanager
    def _storage(self) -> Generator[sqlite3.Connection | None]:
        try:
            if not self._initialized:
                self._initialize()
            connection = sqlite3.connect(self.path, timeout=_WRITE_TIMEOUT_SECONDS)
        except (OSError, sqlite3.OperationalError) as error:
            self._mark_gap(error)
            yield None
            return
        try:
            for gap in self._pending_gaps:
                self._upsert_gap(connection, gap)
        except (sqlite3.ProgrammingError, sqlite3.IntegrityError):
            connection.close()
            raise
        except (OSError, sqlite3.DatabaseError) as error:
            connection.close()
            self._mark_gap(error)
            yield None
            return
        try:
            with closing(connection), connection:
                yield connection
        except (sqlite3.ProgrammingError, sqlite3.IntegrityError):
            raise
        except (OSError, sqlite3.DatabaseError) as error:
            self._mark_gap(error)
        else:
            recovered = self._storage_error is not None
            self._storage_error = None
            self._pending_gaps.clear()
            if recovered:
                self.diagnostics.emit(
                    Event(event=EventKind.RECORDING_RECOVERED, sequence=self._sequence)
                )

    @property
    def gaps(self) -> tuple[Gap, ...]:
        try:
            with closing(self._read_connection(self.path)) as connection:
                rows = connection.execute(
                    "SELECT first_sequence,last_sequence,cause FROM gaps ORDER BY first_sequence"
                ).fetchall()
                persisted = tuple(
                    Gap(first_sequence=first, last_sequence=last, cause=GapCause(cause))
                    for first, last, cause in rows
                )
        except (OSError, sqlite3.Error):
            if not self._pending_gaps:
                raise ArchiveError("Cannot read recording gaps.") from None
            persisted = ()
        local = persisted + tuple(self._pending_gaps)
        prefix = self.manifest.parent
        if prefix is None:
            return local
        assert self._parent is not None
        inherited = tuple(
            gap.model_copy(
                update={"last_sequence": min(gap.last_sequence, prefix.before_sequence - 1)}
            )
            for gap in self._parent.gaps
            if gap.first_sequence < prefix.before_sequence
        )
        return inherited + tuple(
            gap.model_copy(
                update={"first_sequence": max(gap.first_sequence, prefix.before_sequence)}
            )
            for gap in local
            if gap.last_sequence >= prefix.before_sequence
        )

    def operations(
        self,
        *,
        kind: OperationKind | None = None,
        start: int = 1,
        stop: int | None = None,
        limit: int | None = None,
        attempts: bool = True,
    ) -> tuple[Record, ...]:
        """Return records in sequence order; ``attempts=False`` leaves attempt evidence empty."""
        prefix = self.manifest.parent
        try:
            with closing(self._read_connection(self.path)) as connection:
                rows = connection.execute(
                    "SELECT sequence,cursor,operation_id,request,reply FROM records "
                    "WHERE sequence>=? "
                    "AND (? IS NULL OR sequence<=?) AND (? IS NULL OR kind=?) "
                    "ORDER BY sequence DESC LIMIT ?",
                    (
                        max(start, prefix.before_sequence) if prefix is not None else start,
                        stop,
                        stop,
                        kind.value if kind else None,
                        kind.value if kind else None,
                        limit if limit is not None else -1,
                    ),
                ).fetchall()
                records: list[Record] = []
                for sequence, cursor, operation_id, request_digest, stored_json in reversed(rows):
                    evidence = tuple(
                        AttemptEvidence(
                            index=index,
                            encoding_digest=digest,
                            endpoint=Endpoint(endpoint),
                            reply=_NATIVE.validate_json(self._read_blob(connection, digest)),
                        )
                        for index, endpoint, digest in connection.execute(
                            "SELECT attempt,endpoint,digest FROM attempts "
                            "WHERE sequence=? ORDER BY attempt",
                            (sequence,),
                        ).fetchall()
                        if attempts
                    )
                    reply = None
                    if stored_json is not None:
                        stored = StoredReply.model_validate_json(stored_json)
                        reply = RecordedResult(
                            outcome=_OUTCOME.validate_json(
                                self._read_blob(connection, stored.outcome)
                            ),
                            observations=tuple(
                                native.Observation.model_validate_json(
                                    self._read_blob(connection, digest)
                                )
                                for digest in stored.observations
                            ),
                        )
                    records.append(
                        Record(
                            sequence=sequence,
                            confirmed_operation_cursor=cursor,
                            operation_id=operation_id,
                            request=_REQUEST.validate_json(
                                self._read_blob(connection, request_digest)
                            ),
                            reply=reply,
                            attempts=evidence,
                        )
                    )
        except (OSError, sqlite3.Error, ValidationError, ValueError):
            raise ArchiveError("Cannot decode the requested recording evidence.") from None
        remaining = max(0, limit - len(records)) if limit is not None and limit >= 0 else None
        if prefix is None or remaining == 0:
            return tuple(records)
        assert self._parent is not None
        return self._parent.operations(
            kind=kind,
            start=start,
            stop=min(stop, prefix.before_sequence - 1)
            if stop is not None
            else prefix.before_sequence - 1,
            limit=remaining,
            attempts=attempts,
        ) + tuple(records)

    @staticmethod
    def _write_summary(connection: sqlite3.Connection, summary: "Summary") -> None:
        connection.execute(
            "INSERT OR REPLACE INTO summaries VALUES (?,?,?,?,?,?,?)",
            (
                summary.sequence,
                summary.confirmed_operation_cursor,
                summary.kind.value,
                summary.role.value if summary.role is not None else None,
                summary.node_id,
                int(_summary_failed(summary)),
                summary.model_dump_json(),
            ),
        )

    @staticmethod
    def _read_summary(connection: sqlite3.Connection, sequence: int) -> "Summary | None":
        row = connection.execute(
            "SELECT value FROM summaries WHERE sequence=?", (sequence,)
        ).fetchone()
        if row is None:
            # A failed begin transaction has no parent record or summary to update.
            parent = connection.execute(
                "SELECT sequence FROM records WHERE sequence=? UNION ALL "
                "SELECT sequence FROM model_requests WHERE sequence=? UNION ALL "
                "SELECT sequence FROM materials WHERE sequence=?",
                (sequence, sequence, sequence),
            ).fetchone()
            if parent is not None:
                raise sqlite3.DatabaseError("A recording summary is missing.")
            return None
        try:
            return _SUMMARY.validate_json(row[0])
        except ValidationError as error:
            raise sqlite3.DatabaseError("A recording summary is corrupt.") from error

    @staticmethod
    def _check_summaries(connection: sqlite3.Connection) -> None:
        missing = connection.execute(
            "WITH dependencies AS (SELECT sequence FROM records UNION ALL "
            "SELECT sequence FROM model_requests UNION ALL SELECT sequence FROM materials) "
            "SELECT sequence FROM dependencies WHERE sequence NOT IN "
            "(SELECT sequence FROM summaries) UNION ALL SELECT sequence FROM summaries "
            "WHERE sequence NOT IN (SELECT sequence FROM dependencies) LIMIT 1"
        ).fetchone()
        if missing is not None:
            raise ArchiveError("The recording summary index is incomplete or corrupt.")
        inconsistent = connection.execute(
            "SELECT sequence FROM summaries WHERE NOT json_valid(value) "
            "OR sequence IS NOT json_extract(value,'$.sequence') "
            "OR cursor IS NOT json_extract(value,'$.confirmed_operation_cursor') "
            "OR kind IS NOT json_extract(value,'$.kind') "
            "OR role IS NOT json_extract(value,'$.role') "
            "OR node_id IS NOT json_extract(value,'$.node_id') "
            "OR is_error IS NOT CASE kind "
            "WHEN 'model' THEN (json_extract(value,'$.delivered')=0 "
            "OR json_extract(value,'$.failure') IS NOT NULL) "
            "WHEN 'material' THEN (json_extract(value,'$.complete')=0 "
            "OR json_extract(value,'$.failure') IS NOT NULL) "
            "ELSE json_extract(value,'$.result') IN ('failed','unknown','incomplete') END "
            "LIMIT 1"
        ).fetchone()
        if inconsistent is not None:
            raise ArchiveError("The recording summary disagrees with its index.")
        disagreement = connection.execute(
            "SELECT s.sequence FROM summaries s JOIN model_requests m USING(sequence) "
            "WHERE s.kind!='model' OR s.cursor IS NOT m.cursor OR s.role IS NOT m.role "
            "OR json_extract(s.value,'$.stream') IS NOT m.stream "
            "OR json_extract(s.value,'$.position') IS NOT m.position "
            "OR json_extract(s.value,'$.delivered') IS NOT m.delivered "
            "OR json_extract(s.value,'$.failure') IS NOT m.failure "
            "UNION ALL SELECT s.sequence FROM summaries s JOIN records r USING(sequence) "
            "WHERE s.kind IS NOT r.kind OR s.cursor IS NOT r.cursor "
            "OR json_extract(s.value,'$.operation_id') IS NOT r.operation_id "
            "OR (json_extract(s.value,'$.result')='incomplete') IS NOT (r.reply IS NULL) "
            "UNION ALL SELECT s.sequence FROM summaries s JOIN materials m USING(sequence) "
            "WHERE s.kind!='material' OR s.cursor IS NOT m.cursor "
            "OR json_extract(s.value,'$.complete') IS NOT (m.reply IS NOT NULL) LIMIT 1"
        ).fetchone()
        if disagreement is not None:
            raise ArchiveError("The recording summary disagrees with its authoritative record.")

    def summaries(
        self,
        *,
        kind: OperationKind | DependencyKind | None = None,
        start: int = 1,
        stop: int | None = None,
        limit: int | None = None,
        role: native.DecisionOwner | None = None,
        node_id: str | None = None,
        errors_only: bool = False,
    ) -> tuple["Summary", ...]:
        prefix = self.manifest.parent
        try:
            with closing(self._read_connection(self.path)) as connection:
                self._check_summaries(connection)
                rows = connection.execute(
                    "SELECT value FROM summaries "
                    "WHERE sequence>=? AND (? IS NULL OR sequence<=?) "
                    "AND (? IS NULL OR kind=?) AND (? IS NULL OR role=?) "
                    "AND (? IS NULL OR node_id=?) AND (?=0 OR is_error=1) "
                    "ORDER BY sequence DESC LIMIT ?",
                    (
                        max(start, prefix.before_sequence) if prefix is not None else start,
                        stop,
                        stop,
                        kind.value if kind is not None else None,
                        kind.value if kind is not None else None,
                        role.value if role is not None else None,
                        role.value if role is not None else None,
                        node_id,
                        node_id,
                        int(errors_only),
                        limit if limit is not None else -1,
                    ),
                ).fetchall()
                summaries = tuple(_SUMMARY.validate_json(value) for (value,) in reversed(rows))
        except (OSError, sqlite3.Error, ValidationError, ValueError):
            raise ArchiveError("Cannot decode the requested recording summaries.") from None
        remaining = max(0, limit - len(summaries)) if limit is not None and limit >= 0 else None
        if prefix is None or remaining == 0:
            return summaries
        assert self._parent is not None
        return (
            self._parent.summaries(
                kind=kind,
                start=start,
                stop=min(stop, prefix.before_sequence - 1)
                if stop is not None
                else prefix.before_sequence - 1,
                limit=remaining,
                role=role,
                node_id=node_id,
                errors_only=errors_only,
            )
            + summaries
        )

    def timeline(
        self,
        *,
        kind: OperationKind | DependencyKind | None = None,
        start: int = 1,
        stop: int | None = None,
        limit: int | None = None,
        attempts: bool = True,
    ) -> tuple[Record | ModelRecord | MaterialRecord, ...]:
        records: list[Record | ModelRecord | MaterialRecord] = []
        if kind is None or isinstance(kind, OperationKind):
            records.extend(self.operations(kind=kind, start=start, stop=stop, attempts=attempts))
        if kind is None or kind is DependencyKind.MODEL:
            records.extend(self.requests(start=start, stop=stop))
        if kind is None or kind is DependencyKind.MATERIAL:
            records.extend(self.materials(start=start, stop=stop))
        records.sort(key=lambda record: record.sequence)
        return tuple(records[-limit:] if limit is not None else records)

    def operation(self, sequence: int) -> Record:
        records = self.operations(start=sequence, stop=sequence)
        if not records:
            raise ArchiveError("No recorded operation at that sequence; inspect the gaps.")
        return records[0]

    def close(self) -> None:
        if self._active_sequence is not None:
            raise RuntimeError("Cannot close an active recording operation.")
        try:
            if self._wal_connection is not None:
                self._wal_connection.close()
                self._wal_connection = None
            if not self._read_only:
                if not self._initialized:
                    raise ArchiveError("Cannot seal a recording without a persisted manifest.")
                with closing(
                    sqlite3.connect(self.path, timeout=_WRITE_TIMEOUT_SECONDS)
                ) as connection:
                    with connection:
                        for gap in self._pending_gaps:
                            connection.execute(
                                "INSERT OR REPLACE INTO gaps VALUES (?,?,?)",
                                (gap.first_sequence, gap.last_sequence, gap.cause.value),
                            )
                    self._pending_gaps.clear()
                    busy, _, _ = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    if busy:
                        raise ArchiveError(
                            "Cannot seal a recording while database readers are active."
                        )
                    if connection.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                        raise ArchiveError("Cannot seal the recording as a standalone archive.")
        except ArchiveError as error:
            self.diagnostics.emit(
                RecordingSealFailed.capture(error).model_copy(update={"error": str(error)})
            )
            raise
        except (OSError, sqlite3.DatabaseError) as error:
            self.diagnostics.emit(RecordingSealFailed.capture(error))
            raise ArchiveError("Cannot seal the recording as a standalone archive.") from None
        finally:
            self._resources.close()
        self._read_only = True

    @property
    def storage(self) -> "StorageSummary":
        try:
            with closing(self._read_connection(self.path)) as connection:
                row = connection.execute(
                    "SELECT COUNT(*),COALESCE(SUM(LENGTH(content)),0), "
                    "COALESCE(SUM(kind='material'),0), COALESCE(SUM(kind='document'),0), "
                    "COALESCE(SUM(kind='native'),0) FROM blobs"
                ).fetchone()
                return StorageSummary(
                    unique_blocks=row[0],
                    compressed_bytes=row[1],
                    material_blocks=row[2],
                    document_blocks=row[3],
                    native_blocks=row[4],
                )
        except (OSError, sqlite3.Error):
            raise ArchiveError("Cannot read recording storage statistics.") from None


class StorageSummary(native.WireModel):
    unique_blocks: int
    compressed_bytes: int
    material_blocks: int
    document_blocks: int
    native_blocks: int


class RecordedGame:
    def __init__(self, live: GameIO, journal: Journal) -> None:
        self._live = live
        self._journal = journal

    @property
    def card_reward_preview_enabled(self) -> bool:
        return self._live.card_reward_preview_enabled

    def pending_card_reward_open(self) -> tuple[native.RouteKey, str] | None:
        return self._live.pending_card_reward_open()

    def start_open_card_reward(self, route: native.RouteKey, offer: str) -> None:
        self._live.start_open_card_reward(route, offer)

    async def cancel_open_card_reward(self) -> None:
        pending = self._live.pending_card_reward_open()
        if pending is None:
            await self._live.cancel_open_card_reward()
            return
        route, offer = pending
        recording = asyncio.create_task(
            self._record(
                OpenCardReward(route=route, offer=offer),
                lambda: self._live.open_card_reward(route, offer),
            )
        )
        while not recording.done():
            try:
                await asyncio.shield(recording)
            except asyncio.CancelledError:
                continue
        with suppress(asyncio.CancelledError):
            await recording

    async def _record[T: GameSuccess](
        self, request: GameRequest, operation: Callable[[], Awaitable[GameReply[T]]]
    ) -> GameReply[T]:
        self._journal.begin(request)
        try:
            reply = await operation()
            self._journal.finish(reply)
            return reply
        finally:
            self._journal.end()

    async def admit(self) -> GameReply[Admitted]:
        return await self._record(Admit(), self._live.admit)

    async def observe(self) -> GameReply[Observed]:
        return await self._record(Observe(), self._live.observe)

    async def inspect(self, query: native.InspectQuery) -> GameReply[Inspected]:
        return await self._record(Inspect(query=query), lambda: self._live.inspect(query))

    async def catalog(self, request: native.CatalogRequest) -> GameReply[Cataloged]:
        return await self._record(Catalog(request=request), lambda: self._live.catalog(request))

    async def present(
        self, route: native.RouteKey, edges: tuple[native.PresentationEdge, ...]
    ) -> GameReply[Presented]:
        return await self._record(
            Present(route=route, edges=edges), lambda: self._live.present(route, edges)
        )

    async def open_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardOpened]:
        recording = asyncio.create_task(
            self._record(
                OpenCardReward(route=route, offer=offer),
                lambda: self._live.open_card_reward(route, offer),
            )
        )
        cancelled = False
        while not recording.done():
            try:
                await asyncio.shield(recording)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            if not recording.cancelled():
                recording.exception()
            raise asyncio.CancelledError
        return await recording

    async def close_card_reward(
        self, route: native.RouteKey, offer: str
    ) -> GameReply[CardRewardClosed]:
        return await self._record(
            CloseCardReward(route=route, offer=offer),
            lambda: self._live.close_card_reward(route, offer),
        )

    async def settle(
        self, route: native.RouteKey, step: native.NativeStep
    ) -> GameReply[Settlement]:
        return await self._record(
            Settle(route=route, step=step), lambda: self._live.settle(route, step)
        )

    async def pause_until_resumed(self, reason: Reason | None) -> GameReply[Resumed]:
        return await self._record(
            Pause(reason=reason), lambda: self._live.pause_until_resumed(reason)
        )


class ResultKind(StrEnum):
    COMPLETED = "completed"
    REJECTED = "rejected"
    FAILED = "failed"
    UNKNOWN = "unknown"
    PAUSED = "paused"
    LIFETIME_ENDED = "lifetime_ended"
    INCOMPLETE = "incomplete"
    STOPPED = "stopped"


def _result(outcome: GameSuccess | GameFailure) -> tuple[ResultKind, str | None]:
    if isinstance(outcome, IOFailure):
        return ResultKind.FAILED, outcome.reason.value
    if isinstance(outcome, ReadFailure):
        return ResultKind.FAILED, "read_unavailable"
    if isinstance(outcome, ControlFailure):
        return ResultKind.FAILED, outcome.reason.code.value
    if isinstance(outcome, Stopped):
        return ResultKind.STOPPED, None
    if isinstance(outcome, LifetimeEnded):
        return ResultKind.LIFETIME_ENDED, None
    if isinstance(outcome, Admitted):
        return (ResultKind.COMPLETED if outcome.allowed else ResultKind.PAUSED), None
    if isinstance(outcome, Settlement):
        if outcome.receipt is None:
            return ResultKind.UNKNOWN, "execution_unconfirmed"
        receipt = outcome.receipt
        return ResultKind(receipt.status.value), receipt.error.code.value if isinstance(
            receipt, (native.ReceiptFailed, native.ReceiptUnknown)
        ) else None
    if isinstance(outcome, Presented):
        if outcome.receipt is None:
            return ResultKind.UNKNOWN, "presentation_unconfirmed"
        return ResultKind(outcome.receipt.status.value), None
    if isinstance(outcome, (CardRewardOpened, CardRewardClosed)):
        result = outcome.result
        if isinstance(result, native.InvalidRequestReply):
            return ResultKind.REJECTED, None
        if isinstance(result, native.TechnicalError):
            return ResultKind.FAILED, result.error.code.value
        if (
            isinstance(result, native.RewardOpenReply)
            and result.status is native.RewardOpenStatus.UNKNOWN
        ):
            return ResultKind.UNKNOWN, "reward_open_unconfirmed"
        if (
            isinstance(result, native.RewardCloseReply)
            and result.status is native.RewardCloseStatus.UNKNOWN
        ):
            return ResultKind.UNKNOWN, "reward_close_unconfirmed"
        return ResultKind.COMPLETED, None
    if isinstance(outcome, (Inspected, Cataloged)):
        result = outcome.result
        return ResultKind(result.status.value), result.error.code.value if isinstance(
            result, (native.InspectFailed, native.CatalogFailed, native.TechnicalError)
        ) else None
    return ResultKind.COMPLETED, None


class OperationSummary(native.WireModel):
    sequence: int
    kind: OperationKind
    confirmed_operation_cursor: int
    operation_id: str | None
    result: ResultKind
    physical_attempts: int
    observations: int
    role: native.DecisionOwner | None = None
    node_id: str | None = None


class ModelSummary(native.WireModel):
    kind: Literal[DependencyKind.MODEL] = DependencyKind.MODEL
    sequence: int
    confirmed_operation_cursor: int
    role: native.DecisionOwner
    stream: str
    position: int
    delivered: bool
    failure: FailureKind | None
    physical_attempts: int
    input_messages: int
    node_id: str | None = None


class MaterialSummary(native.WireModel):
    kind: Literal[DependencyKind.MATERIAL] = DependencyKind.MATERIAL
    role: native.DecisionOwner | None = None
    node_id: str | None = None
    sequence: int
    confirmed_operation_cursor: int
    operation: MaterialKind
    complete: bool
    failure: str | None


type Summary = OperationSummary | ModelSummary | MaterialSummary
_SUMMARY = TypeAdapter(Summary)


def _summary_failed(summary: "Summary") -> bool:
    if isinstance(summary, OperationSummary):
        return summary.result in (ResultKind.FAILED, ResultKind.UNKNOWN, ResultKind.INCOMPLETE)
    if isinstance(summary, ModelSummary):
        return not summary.delivered or summary.failure is not None
    return not summary.complete or summary.failure is not None


def summarize(record: Record | ModelRecord | MaterialRecord) -> "Summary":
    if isinstance(record, ModelRecord):
        return ModelSummary(
            sequence=record.sequence,
            confirmed_operation_cursor=record.confirmed_operation_cursor,
            role=record.role,
            stream=record.stream,
            position=record.position,
            delivered=record.delivered,
            failure=record.failure,
            physical_attempts=len(record.attempts),
            input_messages=len(record.input),
        )
    if isinstance(record, MaterialRecord):
        return MaterialSummary(
            sequence=record.sequence,
            confirmed_operation_cursor=record.confirmed_operation_cursor,
            operation=record.request.kind,
            complete=record.reply is not None,
            failure=record.reply.failure.value
            if isinstance(record.reply, MaterialFailed)
            else None,
        )
    return OperationSummary(
        sequence=record.sequence,
        kind=record.request.kind,
        confirmed_operation_cursor=record.confirmed_operation_cursor,
        operation_id=record.operation_id,
        result=_result(record.reply.outcome)[0]
        if record.reply is not None
        else ResultKind.INCOMPLETE,
        physical_attempts=len(record.attempts),
        observations=len(record.reply.observations) if record.reply is not None else 0,
    )


class Evidence(native.WireModel):
    manifest: Manifest
    gaps: tuple[Gap, ...]
    records: tuple[Record | ModelRecord | MaterialRecord | Summary, ...]


def evidence(
    journal: Journal,
    *,
    expand: bool = False,
    kind: OperationKind | DependencyKind | None = None,
    around: int | None = None,
    window: int = 2,
    sequence: int | None = None,
    role: native.DecisionOwner | None = None,
    node_id: str | None = None,
    errors_only: bool = False,
) -> Evidence:
    if window < 0 or (around is not None and around < 1) or (sequence is not None and sequence < 1):
        raise ArchiveError("Evidence indexes must be positive and the window nonnegative.")
    summaries = journal.summaries(
        kind=kind,
        role=role,
        node_id=node_id,
        errors_only=errors_only,
        start=sequence
        if sequence is not None
        else max(1, around - window)
        if around is not None
        else 1,
        stop=sequence if sequence is not None else around + window if around is not None else None,
        limit=20 if sequence is None and around is None else None,
    )
    if sequence is not None and not summaries:
        raise ArchiveError("No selected evidence at that sequence; inspect the gaps.")
    records = (
        tuple(
            record
            for summary in summaries
            for record in journal.timeline(
                kind=summary.kind, start=summary.sequence, stop=summary.sequence
            )
        )
        if expand
        else summaries
    )
    return Evidence(manifest=journal.manifest, gaps=journal.gaps, records=records)
