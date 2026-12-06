"""Local headless Shadow worker spawner backed by OwnedHeadlessInstance."""

import asyncio
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.game import LiveGame, SessionStopped
from sts2_harness.headless import (
    CopiedProfileFiles,
    HeadlessError,
    HeadlessLaunchMode,
    HeadlessOptions,
    OwnedHeadlessInstance,
    PresentationMode,
    StandardRunRecipe,
    resolve_headless_platform,
    rmtree_safe,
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
        self._close_task: asyncio.Task[None] | None = None

    @property
    def live(self) -> LiveGame:
        return self._live

    @property
    def client(self) -> ModClient:
        return self._client

    @property
    def opening(self) -> native.Observation:
        return self._instance.opening

    async def _close_inner(self) -> None:
        try:
            with suppress(Exception):
                await self._client.__aexit__(None, None, None)
        finally:
            try:
                with suppress(Exception):
                    await self._instance.aclose()
            finally:
                if self._cleanup_directory is not None:
                    with suppress(OSError):
                        rmtree_safe(self._cleanup_directory, ignore_errors=True)

    async def aclose(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close_inner())
        cancellation: asyncio.CancelledError | None = None
        while not self._close_task.done():
            try:
                await asyncio.shield(self._close_task)
            except asyncio.CancelledError as error:
                cancellation = error
        self._close_task.result()
        if cancellation is not None:
            raise cancellation


class LocalShadowSpawner:
    """Spawns an isolated headless instant Shadow worker from read-only GUI profile files."""

    def __init__(
        self,
        *,
        output_directory: Path,
        game_override: Path | None = None,
        stop_event: asyncio.Event | None = None,
        stop_requested: Callable[[], bool] | None = None,
        startup_timeout_seconds: float = 90.0,
    ) -> None:
        self._output_directory = output_directory
        self._game_override = game_override
        self._stop_event = stop_event
        self._stop_requested = stop_requested or (
            stop_event.is_set if stop_event is not None else None
        )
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
        if resolve_headless_platform() is None:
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
            profile_id=bootstrap.profile_id,
        )
        if mode is HeadlessLaunchMode.CONTINUE_SAVE and (
            profile.current_run_save_path is None or not profile.current_run_save_path.is_file()
        ):
            return None

        if self._stop_requested is not None and self._stop_requested():
            return None

        shadow_root = self._output_directory / "shadow"
        shadow_root.mkdir(parents=True, exist_ok=True)
        instance_dir = Path(tempfile.mkdtemp(prefix="worker-", dir=shadow_root))
        # OwnedHeadlessInstance expects instance_directory not to exist yet.
        instance_dir.rmdir()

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

        effective_stop_event = self._stop_event
        stop_bridge: asyncio.Task[None] | None = None
        if effective_stop_event is None and self._stop_requested is not None:
            effective_stop_event = asyncio.Event()
            stop_check = self._stop_requested

            async def _bridge_stop() -> None:
                while not stop_check():
                    await asyncio.sleep(0.02)
                effective_stop_event.set()

            stop_bridge = asyncio.create_task(_bridge_stop())

        instance = OwnedHeadlessInstance(
            options,
            stop_requested=effective_stop_event,
            mode=mode,
        )
        try:
            await instance.__aenter__()
        except (HeadlessError, SessionStopped, OSError):
            if stop_bridge is not None:
                stop_bridge.cancel()
                await asyncio.gather(stop_bridge, return_exceptions=True)
            with suppress(OSError):
                rmtree_safe(instance_dir, ignore_errors=True)
            return None
        except BaseException:
            if stop_bridge is not None:
                stop_bridge.cancel()
                await asyncio.gather(stop_bridge, return_exceptions=True)
            with suppress(OSError):
                rmtree_safe(instance_dir, ignore_errors=True)
            raise

        client = ModClient(f"http://127.0.0.1:{instance.port}")
        handle = OwnedShadowHandle(
            instance,
            client,
            LiveGame(
                client,
                namespace=f"shadow-{uuid4().hex[:12]}",
                game_instance_id=instance.opening.location.game_instance_id,
                run_id=instance.opening.location.run_id or "pending",
                wait_for_start=False,
                stop_requested=self._stop_requested,
                present_card_rewards=False,
                event_driven_settle=True,
            ),
            cleanup_directory=instance_dir,
        )
        try:
            await client.__aenter__()
            started = await _await_with_stop(
                client.control(native.ControlIntent.RUNNING),
                effective_stop_event,
            )
            if (
                not isinstance(started, native.ControlReply)
                or started.mode is not native.ControlIntent.RUNNING
            ):
                raise HeadlessError("Shadow instance did not confirm Running control intent.")
            run_id = instance.opening.location.run_id
            if run_id is None:
                raise HeadlessError("Shadow instance opened without an active run ID.")
            return handle
        except Exception:
            await handle.aclose()
            return None
        except BaseException:
            await handle.aclose()
            raise
        finally:
            if stop_bridge is not None:
                stop_bridge.cancel()
                await asyncio.gather(stop_bridge, return_exceptions=True)


async def _await_with_stop[T](
    operation: Awaitable[T],
    stop_event: asyncio.Event | None,
) -> T:
    if stop_event is None:
        return await operation
    if stop_event.is_set():
        close = getattr(operation, "close", None)
        if callable(close):
            close()
        raise SessionStopped()
    op_task = asyncio.ensure_future(operation)
    stop_task = asyncio.create_task(stop_event.wait())
    try:
        await asyncio.wait((op_task, stop_task), return_when=asyncio.FIRST_COMPLETED)
        if stop_task.done() and not op_task.done():
            raise SessionStopped()
        return op_task.result()
    finally:
        if not stop_task.done():
            stop_task.cancel()
        if not op_task.done():
            op_task.cancel()
        cleanup = asyncio.gather(op_task, stop_task, return_exceptions=True)
        cancellation: asyncio.CancelledError | None = None
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError as error:
                cancellation = error
        if cancellation is not None:
            raise cancellation
