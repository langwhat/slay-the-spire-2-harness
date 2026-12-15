"""Own independent native replay and loaded-target lifetimes for evaluation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Self
from uuid import uuid4

from pydantic import MISSING

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.game import LiveGame, unwrap
from sts2_harness.headless import (
    HeadlessLaunchMode,
    HeadlessOptions,
    OwnedHeadlessInstance,
    PresentationMode,
    StandardRunRecipe,
)
from sts2_harness.journal import SceneInitialConditions, SceneRestore
from sts2_harness.native_template import NativeTemplate
from sts2_harness_eval.cases import (
    AdmissionFailure,
    AdmissionPlan,
    AdmissionRequest,
    Case,
    CaseStore,
    CheckpointRef,
    ReplaySpan,
    ReplayStep,
    ShortcutBinding,
    Unsupported,
    UnsupportedCause,
    plan_admission,
)
from sts2_harness_eval.checkpoints import (
    CheckpointClient,
    CheckpointUncertain,
    IdentityRead,
    MapPointKey,
)
from sts2_harness_eval.laboratory import (
    LaboratoryClient,
    LaboratoryError,
    LaboratoryErrorCode,
    LaboratoryOutcome,
    LaboratoryRecipe,
    MutationStage,
)
from sts2_harness_eval.verification import (
    AllowedMapDifference,
    KeyedRefs,
    LoadedCorrespondence,
    Publication,
    Reference,
    Relation,
    SourceCorrespondence,
    VerificationFailure,
    bind,
    check_control,
    counter_bounds,
    is_relic_counter,
    loaded_refs,
    translated_step,
)

# A confirmed write can reach an input boundary before the next recorded result is published.
_RESULT_TIMEOUT_SECONDS = 30.0
_RESULT_POLL_SECONDS = 0.1
# An owned local game answers status reads quickly, so replay polls it more often than a session.
_POLL_SCALE = 0.2


@dataclass(frozen=True)
class NativeLaunch:
    game: Path
    template_manifest: Path
    output: Path
    port: int | None = None
    startup_timeout_seconds: float = 90.0
    # Owned replay launches may skip presentation animations and run at a base time scale (1-4).
    instant_presentation: bool = False
    replay_time_scale: float | None = None

    @property
    def fast_replay(self) -> bool:
        return self.instant_presentation or self.replay_time_scale is not None

    def options(self, recipe: StandardRunRecipe) -> HeadlessOptions:
        return HeadlessOptions(
            game=self.game,
            template_manifest=self.template_manifest,
            output=self.output,
            port=self.port,
            recipe=recipe,
            startup_timeout_seconds=self.startup_timeout_seconds,
            presentation=(
                PresentationMode.INSTANT if self.instant_presentation else PresentationMode.NORMAL
            ),
        )


@dataclass(frozen=True)
class CapturedReach:
    checkpoint: CheckpointRef
    save: Path
    reference: Reference
    suffix: tuple[KeyedRefs, ...]
    target: KeyedRefs
    follow_on: tuple[KeyedRefs, ...]


@dataclass(frozen=True)
class LoadedTarget:
    game: LiveGame
    client: ModClient
    checkpoints: CheckpointClient
    read: IdentityRead
    refs: Mapping[str, str]
    differences: tuple[AllowedMapDifference, ...]
    correspondence: LoadedCorrespondence
    initial: SceneInitialConditions


def _route(observation: native.Observation) -> native.RouteKey:
    return native.RouteKey.model_validate(observation.location.model_dump())


async def _poll(seconds: float) -> None:
    await asyncio.sleep(seconds * _POLL_SCALE)


def _live(client: ModClient, observation: native.Observation) -> LiveGame:
    route = _route(observation)
    return LiveGame(
        client,
        namespace=uuid4().hex,
        game_instance_id=route.game_instance_id,
        run_id=route.run_id,
        wait=_poll,
        settle_confirmation_seconds=30.0,
    )


async def _control(client: ModClient, mode: native.ControlIntent) -> native.ControlReply:
    reply = await client.control(mode)
    if not isinstance(reply, native.ControlReply) or reply.mode is not mode:
        raise CheckpointUncertain("The evaluation owner could not verify control intent.")
    return reply


async def _write(
    game: LiveGame,
    client: ModClient,
    before: native.Observation,
    step: native.NativeStep,
    source: ReplayStep,
    relation: Relation = Relation.SOURCE_REPLAY,
) -> None:
    await _control(client, native.ControlIntent.RUNNING)
    settlement = unwrap(await game.settle(_route(before), step))
    if not isinstance(settlement.receipt, native.ReceiptCompleted):
        raise CheckpointUncertain("The original confirmed write did not complete in the new run.")
    if settlement.receipt.boundary != source.boundary:
        raise VerificationFailure(relation, "receipt.boundary", sequence=source.sequence)
    await _control(client, native.ControlIntent.PAUSED)


class MutationUnsupported(Exception):
    def __init__(self, cause: LaboratoryError) -> None:
        self.cause = cause
        super().__init__(cause.message)


async def wait_ready_identity(
    checkpoints: CheckpointClient,
    *,
    expected_location: native.Location | None = None,
    min_sequence: int | None = None,
) -> IdentityRead:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _RESULT_TIMEOUT_SECONDS
    while True:
        read = await checkpoints.identity()
        ready = read.observation.input_readiness in (
            native.InputReadiness.READY,
            native.InputReadiness.SELECTION,
        )
        location_ok = expected_location is None or read.observation.location == expected_location
        sequence_ok = (
            min_sequence is None or read.observation.stamp.observation_sequence >= min_sequence
        )
        if ready and location_ok and sequence_ok:
            return read
        if loop.time() >= deadline:
            raise CheckpointUncertain("The mutated target state did not settle to ready input.")
        await asyncio.sleep(_RESULT_POLL_SECONDS)


def assert_map_only_suffix(spans: tuple[ReplaySpan, ...], bindings: tuple[KeyedRefs, ...]) -> None:
    for span, keyed in zip(spans, bindings, strict=True):
        keys_by_ref = {item.source_ref: item.native_key for item in keyed.refs}
        for step in span.steps:
            if not isinstance(step.step, native.Interact) or not isinstance(
                keys_by_ref.get(step.step.action), MapPointKey
            ):
                raise MutationUnsupported(
                    LaboratoryError(
                        code=LaboratoryErrorCode.UNSUPPORTED,
                        message=(
                            "Boundary mutation without an explicit encounter only supports "
                            "map-travel suffixes."
                        ),
                    )
                )


async def _wait_for_result[T](client: ModClient, compare: Callable[[], Awaitable[T]]) -> T:
    """Let a transient mismatch settle without replaying the completed operation."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _RESULT_TIMEOUT_SECONDS
    while True:
        try:
            return await compare()
        except VerificationFailure:
            if loop.time() >= deadline:
                raise
        await _control(client, native.ControlIntent.RUNNING)
        await asyncio.sleep(_RESULT_POLL_SECONDS)
        await _control(client, native.ControlIntent.PAUSED)


async def _loaded_result(
    client: ModClient,
    checkpoints: CheckpointClient,
    correspondence: LoadedCorrespondence,
    reference: Publication,
    binding: KeyedRefs | None = None,
    step: native.NativeStep | None = None,
    *,
    allow_unloaded_room: bool = False,
) -> tuple[IdentityRead, AllowedMapDifference | None]:
    async def compare() -> tuple[IdentityRead, AllowedMapDifference | None]:
        read = await checkpoints.identity()
        translated = None
        if binding is not None and step is not None:
            translated = translated_step(step, loaded_refs(binding, read, step))
        return read, correspondence.compare(
            reference, read, next_step=translated, allow_unloaded_room=allow_unloaded_room
        )

    return await _wait_for_result(client, compare)


@dataclass(frozen=True)
class _BoundPublication:
    binding: KeyedRefs
    publication: Publication


@dataclass(frozen=True)
class _DerivedPath:
    bindings: tuple[KeyedRefs, ...]
    before: tuple[Publication, ...]
    after: tuple[Publication, ...]


class _CaptureReplay:
    def __init__(
        self,
        client: ModClient,
        checkpoints: CheckpointClient,
        game: LiveGame,
        *,
        rank_refs: bool = False,
    ) -> None:
        self.client = client
        self.checkpoints = checkpoints
        self.game = game
        self.correspondence = SourceCorrespondence(rank_refs=rank_refs)
        self.counter_bounds: dict[str, tuple[int, int]] = {}

    async def prefix(self, spans: tuple[ReplaySpan, ...]) -> None:
        """Check each receipt and verify the result at the next recorded observation."""
        for span in spans:

            async def compare(
                span: ReplaySpan = span,
            ) -> tuple[native.Observation, dict[str, str]]:
                first = span.steps[0]
                before = unwrap(await self.game.observe()).observation
                try:
                    refs = self.correspondence.compare(
                        span.before,
                        before,
                        first.sequence,
                        next_step=first.step,
                        counter_bounds=self.counter_bounds,
                    )
                except VerificationFailure as error:
                    if not is_relic_counter(error.field_path):
                        raise
                    # The optional equivalence comes from the Mod's identity read.
                    read = await self.checkpoints.identity()
                    self.counter_bounds.update(counter_bounds(read))
                    before = read.observation
                    refs = self.correspondence.compare(
                        span.before,
                        before,
                        first.sequence,
                        next_step=first.step,
                        counter_bounds=self.counter_bounds,
                    )
                return before, refs

            before, refs = await _wait_for_result(self.client, compare)
            for step in span.steps:
                await _write(self.game, self.client, before, translated_step(step.step, refs), step)

    async def publication(
        self,
        source: native.Observation,
        sequence: int,
        step: native.NativeStep | None = None,
    ) -> _BoundPublication:
        async def compare() -> tuple[IdentityRead, dict[str, str]]:
            read = await self.checkpoints.identity()
            self.counter_bounds.update(counter_bounds(read))
            refs = self.correspondence.compare(
                source,
                read.observation,
                sequence,
                next_step=step,
                counter_bounds=self.counter_bounds,
            )
            return read, refs

        read, refs = await _wait_for_result(self.client, compare)
        try:
            binding = bind(sequence, source, read, refs)
        except VerificationFailure as error:
            error.sequence = sequence
            raise
        publication = Publication(source_sequence=sequence, source_stamp=source.stamp, read=read)
        return _BoundPublication(binding, publication)

    async def path(self, spans: tuple[ReplaySpan, ...], *, verify_after: bool) -> _DerivedPath:
        """Replay spans with a strict publication before each one and optionally after it."""
        bindings: list[KeyedRefs] = []
        before: list[Publication] = []
        after: list[Publication] = []
        for span in spans:
            current = await self.publication(
                span.before, span.steps[0].sequence, span.steps[0].step
            )
            bindings.append(current.binding)
            before.append(current.publication)
            read = current.publication.read
            for index, step in enumerate(span.steps):
                if index:
                    read = await self.checkpoints.identity()
                if read.observation.location != current.publication.read.observation.location:
                    raise CheckpointUncertain("The replayed batch changed its original route.")
                refs = loaded_refs(
                    current.binding, read, step.step, relation=Relation.SOURCE_REPLAY
                )
                translated = translated_step(step.step, refs)
                if not index:
                    check_control(
                        read.observation, translated, Relation.SOURCE_REPLAY, step.sequence
                    )
                await _write(self.game, self.client, read.observation, translated, step)
            if verify_after:
                following = await self.publication(span.after, span.steps[-1].sequence)
                after.append(following.publication)
        return _DerivedPath(tuple(bindings), tuple(before), tuple(after))


class NativeRestorer:
    def __init__(
        self, launch: NativeLaunch, store: CaseStore, *, warm_standby: bool = False
    ) -> None:
        self.launch = launch
        self.store = store
        self._warm_standby = warm_standby
        self._closed = False
        self._standby_task: asyncio.Task[OwnedHeadlessInstance] | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self._closed = True
        task = self._standby_task
        self._standby_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
            with suppress(BaseException):
                await task
        if not task.cancelled():
            with suppress(BaseException):
                owner = task.result()
                await asyncio.shield(owner.aclose())

    async def _start_fresh_menu(self, recipe: StandardRunRecipe) -> OwnedHeadlessInstance:
        owner = OwnedHeadlessInstance(
            self.launch.options(recipe),
            mode=HeadlessLaunchMode.FRESH_MENU,
            development_checkpoints=True,
            development_replay=self.launch.fast_replay,
            replay_instant_presentation=self.launch.instant_presentation,
            replay_time_scale=self.launch.replay_time_scale,
        )
        return await owner.__aenter__()

    def _schedule_standby(self, recipe: StandardRunRecipe) -> None:
        if (
            not self._warm_standby
            or self._closed
            or self.launch.port is not None
            or self._standby_task is not None
        ):
            return
        self._standby_task = asyncio.create_task(self._start_fresh_menu(recipe))

    @asynccontextmanager
    async def _fresh_menu_owner(
        self, recipe: StandardRunRecipe
    ) -> AsyncGenerator[OwnedHeadlessInstance]:
        owner: OwnedHeadlessInstance | None = None
        task = self._standby_task
        self._standby_task = None
        if task is not None:
            try:
                candidate = await task
                if candidate.process is not None and candidate.process.returncode is None:
                    owner = candidate
                else:
                    await asyncio.shield(candidate.aclose())
            except Exception:
                owner = None
        if owner is None:
            owner = await self._start_fresh_menu(recipe)
        self._schedule_standby(recipe)
        try:
            yield owner
        finally:
            await asyncio.shield(owner.aclose())

    async def capture(
        self, plan: AdmissionPlan, existing: CheckpointRef | None = None
    ) -> CapturedReach:
        recipe = self._launch_recipe(plan)
        async with OwnedHeadlessInstance(
            self.launch.options(recipe),
            development_checkpoints=True,
            development_replay=self.launch.fast_replay,
            replay_instant_presentation=self.launch.instant_presentation,
            replay_time_scale=self.launch.replay_time_scale,
        ) as owner:
            if owner.receipt.seed != plan.manifest.seed:
                raise AdmissionFailure(
                    Unsupported(cause=UnsupportedCause.INITIAL_CONDITIONS, sequence=None)
                )
            url = f"http://127.0.0.1:{owner.port}"
            async with ModClient(url) as client, CheckpointClient(url) as checkpoints:
                replay = _CaptureReplay(
                    client,
                    checkpoints,
                    _live(client, owner.opening),
                    rank_refs=self.launch.instant_presentation,
                )
                await replay.prefix(plan.prefix)
                boundary = await replay.publication(plan.boundary, plan.boundary_sequence)
                checkpoint, save = await self._checkpoint(plan, checkpoints, boundary, existing)
                suffix = await replay.path(plan.suffix, verify_after=False)
                target = await replay.publication(plan.target, plan.source.anchor.model_sequence)
                follow_on = await replay.path(plan.follow_on, verify_after=True)
        return CapturedReach(
            checkpoint,
            save,
            Reference(
                boundary=boundary.publication,
                suffix=suffix.before,
                target=target.publication,
                follow_on_before=follow_on.before,
                follow_on=follow_on.after,
            ),
            suffix.bindings,
            target.binding,
            follow_on.bindings,
        )

    async def _checkpoint(
        self,
        plan: AdmissionPlan,
        checkpoints: CheckpointClient,
        boundary: _BoundPublication,
        existing: CheckpointRef | None,
    ) -> tuple[CheckpointRef, Path]:
        if existing is not None:
            self._recipe(plan, existing)
            return existing, self.store.checkpoint_path(existing)
        route = _route(boundary.publication.read.observation)
        proof = await checkpoints.capture(route, plan.staging / "capture")
        save = proof.file.path
        if (
            save.is_symlink()
            or save.resolve() != (plan.staging / "capture/current_run.save").resolve()
            or proof.state.route != route
        ):
            raise CheckpointUncertain("The capture proof does not describe the owned boundary.")
        checkpoint = CheckpointRef(
            sha256=proof.file.sha256,
            bytes=proof.file.bytes,
            boundary_sequence=plan.boundary_sequence,
            boundary_cursor=plan.boundary_cursor,
            target=proof.state.target,
        )
        self._recipe(plan, checkpoint)
        return checkpoint, save

    def _launch_recipe(self, plan: AdmissionPlan) -> StandardRunRecipe:
        conditions = plan.manifest.headless
        assert conditions is not None
        from sts2_harness.journal import HeadlessGameMode

        recipe = StandardRunRecipe(
            character=conditions.requested_character,
            ascension=conditions.requested_ascension,
            seed=plan.manifest.seed,
            game_mode=(
                conditions.requested_game_mode
                if isinstance(conditions.requested_game_mode, HeadlessGameMode)
                else HeadlessGameMode.STANDARD
            ),
        )
        template = NativeTemplate(self.launch.template_manifest)
        if (
            template.evidence.manifest_sha256 != plan.manifest.template
            or template.evidence.settings_sha256 != conditions.effective_settings_sha256
            or template.evidence.game_assembly_sha256 != conditions.game_assembly_sha256
        ):
            raise AdmissionFailure(
                Unsupported(cause=UnsupportedCause.INITIAL_CONDITIONS, sequence=None)
            )
        return recipe

    def _recipe(self, plan: AdmissionPlan, checkpoint: CheckpointRef) -> None:
        conditions = plan.manifest.headless
        assert conditions is not None
        target = checkpoint.target
        if (
            target.canonical_seed != plan.manifest.seed
            or target.character != conditions.requested_character.value
            or target.ascension != conditions.requested_ascension
            or target.act != plan.boundary.state.progress.act
            or target.floor != plan.boundary.state.progress.floor
            or checkpoint.boundary_sequence != plan.boundary_sequence
            or checkpoint.boundary_cursor != plan.boundary_cursor
        ):
            raise AdmissionFailure(
                Unsupported(
                    cause=UnsupportedCause.INITIAL_CONDITIONS, sequence=plan.boundary_sequence
                )
            )

    @asynccontextmanager
    async def loaded(
        self,
        case: Case,
        *,
        mutation: LaboratoryRecipe | None = None,
        mutation_stage: MutationStage = MutationStage.BOUNDARY,
    ) -> AsyncGenerator[LoadedTarget]:
        binding = self.store.binding(case)
        reference = self.store.reference(binding)
        plan = plan_admission(
            AdmissionRequest(
                id=case.id,
                archive=case.source.archive,
                anchor=case.source.anchor,
                endpoint=case.endpoint,
            ),
            self.store.directory,
        )
        if plan.source != case.source:
            raise CheckpointUncertain("The original request dependency changed.")
        self._recipe(plan, case.checkpoint)
        path = self.store.checkpoint_path(case.checkpoint)
        recipe = self._launch_recipe(plan)
        async with self._fresh_menu_owner(recipe) as owner:
            url = f"http://127.0.0.1:{owner.port}"
            async with ModClient(url) as client, CheckpointClient(url) as checkpoints:
                proof = await checkpoints.load(path, case.checkpoint.sha256, case.checkpoint.target)
                if (
                    proof.state.target != case.checkpoint.target
                    or proof.file.sha256 != case.checkpoint.sha256
                    or proof.file.bytes != case.checkpoint.bytes
                ):
                    raise CheckpointUncertain(
                        "The load proof differs from the admitted checkpoint."
                    )
                read = await checkpoints.identity()
                if proof.state.route != _route(read.observation):
                    raise CheckpointUncertain("The loaded route differs from its native proof.")
                game = _live(client, read.observation)
                correspondence = LoadedCorrespondence()
                differences: list[AllowedMapDifference] = []
                difference = correspondence.compare(
                    reference.boundary, read, allow_unloaded_room=True
                )
                if difference is not None:
                    differences.append(difference)

                if mutation is not None and mutation_stage is MutationStage.BOUNDARY:
                    if mutation.encounter is MISSING:
                        assert_map_only_suffix(plan.suffix, binding.suffix)
                    read = await self._apply_mutation(url, client, checkpoints, mutation)
                    if mutation.encounter is MISSING:
                        for span, keyed in zip(plan.suffix, binding.suffix, strict=True):

                            async def ready_span(
                                span: ReplaySpan = span,
                                keyed: KeyedRefs = keyed,
                            ) -> IdentityRead:
                                current = await checkpoints.identity()
                                first = span.steps[0]
                                translated = translated_step(
                                    first.step, loaded_refs(keyed, current, first.step)
                                )
                                check_control(
                                    current.observation,
                                    translated,
                                    Relation.REPLAY_LOAD,
                                    first.sequence,
                                )
                                return current

                            read = await _wait_for_result(client, ready_span)
                            prev_seq = read.observation.stamp.observation_sequence
                            await self._loaded_span(game, client, checkpoints, span, keyed, read)
                            read = await wait_ready_identity(checkpoints, min_sequence=prev_seq + 1)
                    refs: Mapping[str, str] = {}
                else:
                    for span, keyed, expected in zip(
                        plan.suffix, binding.suffix, reference.suffix, strict=True
                    ):
                        read, difference = await _loaded_result(
                            client,
                            checkpoints,
                            correspondence,
                            expected,
                            keyed,
                            span.steps[0].step,
                            allow_unloaded_room=True,
                        )
                        if difference is not None:
                            differences.append(difference)
                        await self._loaded_span(game, client, checkpoints, span, keyed, read)
                    read, _ = await _loaded_result(
                        client, checkpoints, correspondence, reference.target
                    )
                    if mutation is not None:
                        read = await self._apply_mutation(url, client, checkpoints, mutation)
                        refs = {}
                    else:
                        refs = loaded_refs(binding.target, read)
                control = await _control(client, native.ControlIntent.PAUSED)
                yield LoadedTarget(
                    game,
                    client,
                    checkpoints,
                    read,
                    refs,
                    tuple(differences),
                    correspondence,
                    SceneInitialConditions(
                        observation=read.observation,
                        control=control,
                        restore=SceneRestore(
                            checkpoint_sha256=proof.file.sha256,
                            checkpoint_bytes=proof.file.bytes,
                            canonical_seed=proof.state.target.canonical_seed,
                            game_mode=proof.state.target.game_mode,
                            character=proof.state.target.character,
                            ascension=proof.state.target.ascension,
                            act=proof.state.target.act,
                            floor=proof.state.target.floor,
                            route=proof.state.route,
                            native_run_instance_id=proof.state.native_run_instance_id,
                            native_revision=proof.state.native_revision,
                        ),
                        template=owner.template.manifest_sha256,
                        game_version=owner.game_version,
                        effective_settings_sha256=owner.template.settings_sha256,
                        game_assembly_sha256=owner.template.game_assembly_sha256,
                        mod_version=owner.mod_version,
                        mod_sha256=owner.mod_sha256,
                    ),
                )

    async def _apply_mutation(
        self,
        url: str,
        client: ModClient,
        checkpoints: CheckpointClient,
        mutation: LaboratoryRecipe,
    ) -> IdentityRead:
        await _control(client, native.ControlIntent.PAUSED)
        async with LaboratoryClient(url, timeout_seconds=120.0) as laboratory:
            reply = await laboratory.construct(mutation)
        if reply.status is LaboratoryOutcome.REJECTED:
            error = reply.error or LaboratoryError(
                code=LaboratoryErrorCode.UNSUPPORTED,
                message="Laboratory mutation was rejected.",
            )
            raise MutationUnsupported(error)
        if reply.status is not LaboratoryOutcome.COMPLETED or reply.observation is None:
            message = (
                reply.error.message
                if reply.error is not None
                else "Laboratory mutation did not complete."
            )
            raise CheckpointUncertain(message)
        return await wait_ready_identity(
            checkpoints,
            expected_location=reply.observation.location,
            min_sequence=reply.observation.stamp.observation_sequence,
        )

    async def verify_follow_on(
        self,
        loaded: LoadedTarget,
        plan: AdmissionPlan,
        reference: Reference,
        binding: ShortcutBinding,
    ) -> None:
        for span, keyed, before, expected in zip(
            plan.follow_on,
            binding.follow_on,
            reference.follow_on_before,
            reference.follow_on,
            strict=True,
        ):
            read, _ = await _loaded_result(
                loaded.client,
                loaded.checkpoints,
                loaded.correspondence,
                before,
                keyed,
                span.steps[0].step,
            )
            await self._loaded_span(
                loaded.game, loaded.client, loaded.checkpoints, span, keyed, read
            )
            await _loaded_result(loaded.client, loaded.checkpoints, loaded.correspondence, expected)

    async def _loaded_span(
        self,
        game: LiveGame,
        client: ModClient,
        checkpoints: CheckpointClient,
        span: ReplaySpan,
        binding: KeyedRefs,
        before: IdentityRead,
    ) -> None:
        read = before
        for index, step in enumerate(span.steps):
            if index:
                read = await checkpoints.identity()
            if read.observation.location != before.observation.location:
                raise CheckpointUncertain("The loaded batch changed its original route.")
            refs = loaded_refs(binding, read, step.step)
            if not index:
                check_control(
                    read.observation,
                    translated_step(step.step, refs),
                    Relation.REPLAY_LOAD,
                    step.sequence,
                )
            await _write(
                game,
                client,
                read.observation,
                translated_step(step.step, refs),
                step,
                Relation.REPLAY_LOAD,
            )
