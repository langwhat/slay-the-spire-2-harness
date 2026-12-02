"""Local macOS headless Shadow worker spawner backed by OwnedHeadlessInstance."""

import asyncio
import shutil
import sys
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.game import LiveGame
from sts2_harness.headless import (
    CopiedProfileFiles,
    HeadlessError,
    HeadlessLaunchMode,
    HeadlessOptions,
    OwnedHeadlessInstance,
    PresentationMode,
    StandardRunRecipe,
)
from sts2_harness.journal import StandardCharacter
from sts2_harness.shadow_ahead import ShadowHandle


class OwnedShadowHandle:
    """Owns a spawned headless Shadow instance, its HTTP client, and its LiveGame."""

    def __init__(
        self,
        instance: OwnedHeadlessInstance,
        client: ModClient,
        live: LiveGame,
        *,
        cleanup_directory: Path | None = None,
    ) -> None:
        self._instance = instance
        self._client = client
        self._live = live
        self._cleanup_directory = cleanup_directory
        self._closed = False

    @property
    def live(self) -> LiveGame:
        return self._live

    @property
    def client(self) -> ModClient:
        return self._client

    @property
    def opening(self) -> native.Observation:
        return self._instance.opening

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        with suppress(Exception):
            await self._client.__aexit__(None, None, None)
        with suppress(Exception):
            await self._instance.aclose()
        if self._cleanup_directory is not None:
            with suppress(OSError):
                shutil.rmtree(self._cleanup_directory, ignore_errors=True)


class LocalShadowSpawner:
    """Spawns an isolated macOS headless instant Shadow worker from read-only GUI profile files."""

    def __init__(
        self,
        *,
        output_directory: Path,
        game_override: Path | None = None,
        stop_requested: Callable[[], bool] | None = None,
        startup_timeout_seconds: float = 90.0,
    ) -> None:
        self._output_directory = output_directory
        self._game_override = game_override
        self._stop_requested = stop_requested
        self._startup_timeout_seconds = startup_timeout_seconds

    async def spawn_new_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
        return await self._spawn(bootstrap, mode=HeadlessLaunchMode.RECIPE)

    async def spawn_continue_run(self, bootstrap: native.RunBootstrap) -> ShadowHandle | None:
        return await self._spawn(bootstrap, mode=HeadlessLaunchMode.CONTINUE_SAVE)

    async def _spawn(
        self,
        bootstrap: native.RunBootstrap,
        *,
        mode: HeadlessLaunchMode,
    ) -> ShadowHandle | None:
        if sys.platform != "darwin":
            return None
        if bootstrap.game_mode != "standard" or bootstrap.is_custom_game:
            return None
        try:
            character = StandardCharacter(bootstrap.character)
        except ValueError:
            return None
        game_path = self._game_override or Path(bootstrap.executable_path)
        if not game_path.is_file():
            return None
        profile = CopiedProfileFiles(
            settings_path=(
                Path(bootstrap.profile_files.settings_path)
                if bootstrap.profile_files.settings_path
                else None
            ),
            progress_path=(
                Path(bootstrap.profile_files.progress_path)
                if bootstrap.profile_files.progress_path
                else None
            ),
            prefs_path=(
                Path(bootstrap.profile_files.prefs_path)
                if bootstrap.profile_files.prefs_path
                else None
            ),
            current_run_save_path=(
                Path(bootstrap.profile_files.current_run_save_path)
                if bootstrap.profile_files.current_run_save_path
                else None
            ),
        )
        if mode is HeadlessLaunchMode.CONTINUE_SAVE and (
            profile.current_run_save_path is None or not profile.current_run_save_path.is_file()
        ):
            return None

        shadow_root = self._output_directory / "shadow"
        shadow_root.mkdir(parents=True, exist_ok=True)
        instance_dir = Path(tempfile.mkdtemp(prefix="worker-", dir=shadow_root))
        # OwnedHeadlessInstance expects instance_directory not to exist yet.
        instance_dir.rmdir()

        stop_event = asyncio.Event()
        if self._stop_requested is not None and self._stop_requested():
            return None

        options = HeadlessOptions(
            game=game_path,
            template_manifest=None,
            output=shadow_root,
            instance_directory=instance_dir,
            recipe=StandardRunRecipe(
                character=character,
                ascension=bootstrap.ascension,
                seed=bootstrap.canonical_seed,
                continue_existing_run=mode is HeadlessLaunchMode.CONTINUE_SAVE,
            ),
            startup_timeout_seconds=self._startup_timeout_seconds,
            presentation=PresentationMode.INSTANT,
            copied_profile=profile,
        )

        instance = OwnedHeadlessInstance(
            options,
            stop_requested=stop_event,
            mode=mode,
        )
        try:
            await instance.__aenter__()
        except (HeadlessError, OSError):
            with suppress(OSError):
                shutil.rmtree(instance_dir, ignore_errors=True)
            return None

        client = ModClient(f"http://127.0.0.1:{instance.port}")
        try:
            await client.__aenter__()
            started = await client.control(native.ControlIntent.RUNNING)
            if (
                not isinstance(started, native.ControlReply)
                or started.mode is not native.ControlIntent.RUNNING
            ):
                raise HeadlessError("Shadow instance did not confirm Running control intent.")
            run_id = instance.opening.location.run_id
            assert run_id is not None
            live = LiveGame(
                client,
                namespace=f"shadow-{uuid4().hex[:12]}",
                game_instance_id=instance.opening.location.game_instance_id,
                run_id=run_id,
                wait_for_start=False,
                stop_requested=self._stop_requested,
                present_card_rewards=False,
                event_driven_settle=True,
            )
            return OwnedShadowHandle(instance, client, live, cleanup_directory=instance_dir)
        except Exception:
            with suppress(Exception):
                await client.__aexit__(None, None, None)
            with suppress(Exception):
                await instance.aclose()
            with suppress(OSError):
                shutil.rmtree(instance_dir, ignore_errors=True)
            return None
