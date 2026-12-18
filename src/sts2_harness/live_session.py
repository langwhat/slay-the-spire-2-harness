"""Own live clients and recording decorators outside the run's software state."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from sts2_harness.client import ClientUnavailable, ModClient
from sts2_harness.client import models as native
from sts2_harness.diagnostics import Diagnostics, RecordingSealFailed
from sts2_harness.game import GameIO, LiveGame, RunEnded, RunEndReason
from sts2_harness.journal import ArchiveError, Journal, Manifest, RecordedGame
from sts2_harness.knowledge import Documents
from sts2_harness.llm.client import Llm
from sts2_harness.llm.messages import ModelClient
from sts2_harness.materials import FileDocuments
from sts2_harness.model_journal import (
    RecordedDocuments,
    RecordedLlm,
    RecordedPrompts,
)
from sts2_harness.model_purpose import ModelPurpose
from sts2_harness.prompts import PackagedPrompts
from sts2_harness.recording_storage import pack_archive
from sts2_harness.session import (
    DeckFactory,
    FlowFactory,
    RoleFactory,
    RunFactory,
    RunSession,
    SessionDependencies,
)
from sts2_harness.shadow_ahead import LookaheadPolicy, ShadowAheadGame, ShadowSpawner
from sts2_harness.user_input_values import UserInputSource


async def _completed_location(
    client: ModClient, manifest: Manifest, ended: RunEnded | None
) -> native.Location | None:
    if ended is None or ended.reason is not RunEndReason.TERMINAL:
        return None
    observation = ended.observation
    if observation is None:
        # A terminal action receipt carries no result. Never infer a win or loss from it.
        try:
            state = await client.state()
        except ClientUnavailable:
            return None
        if not isinstance(state, native.StateCompleted):
            return None
        observation = state.observation
    location = observation.location
    if (
        location.game_instance_id == manifest.game_instance_id
        and location.run_id == manifest.run_id
        and isinstance(observation.state, native.TerminalState)
        and observation.state.result
        in (native.TerminalResult.VICTORY, native.TerminalResult.DEFEAT)
    ):
        return location
    return None


@asynccontextmanager
async def live_session(
    client: ModClient,
    manifest: Manifest,
    archive_path: Path,
    *,
    model: Llm | None = None,
    documents: Documents | None = None,
    run_factory: RunFactory | None = None,
    combat_factory: RoleFactory | None = None,
    deck_factory: DeckFactory | None = None,
    flow_factory: FlowFactory | None = None,
    wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
    diagnostics: Diagnostics | None = None,
    stop_requested: Callable[[], bool] | None = None,
    user_input: UserInputSource | None = None,
    display_reasons: bool = False,
    present_card_rewards: bool = False,
    pile_showcase: bool = False,
    shadow_spawner: ShadowSpawner | None = None,
    lookahead_policy: LookaheadPolicy = LookaheadPolicy.BUFFER_1,
) -> AsyncGenerator[RunSession]:
    if model is None and (
        run_factory is None
        or combat_factory is None
        or (flow_factory is None and deck_factory is None)
    ):
        raise ValueError("Default model roles require a model resource.")
    if documents is None and (
        manifest.materials.entry_documents_enabled
        or manifest.materials.act_guidance
        or manifest.materials.battle_guidance
    ):
        raise ValueError("Configured guidance requires a document provider.")
    async with AsyncExitStack() as resources:
        await resources.enter_async_context(client)
        models: dict[ModelPurpose, Llm] = {}
        if model is not None:
            await resources.enter_async_context(model)
            for purpose in ModelPurpose:
                models[purpose] = model.for_purpose(purpose, recording_id=manifest.recording_id)
        effective_manifest = manifest.model_copy(
            update={
                "shadow_ahead": shadow_spawner is not None,
                "lookahead_policy": lookahead_policy.value if shadow_spawner is not None else None,
            }
        )
        journal = Journal.create(archive_path, effective_manifest, diagnostics=diagnostics)
        journal.diagnostics.set_native_card_preview(present_card_rewards)

        completed: native.Location | None = None

        def close_recording() -> None:
            # Journal reports sealing failures; ordinary gameplay and cancellation still finish.
            try:
                journal.close()
            except ArchiveError:
                return
            if completed is None:
                return
            try:
                packed = pack_archive(archive_path)
            except ArchiveError as error:
                journal.diagnostics.emit(
                    RecordingSealFailed.capture(error).model_copy(update={"error": str(error)})
                )
                return
            if diagnostics is not None:
                diagnostics.bind_recording(manifest.recording_id, completed, packed)

        resources.callback(close_recording)
        gui_live = LiveGame(
            client,
            namespace=manifest.recording_id,
            game_instance_id=manifest.game_instance_id,
            run_id=manifest.run_id,
            wait_for_start=True,
            audit=journal,
            wait=wait,
            stop_requested=stop_requested,
            on_status=diagnostics.native_status if diagnostics is not None else None,
            present_card_rewards=present_card_rewards,
        )
        raw_game: GameIO
        if shadow_spawner is not None:
            shadow_game = ShadowAheadGame(
                client,
                gui_live,
                shadow_spawner,
                gui_instance_id=manifest.game_instance_id,
                gui_run_id=manifest.run_id,
                policy=lookahead_policy,
                diagnostics=journal.diagnostics,
                output_directory=archive_path.parent,
                on_divergence=lambda _reason, first_seq: journal.record_shadow_divergence(
                    first_sequence=first_seq
                ),
                on_viewer_reason=journal.record_viewer_reason,
                sequence_provider=lambda: journal.current_sequence,
                wait=wait,
                stop_requested=stop_requested,
            )
            resources.push_async_callback(shadow_game.aclose)
            raw_game = shadow_game
            display_hook = shadow_game.display_for_viewer if display_reasons else None
            present_pile_hook = shadow_game.present_pile_for_viewer if pile_showcase else None
            viewer_reason_hook = shadow_game.viewer_reason_for_viewer
        else:
            raw_game = gui_live
            display_hook = client.display if display_reasons else None
            present_pile_hook = client.present_pile if pile_showcase else None
            viewer_reason_hook = journal.record_viewer_reason
        game = RecordedGame(raw_game, journal)

        def model_client(purpose: ModelPurpose, stream: str) -> ModelClient:
            if model is None:
                raise ValueError("Default model roles require a model resource.")
            return RecordedLlm(models[purpose], journal, role=purpose.owner, stream=stream)

        dependencies = SessionDependencies(
            game,
            RecordedPrompts(PackagedPrompts(), journal),
            RecordedDocuments(documents if documents is not None else FileDocuments(), journal),
            model_client,
            journal.record_card_choice,
            display=display_hook,
            present_pile=present_pile_hook,
            read_status=client.status if pile_showcase else None,
            wait=wait,
            viewer_reason=viewer_reason_hook,
        )
        async with RunSession(
            manifest,
            dependencies,
            run_factory=run_factory,
            combat_factory=combat_factory,
            deck_factory=deck_factory,
            flow_factory=flow_factory,
            diagnostics=journal.diagnostics,
            user_input=user_input,
        ) as session:
            yield session
        completed = await _completed_location(client, manifest, session.ended)
