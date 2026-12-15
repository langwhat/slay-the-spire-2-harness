"""Own one isolated native process and one run, without a resident gameplay loop."""

import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Annotated, Self
from uuid import uuid4

from pydantic import (
    MISSING,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from sts2_harness.capacity import CapacityPolicy
from sts2_harness.child_output import BoundedChildOutput, ChildStream, capture_probe
from sts2_harness.client import ClientUnavailable, ModClient
from sts2_harness.client import models as native
from sts2_harness.client.http import ClientFailureKind, ControlResult, StateResult, StatusResult
from sts2_harness.config import Configuration, ConfigurationError, Driver
from sts2_harness.diagnostics import Diagnostics, Lifecycle
from sts2_harness.entry_materials import EntryMaterials, MaterialContext
from sts2_harness.game import Endpoint, RunEnded, RunEndReason, SessionStopped
from sts2_harness.headless_audio import (
    audio_overlay_cache_dir,
    configure_audio,
    load_cached_audio_overlay,
    store_cached_audio_overlay,
)
from sts2_harness.journal import (
    DeckContextPolicy,
    HeadlessGameMode,
    HeadlessInitialConditions,
    Manifest,
    NativeStartReceipt,
    SessionMaterials,
    StandardCharacter,
    current_core_identity,
)
from sts2_harness.live_session import live_session
from sts2_harness.llm.client import Llm
from sts2_harness.llm.messages import ModelUnavailable
from sts2_harness.mirror_correspondence import is_fresh_room_entry_run_save
from sts2_harness.native_template import NativeTemplate, TemplateError, TemplateEvidence, digest
from sts2_harness.session import RunSession
from sts2_harness.user_input_values import UserInputSource


class HeadlessError(Exception):
    """An isolated launch could not be verified; no other game may be adopted."""


class PresentationMode(StrEnum):
    INSTANT = "instant"
    NORMAL = "normal"


class StandardRunRecipe(native.WireModel):
    character: StandardCharacter = StandardCharacter.SILENT
    ascension: Annotated[int, Field(ge=0, le=10)] = 0
    seed: native.Nonempty | None = None
    continue_existing_run: bool = False
    game_mode: HeadlessGameMode = HeadlessGameMode.STANDARD

    @model_validator(mode="after")
    def _validate_mode_ascension(self) -> Self:
        if self.game_mode is HeadlessGameMode.DREAD and self.ascension != 10:
            raise ValueError("Dread mode uses fixed ascension 10.")
        return self


DEFAULT_HEADLESS_MAX_FPS = 30
DEFAULT_HEADLESS_INSTANT_MAX_FPS = 60


@dataclass(frozen=True)
class CopiedProfileFiles:
    """Read-only source paths copied into an isolated Shadow headless user directory."""

    settings_path: Path | None = None
    progress_path: Path | None = None
    prefs_path: Path | None = None
    current_run_save_path: Path | None = None
    profile_id: int = 1


@dataclass(frozen=True)
class HeadlessOptions:
    game: Path
    template_manifest: Path | None
    output: Path = Path("runs")
    instance_directory: Path | None = None
    port: int | None = None
    recipe: StandardRunRecipe = StandardRunRecipe()
    startup_timeout_seconds: float = 90.0
    max_fps: int | None = None
    presentation: PresentationMode = PresentationMode.INSTANT
    copied_profile: CopiedProfileFiles | None = None

    @property
    def effective_max_fps(self) -> int:
        if self.max_fps is not None:
            return self.max_fps
        return (
            DEFAULT_HEADLESS_INSTANT_MAX_FPS
            if self.presentation is PresentationMode.INSTANT
            else DEFAULT_HEADLESS_MAX_FPS
        )


class BootstrapAttempt(native.WireModel):
    endpoint: Endpoint
    reply: StatusResult | StateResult | ControlResult | None
    error: ClientFailureKind | None


class _Version(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    version: native.Nonempty


class _ModManifestId(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    id: native.Nonempty


class HeadlessPlatform(StrEnum):
    MACOS = "macos"
    WINDOWS = "windows"
    LINUX = "linux"


@dataclass(frozen=True)
class NativeGameLayout:
    platform: HeadlessPlatform
    executable: Path
    resources: Path
    pack: Path
    assembly: Path
    release_info: Path
    mods_directory: Path
    mod_directory: Path


_JSON_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])
_REQUIRED_MOD_ID = "sts2agent"
_MODS_DIRECTORY_SOURCE = "mods_directory"
_DIRECT_USER_DIR_NAME = "SlayTheSpire2"
_WINDOWS_CREATE_NEW_PROCESS_GROUP = 0x00000200
_WINDOWS_CREATE_NO_WINDOW = 0x08000000
# .NET HttpListener registers its listening socket with Windows kernel HTTP.SYS (PID 4).
_WINDOWS_HTTP_SYS_PID = 4
_WINDOWS_PASSTHROUGH_ENV_VARS: frozenset[str] = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "DOTNET_ROOT",
        "COMSPEC",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
    }
)
_LINUX_PASSTHROUGH_ENV_VARS: frozenset[str] = frozenset(
    {
        "DOTNET_ROOT",
        "LD_LIBRARY_PATH",
    }
)
_LOCAL_LISTEN_HOSTS: frozenset[str] = frozenset(
    {
        "127.0.0.1",
        "0.0.0.0",
        "[::1]",
        "[::]",
        "*",
    }
)
_SS_PID_PATTERN = re.compile(r"pid=(\d+)")


def resolve_headless_platform(target_platform: str | None = None) -> HeadlessPlatform | None:
    raw = sys.platform if target_platform is None else target_platform
    if raw == "darwin":
        return HeadlessPlatform.MACOS
    if raw == "win32":
        return HeadlessPlatform.WINDOWS
    if raw.startswith("linux"):
        return HeadlessPlatform.LINUX
    return None


def normalize_native_arch(machine: str) -> str:
    lower = machine.strip().lower()
    if lower in ("amd64", "x86_64", "x64"):
        return "x86_64"
    if lower in ("arm64", "aarch64"):
        return "arm64"
    return lower


def resolve_native_game_layout(
    game: Path,
    *,
    target_platform: str | None = None,
    machine: str | None = None,
) -> NativeGameLayout:
    host_platform = resolve_headless_platform(target_platform)
    if host_platform is None:
        raise HeadlessError(
            "Isolated native launch is currently verified only on macOS, Windows, and Linux."
        )
    resolved = game.resolve(strict=True)
    raw_machine = platform.machine() if machine is None else machine
    arch = normalize_native_arch(raw_machine)
    if host_platform is HeadlessPlatform.MACOS:
        if resolved.parent.name != "MacOS" or not os.access(resolved, os.X_OK):
            raise HeadlessError("--game must identify the installed macOS game executable.")
        resources = resolved.parent.parent / "Resources"
        assembly = resources / f"data_sts2_macos_{raw_machine}" / "sts2.dll"
    elif host_platform is HeadlessPlatform.WINDOWS:
        if not resolved.is_file() or resolved.suffix.lower() != ".exe":
            raise HeadlessError(
                "--game must identify the installed Windows game executable (.exe)."
            )
        resources = resolved.parent
        assembly = resources / f"data_sts2_windows_{arch}" / "sts2.dll"
    else:
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise HeadlessError("--game must identify the installed Linux game executable.")
        resources = resolved.parent
        assembly = resources / f"data_sts2_linux_{arch}" / "sts2.dll"
    packs = list(resources.glob("*.pck"))
    if len(packs) != 1:
        raise HeadlessError("The game installation must contain one native resource pack.")
    mods_directory = resolved.parent / "mods"
    return NativeGameLayout(
        platform=host_platform,
        executable=resolved,
        resources=resources,
        pack=packs[0],
        assembly=assembly,
        release_info=resources / "release_info.json",
        mods_directory=mods_directory,
        mod_directory=mods_directory / _REQUIRED_MOD_ID,
    )


def build_headless_environment(
    directory: Path,
    *,
    target_platform: str | None = None,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    host_platform = resolve_headless_platform(target_platform)
    if host_platform is None:
        raise HeadlessError(
            "Isolated native launch is currently verified only on macOS, Windows, and Linux."
        )
    source_env = os.environ if base_env is None else base_env
    # Deliberately exclude model configuration and credentials from the game environment.
    if host_platform is HeadlessPlatform.WINDOWS:
        environment: dict[str, str] = {}
        for key, value in source_env.items():
            upper = key.upper()
            if upper in _WINDOWS_PASSTHROUGH_ENV_VARS:
                environment[upper] = value
        environment["APPDATA"] = str(directory / "appdata")
        environment["LOCALAPPDATA"] = str(directory / "localappdata")
        environment["PET_BRIDGE_URL"] = "off"
        return environment
    if host_platform is HeadlessPlatform.LINUX:
        environment = {
            "PATH": source_env.get("PATH") or os.defpath,
            "LANG": "en_US.UTF-8",
            "HOME": str(directory / "home"),
            "XDG_DATA_HOME": str(directory / "appdata"),
            "XDG_CONFIG_HOME": str(directory / "config"),
            "XDG_CACHE_HOME": str(directory / "cache"),
            "PET_BRIDGE_URL": "off",
        }
        for key in _LINUX_PASSTHROUGH_ENV_VARS:
            value = source_env.get(key)
            if value:
                environment[key] = value
        return environment
    return {
        "PATH": os.defpath,
        "LANG": "en_US.UTF-8",
        "HOME": str(directory / "home"),
        "XDG_DATA_HOME": str(directory / "appdata"),
        "XDG_CONFIG_HOME": str(directory / "config"),
        "XDG_CACHE_HOME": str(directory / "cache"),
        "PET_BRIDGE_URL": "off",
    }


def parse_windows_netstat_listening_pids(stdout: str, port: int) -> set[int]:
    owners: set[int] = set()
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        if parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING":
            continue
        host, sep, raw_port = parts[1].rpartition(":")
        if sep != ":" or not raw_port.isdigit() or int(raw_port) != port:
            continue
        if host not in ("127.0.0.1", "0.0.0.0", "[::1]", "[::]"):
            continue
        if parts[4].isdigit():
            owners.add(int(parts[4]))
    return owners


def parse_linux_ss_listening_pids(stdout: str, port: int) -> set[int]:
    owners: set[int] = set()
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "LISTEN":
            continue
        host, sep, raw_port = parts[3].rpartition(":")
        if sep != ":" or not raw_port.isdigit() or int(raw_port) != port:
            continue
        if host not in _LOCAL_LISTEN_HOSTS:
            continue
        for match in _SS_PID_PATTERN.finditer(line):
            owners.add(int(match.group(1)))
    return owners


def port_owners_match_child(
    owners: set[int],
    child_pid: int,
    host_platform: HeadlessPlatform,
) -> bool:
    if owners == {child_pid}:
        return True
    return host_platform is HeadlessPlatform.WINDOWS and owners == {_WINDOWS_HTTP_SYS_PID}


def rmtree_safe(path: Path, *, ignore_errors: bool = False) -> None:
    if ignore_errors and not path.exists():
        return

    def _handle_exc(
        func: Callable[..., object],
        target: str,
        exc: BaseException,
    ) -> None:
        if isinstance(exc, PermissionError):
            parent = os.path.dirname(target)
            if parent and os.path.isdir(parent):
                with suppress(OSError):
                    os.chmod(parent, stat.S_IRWXU)
            mode = stat.S_IRWXU if os.path.isdir(target) else (stat.S_IRUSR | stat.S_IWUSR)
            with suppress(OSError):
                os.chmod(target, mode)
            try:
                func(target)
                return
            except OSError:
                if ignore_errors:
                    return
                raise
        if ignore_errors:
            return
        raise exc

    try:
        shutil.rmtree(path, onexc=_handle_exc)
    except FileNotFoundError:
        if not ignore_errors:
            raise
    except OSError:
        if not ignore_errors:
            raise


def stage_main_pack(
    pack: Path,
    engine: Path,
    *,
    host_platform: HeadlessPlatform,
) -> Path:
    """Stage game.pck beside engine/override.cfg so Godot loads the instance override config."""
    staged = engine / "game.pck"
    if host_platform is HeadlessPlatform.WINDOWS:
        # NTFS hardlinks require no elevated privileges and avoid copying the multi-GB pack.
        try:
            os.link(pack, staged)
            return staged
        except OSError:
            pass
        try:
            staged.symlink_to(pack)
            return staged
        except OSError as error:
            raise HeadlessError(
                "Could not hardlink or symlink the game pack into the instance engine directory. "
                "Place the output directory on the same drive as the game or enable Windows "
                "Developer Mode."
            ) from error
    staged.symlink_to(pack)
    return staged


def _windows_no_window_flag() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", _WINDOWS_CREATE_NO_WINDOW))


def _windows_creation_flags() -> int:
    create_new_group = int(
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", _WINDOWS_CREATE_NEW_PROCESS_GROUP)
    )
    return _windows_no_window_flag() | create_new_group


async def _spawn_headless_process(
    arguments: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: Path,
    host_platform: HeadlessPlatform,
) -> asyncio.subprocess.Process:
    if host_platform is HeadlessPlatform.WINDOWS:
        return await asyncio.create_subprocess_exec(
            *arguments,
            env=dict(env),
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_windows_creation_flags(),
        )
    return await asyncio.create_subprocess_exec(
        *arguments,
        env=dict(env),
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )


def _discover_installed_mod_ids(mods_directory: Path) -> set[str]:
    if not mods_directory.is_dir():
        return set()
    discovered: set[str] = set()
    for candidate in mods_directory.rglob("*.json"):
        if not candidate.is_file():
            continue
        try:
            manifest = _ModManifestId.model_validate_json(candidate.read_bytes())
        except (OSError, ValidationError):
            continue
        discovered.add(manifest.id)
    return discovered


def _sanitize_settings_save(
    settings_path: Path,
    *,
    mods_directory: Path | None = None,
) -> None:
    if not settings_path.is_file():
        return
    try:
        payload = _JSON_OBJECT.validate_json(settings_path.read_bytes())
    except (OSError, ValidationError):
        return
    # ModManager treats any mod absent from mod_list as enabled by default, so non-agent mods
    # must be explicitly listed with is_enabled=false to stay disabled in headless workers.
    disabled_mods: dict[tuple[str, str], dict[str, JsonValue]] = {}
    existing_mod_settings = payload.get("mod_settings")
    if isinstance(existing_mod_settings, dict):
        raw_mod_list = existing_mod_settings.get("mod_list")
        if isinstance(raw_mod_list, list):
            for entry in raw_mod_list:
                if not isinstance(entry, dict):
                    continue
                mod_id = entry.get("id")
                if not isinstance(mod_id, str) or not mod_id.strip():
                    continue
                normalized_id = mod_id.strip()
                if normalized_id == _REQUIRED_MOD_ID:
                    continue
                raw_source = entry.get("source")
                source = (
                    raw_source
                    if isinstance(raw_source, str) and raw_source.strip()
                    else _MODS_DIRECTORY_SOURCE
                )
                disabled_mods[(normalized_id, source)] = {
                    "id": normalized_id,
                    "source": source,
                    "is_enabled": False,
                }
    if mods_directory is not None:
        for mod_id in sorted(_discover_installed_mod_ids(mods_directory)):
            if mod_id == _REQUIRED_MOD_ID:
                continue
            disabled_mods.setdefault(
                (mod_id, _MODS_DIRECTORY_SOURCE),
                {
                    "id": mod_id,
                    "source": _MODS_DIRECTORY_SOURCE,
                    "is_enabled": False,
                },
            )
    sanitized_mod_list: list[JsonValue] = [
        {
            "id": _REQUIRED_MOD_ID,
            "source": _MODS_DIRECTORY_SOURCE,
            "is_enabled": True,
        },
        *disabled_mods.values(),
    ]
    payload["mod_settings"] = {
        "mods_enabled": True,
        "mod_list": sanitized_mod_list,
    }
    settings_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


_PROBE = """extends SceneTree
func _initialize():
    print("HARNESS_USER_DATA=" + OS.get_user_data_dir())
    var dsn = ProjectSettings.get_setting("sentry/config/dsn", null)
    var auto_init = ProjectSettings.get_setting("sentry/options/auto_init", null)
    var config_ok = typeof(dsn) == TYPE_STRING and dsn == ""
    if config_ok and typeof(auto_init) == TYPE_BOOL and not auto_init:
        print("HARNESS_SENTRY_PRELAUNCH_CONFIG_OK")
    var audio = root.get_node_or_null("FmodManager")
    if audio == null or not audio.call("prepare"):
        quit(2)
        return
    print("HARNESS_AUDIO_PRELAUNCH_OK")
    quit()
"""

_CLEANUP_TIMEOUT_SECONDS = 5.0
_TERMINATE_TIMEOUT_SECONDS = 10.0


def _candidate_port(requested: int | None) -> int:
    with socket.socket() as candidate:
        candidate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            candidate.bind(("127.0.0.1", requested or 0))
        except OSError as error:
            raise HeadlessError("The requested Mod port is unavailable.") from error
        return candidate.getsockname()[1]


class HeadlessLaunchMode(StrEnum):
    RECIPE = "recipe"
    FRESH_MENU = "fresh_menu"
    CONTINUE_SAVE = "continue_save"


def snapshot_profile_files(
    source: CopiedProfileFiles,
    snapshot_directory: Path,
    *,
    include_run_save: bool,
) -> None:
    if source.profile_id < 1:
        raise HeadlessError("Copied profile ID must be positive.")
    profile_saves = f"default/1/modded/profile{source.profile_id}/saves"
    snapshot_directory.mkdir(parents=True)
    pairs: list[tuple[Path | None, str]] = [
        (source.settings_path, "default/1/settings.save"),
        (source.progress_path, f"{profile_saves}/progress.save"),
        (source.prefs_path, f"{profile_saves}/prefs.save"),
    ]
    if include_run_save:
        if source.current_run_save_path is None or not source.current_run_save_path.is_file():
            raise HeadlessError("Continue launch requires a readable current_run.save file.")
        pairs.append((source.current_run_save_path, f"{profile_saves}/current_run.save"))
    for src, relative in pairs:
        if src is None or not src.is_file():
            continue
        destination = snapshot_directory / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, destination)
        if sys.platform != "win32":
            destination.chmod(0o444)
    if include_run_save:
        copied_run_save = snapshot_directory / f"{profile_saves}/current_run.save"
        if not is_fresh_room_entry_run_save(copied_run_save):
            raise HeadlessError(
                "Copied current_run.save is not a clean room-entry save (pre_finished_room set)."
            )


def restore_profile_snapshot(
    snapshot_directory: Path,
    user_directory: Path,
    *,
    mods_directory: Path | None = None,
) -> None:
    user_directory.mkdir(parents=True)
    for source in snapshot_directory.rglob("*"):
        if not source.is_file():
            continue
        relative = source.relative_to(snapshot_directory)
        destination = user_directory / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        destination.chmod(0o600)
    _sanitize_settings_save(
        user_directory / "default/1/settings.save",
        mods_directory=mods_directory,
    )


class OwnedHeadlessInstance:
    game_version: str
    mod_version: str
    mod_sha256: str
    directory: Path
    user_directory: Path
    template: TemplateEvidence
    environment: dict[str, str]
    alias: Path
    port: int

    def __init__(
        self,
        options: HeadlessOptions,
        *,
        stop_requested: asyncio.Event | None = None,
        mode: HeadlessLaunchMode = HeadlessLaunchMode.RECIPE,
        development_checkpoints: bool = False,
        development_replay: bool = False,
        replay_instant_presentation: bool = True,
        replay_time_scale: float | None = None,
    ) -> None:
        self.options = options
        self._mode = mode
        self._development_checkpoints = development_checkpoints
        self._development_replay = development_replay
        self._replay_instant_presentation = replay_instant_presentation
        self._replay_time_scale = replay_time_scale
        self._stop_requested = stop_requested
        self.process: asyncio.subprocess.Process | None = None
        self.diagnostics: Diagnostics | None = None
        self._alias: Path | None = None
        self._outputs: tuple[BoundedChildOutput, ...] = ()
        self._drains: tuple[asyncio.Task[None], ...] = ()
        self._captures: tuple[asyncio.Task[bytes], ...] = ()
        self._output_incomplete = False
        self._exit_unconfirmed = False

    async def __aenter__(self) -> Self:
        try:
            host_platform = resolve_headless_platform()
            if host_platform is None:
                raise HeadlessError(
                    "Isolated native launch is currently verified only on "
                    "macOS, Windows, and Linux."
                )
            if self.options.port is not None and not 1 <= self.options.port <= 65535:
                raise HeadlessError("The Mod port must be between 1 and 65535.")
            if self.options.startup_timeout_seconds <= 0:
                raise HeadlessError("The native startup timeout must be positive.")
            effective_max_fps = self.options.effective_max_fps
            if effective_max_fps <= 0:
                raise HeadlessError("The headless FPS limit must be positive.")
            layout = resolve_native_game_layout(self.options.game)
            game = layout.executable
            assembly_sha256 = digest(layout.assembly)
            self.game_version = _Version.model_validate_json(
                layout.release_info.read_bytes()
            ).version
            self.mod_version = _Version.model_validate_json(
                (layout.mod_directory / "mod_manifest.json").read_bytes()
            ).version
            self.mod_sha256 = digest(layout.mod_directory / "sts2agent.dll")
            template: NativeTemplate | None = None
            if self.options.copied_profile is not None:
                if self.options.template_manifest is not None:
                    raise HeadlessError(
                        "Provide either template_manifest or copied_profile, not both."
                    )
            else:
                if self.options.template_manifest is None:
                    raise HeadlessError(
                        "Headless startup requires a native template manifest or copied profile."
                    )
                template = NativeTemplate(self.options.template_manifest)
                if assembly_sha256 != template.evidence.game_assembly_sha256:
                    raise HeadlessError("The native template belongs to a different game assembly.")
            initial_port = _candidate_port(self.options.port)
            output = self.options.output.resolve()
            output.mkdir(parents=True, exist_ok=True)
            if self.options.instance_directory is None:
                self.directory = Path(tempfile.mkdtemp(prefix="headless-", dir=output))
            else:
                self.directory = self.options.instance_directory.resolve()
                self.directory.mkdir(parents=True)
            self.diagnostics = Diagnostics(
                None,
                directory=self.directory,
                control_endpoint=f"http://127.0.0.1:{initial_port}/control",
            )
            self.diagnostics.lifecycle(Lifecycle.WAITING_GAME)
            self.user_directory = self.directory / "appdata/SlayTheSpire2"
            profile_snapshot: Path | None = None
            if template is not None:
                self.template = template.copy_to(self.user_directory, output / "templates")
            else:
                assert self.options.copied_profile is not None
                profile_snapshot = self.directory / "profile-snapshot"
                snapshot_profile_files(
                    self.options.copied_profile,
                    profile_snapshot,
                    include_run_save=self._mode is HeadlessLaunchMode.CONTINUE_SAVE,
                )
                restore_profile_snapshot(
                    profile_snapshot,
                    self.user_directory,
                    mods_directory=layout.mods_directory,
                )
            home = self.directory / "home"
            if host_platform is HeadlessPlatform.WINDOWS:
                (self.directory / "appdata").mkdir(parents=True, exist_ok=True)
                (self.directory / "localappdata").mkdir(parents=True, exist_ok=True)
            else:
                home.mkdir()
            engine = self.directory / "engine"
            engine.mkdir()
            custom_user_dir_name = (
                "STS2-Harness-" + uuid4().hex
                if host_platform is HeadlessPlatform.MACOS
                else _DIRECT_USER_DIR_NAME
            )
            main_pack = stage_main_pack(layout.pack, engine, host_platform=host_platform)
            max_fps_setting = (
                "" if self._development_replay else f"run/max_fps={effective_max_fps}\n"
            )
            (engine / "override.cfg").write_text(
                '[application]\nrun/main_scene="res://harness_audio/game.tscn"\n'
                f"{max_fps_setting}"
                "config/use_custom_user_dir=true\n"
                f'config/custom_user_dir_name="{custom_user_dir_name}"\n'
                '\n[sentry]\nconfig/dsn=""\noptions/auto_init=false\n' + configure_audio(engine),
                encoding="utf-8",
            )
            self.environment = build_headless_environment(self.directory)
            arguments = (
                str(game),
                "--headless",
                "--audio-driver",
                "Dummy",
                "--force-steam=off",
                "--main-pack",
                str(main_pack),
                "--path",
                str(engine),
            )
            audio_pack = engine / "audio/overlay.pck"
            overlay_cache = audio_overlay_cache_dir(self.game_version, assembly_sha256, layout.pack)
            cached_under_home = load_cached_audio_overlay(overlay_cache, audio_pack)
            if cached_under_home is not None:
                if host_platform is HeadlessPlatform.WINDOWS:
                    self._alias = None
                    self.alias = self.user_directory
                elif host_platform is HeadlessPlatform.LINUX:
                    if cached_under_home:
                        self._alias = None
                        self.alias = self.user_directory
                    else:
                        alias_parent = home / ".local/share"
                        alias_parent.mkdir(parents=True, exist_ok=True)
                        alias = alias_parent / custom_user_dir_name
                        alias.symlink_to(self.user_directory, target_is_directory=True)
                        self._alias = alias
                        self.alias = alias
                else:
                    alias_parent = (
                        home if cached_under_home else Path.home()
                    ) / "Library/Application Support"
                    alias_parent.mkdir(parents=True, exist_ok=True)
                    alias = alias_parent / custom_user_dir_name
                    alias.symlink_to(self.user_directory, target_is_directory=True)
                    self._alias = alias
                    self.alias = alias
            else:
                probe = engine / "probe.gd"
                probe.write_text(_PROBE, encoding="utf-8")
                async with asyncio.timeout(self.options.startup_timeout_seconds):
                    probe_process = await _spawn_headless_process(
                        (
                            *arguments,
                            "--script",
                            str(probe),
                            "--",
                            "--harness-prepare-audio",
                        ),
                        env=self.environment,
                        cwd=game.parent,
                        host_platform=host_platform,
                    )
                    self.process = probe_process
                    probe_out = await self._probe_output(probe_process)
                lines = probe_out.decode("utf-8", errors="replace").splitlines()
                paths = [
                    line.removeprefix("HARNESS_USER_DATA=")
                    for line in lines
                    if line.startswith("HARNESS_USER_DATA=")
                ]
                if len(paths) != 1:
                    raise HeadlessError("The native probe did not return one owned user-data path.")
                alias = Path(paths[0])
                user_data_under_home = True
                if host_platform is HeadlessPlatform.WINDOWS:
                    if (
                        alias.resolve() != self.user_directory.resolve()
                        or self.user_directory.is_symlink()
                        or not self.user_directory.is_dir()
                    ):
                        raise HeadlessError(
                            "The native user-data path is outside the owned launch namespace."
                        )
                    self._alias = None
                    self.alias = self.user_directory
                elif host_platform is HeadlessPlatform.LINUX:
                    linux_home_alias = home / ".local/share" / custom_user_dir_name
                    if alias.resolve() == self.user_directory.resolve():
                        if self.user_directory.is_symlink() or not self.user_directory.is_dir():
                            raise HeadlessError(
                                "The native probe did not create an owned user-data directory."
                            )
                        self._alias = None
                        self.alias = self.user_directory
                        user_data_under_home = True
                    elif alias.resolve() == linux_home_alias.resolve():
                        if alias.is_symlink() or not alias.is_dir():
                            raise HeadlessError(
                                "The native probe did not create an owned user-data directory."
                            )
                        shutil.move(str(alias), self.directory / "probe-user-data")
                        alias.symlink_to(self.user_directory, target_is_directory=True)
                        self._alias = alias
                        self.alias = alias
                        user_data_under_home = False
                    else:
                        raise HeadlessError(
                            "The native user-data path is outside the owned launch namespace."
                        )
                else:
                    parents = (
                        home / "Library/Application Support",
                        Path.home() / "Library/Application Support",
                    )
                    if alias.name != custom_user_dir_name or alias.parent not in parents:
                        raise HeadlessError(
                            "The native user-data path is outside the owned launch namespace."
                        )
                    if alias.is_symlink() or not alias.is_dir():
                        raise HeadlessError(
                            "The native probe did not create an owned user-data directory."
                        )
                    shutil.move(str(alias), self.directory / "probe-user-data")
                    alias.symlink_to(self.user_directory, target_is_directory=True)
                    self._alias = alias
                    self.alias = alias
                    user_data_under_home = alias.parent == parents[0]
                if (
                    probe_process.returncode != 0
                    or "HARNESS_SENTRY_PRELAUNCH_CONFIG_OK" not in lines
                ):
                    raise HeadlessError(
                        "The native isolation probe did not complete startup preparation."
                    )
                if (
                    "HARNESS_AUDIO_PRELAUNCH_OK" not in lines
                    or not audio_pack.is_file()
                    or audio_pack.stat().st_size == 0
                ):
                    raise HeadlessError(
                        "The native probe did not prepare headless audio isolation."
                    )
                store_cached_audio_overlay(
                    overlay_cache,
                    audio_pack,
                    user_data_under_home=user_data_under_home,
                )
            start = self.directory / "start.json"
            if self._mode is HeadlessLaunchMode.CONTINUE_SAVE:
                recipe = self.options.recipe.model_copy(update={"continue_existing_run": True})
                excluded = (
                    {"game_mode"} if recipe.game_mode is HeadlessGameMode.STANDARD else set[str]()
                )
                start.write_text(recipe.model_dump_json(exclude=excluded), encoding="utf-8")
                self.environment["STS2AGENT_START_RUN_FILE"] = str(start)
            elif self._mode is HeadlessLaunchMode.RECIPE:
                # Omit continue_existing_run (and default game_mode) for baseline Mod compatibility.
                excluded = {"continue_existing_run"}
                if self.options.recipe.game_mode is HeadlessGameMode.STANDARD:
                    excluded.add("game_mode")
                start.write_text(
                    self.options.recipe.model_dump_json(exclude=excluded),
                    encoding="utf-8",
                )
                self.environment["STS2AGENT_START_RUN_FILE"] = str(start)
            if self._development_checkpoints:
                self.environment["STS2_ALLOW_CHECKPOINTS"] = "true"
            if self._development_replay:
                self.environment["STS2AGENT_REPLAY_ACTIVE"] = "1"
                if self._replay_instant_presentation:
                    self.environment["STS2AGENT_REPLAY_PRESENTATION"] = "instant"
                if self._replay_time_scale is not None:
                    self.environment["STS2AGENT_REPLAY_TIME_SCALE"] = str(self._replay_time_scale)
            elif self.options.presentation is PresentationMode.INSTANT:
                self.environment["STS2AGENT_PRESENTATION"] = PresentationMode.INSTANT.value
            self.environment["STS2AGENT_GRACEFUL_HEADLESS_EXIT"] = "1"
            self._outputs = tuple(
                BoundedChildOutput(self.directory, stream) for stream in ChildStream
            )
            for attempt in range(3 if self.options.port is None else 1):
                self.port = initial_port if attempt == 0 else _candidate_port(None)
                self.environment["STS2AGENT_PORT"] = str(self.port)
                self.process = await _spawn_headless_process(
                    arguments,
                    env=self.environment,
                    cwd=game.parent,
                    host_platform=host_platform,
                )
                assert self.process.stdout is not None and self.process.stderr is not None
                self._drains = tuple(
                    asyncio.create_task(output.drain(reader))
                    for output, reader in zip(
                        self._outputs, (self.process.stdout, self.process.stderr), strict=True
                    )
                )
                self.diagnostics.headless_instance(
                    self.directory, self.user_directory, self.alias, self.process.pid, self.port
                )
                try:
                    async with asyncio.timeout(self.options.startup_timeout_seconds):
                        await self._ready(start, host_platform)
                    return self
                except _PortCollision:
                    await self._stop_child()
                    if self.options.port is not None or attempt == 2:
                        raise HeadlessError(
                            "The owned child did not acquire its Mod port."
                        ) from None
                    start.with_name(start.name + ".result.json").unlink(missing_ok=True)
                    rmtree_safe(self.user_directory)
                    if template is not None:
                        template.copy_to(self.user_directory, output / "templates")
                    else:
                        assert profile_snapshot is not None
                        restore_profile_snapshot(
                            profile_snapshot,
                            self.user_directory,
                            mods_directory=layout.mods_directory,
                        )
            raise AssertionError("Native launch attempts exhausted.")
        except SessionStopped:
            if self.diagnostics is not None:
                self.diagnostics.lifecycle(Lifecycle.STOPPED)
            await self.aclose()
            raise
        except (OSError, ValidationError, TimeoutError, TemplateError) as error:
            if self.diagnostics is not None:
                self.diagnostics.lifecycle(Lifecycle.FAILED)
            await self.aclose()
            if isinstance(error, TemplateError):
                raise HeadlessError(str(error)) from error
            raise HeadlessError(
                "Isolated native startup failed; inspect the instance startup evidence."
            ) from error
        except BaseException:
            if self.diagnostics is not None:
                self.diagnostics.lifecycle(Lifecycle.FAILED)
            await self.aclose()
            raise

    async def _listening_port_owners(self, host_platform: HeadlessPlatform) -> set[int]:
        command: tuple[str, ...]
        creationflags: int | None = None
        if host_platform is HeadlessPlatform.WINDOWS:
            command = ("netstat", "-ano", "-p", "TCP")
            creationflags = _windows_no_window_flag()
        elif host_platform is HeadlessPlatform.LINUX:
            lsof_bin = shutil.which("lsof")
            if lsof_bin is not None:
                command = (lsof_bin, "-nP", f"-iTCP:{self.port}", "-sTCP:LISTEN", "-t")
            else:
                ss_bin = shutil.which("ss")
                if ss_bin is None:
                    raise HeadlessError(
                        "Unable to verify listening port owner on Linux: "
                        "neither lsof nor ss is installed."
                    )
                command = (ss_bin, "-H", "-l", "-n", "-t", "-p")
        else:
            lsof_bin = (
                "/usr/sbin/lsof" if Path("/usr/sbin/lsof").is_file() else shutil.which("lsof")
            )
            if lsof_bin is None:
                raise HeadlessError("Unable to verify listening port owner: lsof is not installed.")
            command = (lsof_bin, "-nP", f"-iTCP:{self.port}", "-sTCP:LISTEN", "-t")

        if creationflags is not None:
            listener = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=creationflags,
            )
        else:
            listener = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        try:
            stdout, _ = await self._await_with_stop(listener.communicate())
        finally:
            if listener.returncode is None:
                with suppress(ProcessLookupError, OSError):
                    listener.terminate()
                try:
                    await asyncio.wait_for(listener.wait(), timeout=2.0)
                except TimeoutError:
                    with suppress(ProcessLookupError, OSError):
                        listener.kill()
                    with suppress(TimeoutError):
                        await asyncio.wait_for(listener.wait(), timeout=2.0)
                except asyncio.CancelledError:
                    with suppress(ProcessLookupError, OSError):
                        listener.kill()
                    raise
        text = stdout.decode("utf-8", errors="replace")
        if host_platform is HeadlessPlatform.WINDOWS:
            return parse_windows_netstat_listening_pids(text, self.port)
        if host_platform is HeadlessPlatform.LINUX and Path(command[0]).name == "ss":
            return parse_linux_ss_listening_pids(text, self.port)
        return {int(value) for value in text.split() if value.isdigit()}

    async def _ready(self, start: Path, host_platform: HeadlessPlatform) -> None:
        assert self.process is not None
        receipt = Path(str(start) + ".result.json")
        recipe = self.options.recipe
        seed = recipe.seed or ""
        # The Mod verifies Unicode casing using the game's .NET rules.
        expected_seed = (
            seed.strip(" \t\n\v\f\r").upper().replace("O", "0").replace("I", "1")
            if seed.isascii()
            else ""
        )
        async with ModClient(f"http://127.0.0.1:{self.port}") as client:
            previous: native.Observation | None = None
            previous_menu: native.Status | None = None
            port_owner_verified = False
            needs_receipt = self._mode in (
                HeadlessLaunchMode.RECIPE,
                HeadlessLaunchMode.CONTINUE_SAVE,
            )
            loop = asyncio.get_running_loop()
            last_probe = -1.0
            while True:
                if self._stop_requested is not None and self._stop_requested.is_set():
                    raise SessionStopped()
                if self.process.returncode is not None:
                    raise HeadlessError("The owned native process exited before readiness.")
                if not port_owner_verified:
                    now = loop.time()
                    receipt_ready = not needs_receipt or receipt.exists()
                    if receipt_ready or now - last_probe >= 1.0:
                        last_probe = now
                        owners = await self._listening_port_owners(host_platform)
                        if owners:
                            if not port_owners_match_child(owners, self.process.pid, host_platform):
                                raise _PortCollision()
                            port_owner_verified = True
                    if not port_owner_verified or not receipt_ready:
                        previous = None
                        previous_menu = None
                        await self._await_with_stop(asyncio.sleep(0.05))
                        continue
                elif needs_receipt and not receipt.exists():
                    previous = None
                    previous_menu = None
                    await self._await_with_stop(asyncio.sleep(0.05))
                    continue
                try:
                    if self._mode in (HeadlessLaunchMode.RECIPE, HeadlessLaunchMode.CONTINUE_SAVE):
                        self.receipt = NativeStartReceipt.model_validate_json(receipt.read_bytes())
                    status = await self._await_with_stop(client.status())
                    self.bootstrap(Endpoint.STATUS, status)
                except ClientUnavailable as error:
                    self.bootstrap(Endpoint.STATUS, error=error.reason)
                    previous = None
                    previous_menu = None
                    await self._await_with_stop(asyncio.sleep(0.1))
                    continue
                if self._mode is HeadlessLaunchMode.FRESH_MENU:
                    if not isinstance(status, native.Status):
                        raise HeadlessError("The owned menu did not return public status.")
                    if status.input_readiness is native.InputReadiness.BUSY:
                        previous_menu = None
                    elif (
                        status.control_intent is native.ControlIntent.PAUSED
                        and status.location.run_id is None
                        and status.location.node_id is None
                        and status.location.owner is None
                        and status.receipt is None
                    ):
                        if previous_menu == status:
                            return
                        previous_menu = status
                    else:
                        raise HeadlessError(
                            "Checkpoint loading requires an owned fresh paused menu."
                        )
                    await self._await_with_stop(asyncio.sleep(0.1))
                    continue
                try:
                    state = await self._await_with_stop(client.state())
                    self.bootstrap(Endpoint.STATE, state)
                except ClientUnavailable as error:
                    self.bootstrap(Endpoint.STATE, error=error.reason)
                    previous = None
                    await self._await_with_stop(asyncio.sleep(0.1))
                    continue
                if not isinstance(status, native.Status) or not isinstance(
                    state, native.StateCompleted
                ):
                    raise HeadlessError(
                        "The owned native process did not return ready public state."
                    )
                observation = state.observation
                readiness = (status.input_readiness, observation.input_readiness)
                if any(
                    value not in (native.InputReadiness.READY, native.InputReadiness.BUSY)
                    for value in readiness
                ):
                    raise HeadlessError("The controlled native start is not ready for run input.")
                if native.InputReadiness.BUSY in readiness:
                    previous = None
                    await self._await_with_stop(asyncio.sleep(0.1))
                    continue
                assert self.receipt is not None
                state_ok = (
                    isinstance(observation.state, (native.RunState, native.CombatState))
                    if self._mode is HeadlessLaunchMode.CONTINUE_SAVE
                    else isinstance(observation.state, native.RunState)
                )
                effective_game_mode = (
                    observation.run_rules.game_mode
                    if isinstance(observation.run_rules.game_mode, str)
                    else HeadlessGameMode.STANDARD.value
                )
                if (
                    status.control_intent is not native.ControlIntent.PAUSED
                    or status.location != observation.location
                    or observation.location.run_id is None
                    or not state_ok
                    or observation.state.player.definition_id
                    != f"CHARACTER.{recipe.character.value}"
                    or (
                        self._mode is HeadlessLaunchMode.RECIPE
                        and effective_game_mode != recipe.game_mode.value
                    )
                    or observation.run_rules.ascension != recipe.ascension
                    or (expected_seed and self.receipt.seed != expected_seed)
                ):
                    raise HeadlessError(
                        "The controlled native start did not match the paused run recipe."
                    )
                if (
                    previous is not None
                    and previous.location == observation.location
                    and previous.state == observation.state
                ):
                    self.opening = observation
                    (self.directory / "initial-observation.json").write_text(
                        observation.to_json(), encoding="utf-8"
                    )
                    return
                previous = observation
                await self._await_with_stop(asyncio.sleep(0.1))

    def bootstrap(
        self,
        endpoint: Endpoint,
        reply: StatusResult | StateResult | ControlResult | None = None,
        *,
        error: ClientFailureKind | None = None,
    ) -> None:
        with (self.directory / "bootstrap.jsonl").open("a", encoding="utf-8") as destination:
            destination.write(
                BootstrapAttempt(endpoint=endpoint, reply=reply, error=error).to_json() + "\n"
            )

    async def _await_with_stop[T](self, operation: Awaitable[T]) -> T:
        if self._stop_requested is None:
            return await operation
        if self._stop_requested.is_set():
            close = getattr(operation, "close", None)
            if callable(close):
                close()
            raise SessionStopped()
        op_task = asyncio.ensure_future(operation)
        stop_task = asyncio.create_task(self._stop_requested.wait())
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

    async def _probe_output(self, process: asyncio.subprocess.Process) -> bytes:
        assert process.stdout is not None and process.stderr is not None
        overflow = asyncio.Event()
        self._captures = tuple(
            asyncio.create_task(capture_probe(reader, overflow))
            for reader in (process.stdout, process.stderr)
        )
        exited = asyncio.create_task(process.wait())
        exceeded = asyncio.create_task(overflow.wait())
        stopped = (
            asyncio.create_task(self._stop_requested.wait())
            if self._stop_requested is not None
            else None
        )
        waiters: tuple[asyncio.Task[object], ...] = (
            (exited, exceeded, stopped) if stopped is not None else (exited, exceeded)
        )
        captures = self._captures
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            exited.cancel()
            exceeded.cancel()
            if stopped is not None:
                stopped.cancel()
                await asyncio.gather(exited, exceeded, stopped, return_exceptions=True)
            else:
                await asyncio.gather(exited, exceeded, return_exceptions=True)
            await self._stop_child()
        if self._stop_requested is not None and self._stop_requested.is_set():
            raise SessionStopped()
        if overflow.is_set():
            raise HeadlessError("The native isolation probe exceeded its output limit.")
        return captures[0].result()

    async def _stop_child(self) -> None:
        cleanup = asyncio.create_task(self._reap_child())
        cancellation: asyncio.CancelledError | None = None
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError as error:
                cancellation = error
        cleanup.result()
        if cancellation is not None:
            raise cancellation

    async def _wait_process_group_gone(self, pgid: int, deadline: float) -> bool:
        loop = asyncio.get_running_loop()
        while True:
            try:
                os.killpg(pgid, 0)
            except OSError:
                return True
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(0.05, remaining))

    async def _taskkill_windows_tree(self, pid: int) -> bool:
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=_windows_no_window_flag(),
            )
        except OSError:
            return False
        try:
            await asyncio.wait_for(killer.wait(), timeout=_CLEANUP_TIMEOUT_SECONDS)
        except TimeoutError:
            with suppress(ProcessLookupError, OSError):
                killer.kill()
            with suppress(TimeoutError):
                await asyncio.wait_for(killer.wait(), timeout=2.0)
            return False
        return killer.returncode == 0

    async def _reap_child(self) -> None:
        if self._exit_unconfirmed:
            raise HeadlessError("The owned native process exit could not be confirmed.")
        if self._output_incomplete:
            raise HeadlessError("The owned native output did not finish draining.")
        process = self.process
        if process is None:
            return
        exited = asyncio.create_task(process.wait())
        loop = asyncio.get_running_loop()
        if sys.platform == "win32":
            if process.returncode is None:
                with suppress(ProcessLookupError, OSError):
                    process.terminate()
                await asyncio.wait((exited,), timeout=_TERMINATE_TIMEOUT_SECONDS)
            if not exited.done():
                killed_tree = await self._taskkill_windows_tree(process.pid)
                if not killed_tree and process.returncode is None:
                    with suppress(ProcessLookupError, OSError):
                        process.kill()
            if not exited.done():
                await asyncio.wait((exited,), timeout=_CLEANUP_TIMEOUT_SECONDS)
            if not exited.done():
                exited.cancel()
                self._exit_unconfirmed = True
                raise HeadlessError("The owned native process exit could not be confirmed.")
            exited.result()
        else:
            killpg_supported = True
            group_gone = False
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                group_gone = True
            except OSError:
                killpg_supported = False
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        process.terminate()
            if not group_gone:
                terminate_deadline = loop.time() + _TERMINATE_TIMEOUT_SECONDS
                if not exited.done():
                    await asyncio.wait(
                        (exited,), timeout=max(0.0, terminate_deadline - loop.time())
                    )
                if killpg_supported and exited.done():
                    group_gone = await self._wait_process_group_gone(
                        process.pid, terminate_deadline
                    )
            if not exited.done() or (killpg_supported and not group_gone):
                if killpg_supported:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        group_gone = True
                    except OSError:
                        if process.returncode is None:
                            with suppress(ProcessLookupError):
                                process.kill()
                elif process.returncode is None:
                    with suppress(ProcessLookupError):
                        process.kill()
            if not exited.done():
                await asyncio.wait((exited,), timeout=_CLEANUP_TIMEOUT_SECONDS)
            if not exited.done():
                exited.cancel()
                self._exit_unconfirmed = True
                raise HeadlessError("The owned native process exit could not be confirmed.")
            exited.result()
            if killpg_supported and not group_gone:
                await self._wait_process_group_gone(
                    process.pid, loop.time() + _CLEANUP_TIMEOUT_SECONDS
                )
        drains = self._drains
        captures = self._captures
        output_tasks = (*drains, *captures)
        if output_tasks:
            _, pending = await asyncio.wait(output_tasks, timeout=_CLEANUP_TIMEOUT_SECONDS)
            if pending:
                self._output_incomplete = True
                for task in pending:
                    task.cancel()
                await asyncio.wait(pending, timeout=_CLEANUP_TIMEOUT_SECONDS)
                raise HeadlessError("The owned native output did not finish draining.")
        drain_results = await asyncio.gather(*drains, return_exceptions=True)
        capture_results = await asyncio.gather(*captures, return_exceptions=True)
        for stream, capture in zip(ChildStream, captures, strict=False):
            if not capture.cancelled() and capture.exception() is None:
                (self.directory / f"probe.{stream.value}.log").write_bytes(capture.result())
        for result in (*drain_results, *capture_results):
            if isinstance(result, BaseException):
                raise result
        self.process = None
        self._drains = ()
        self._captures = ()

    async def _close(self) -> None:
        try:
            await self._stop_child()
            if self._alias is not None:
                if not self._alias.is_symlink() or self._alias.readlink() != self.user_directory:
                    raise HeadlessError("The owned native user-data alias no longer matches.")
                self._alias.unlink()
                self._alias = None
        finally:
            for output in self._outputs:
                output.close()
            if self.diagnostics is not None:
                self.diagnostics.close()

    async def aclose(self) -> None:
        cleanup = asyncio.create_task(self._close())
        cancellation: asyncio.CancelledError | None = None
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError as error:
                cancellation = error
        cleanup.result()
        if cancellation is not None:
            raise cancellation

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()


class _PortCollision(Exception):
    pass


type SessionFactory = Callable[
    [Manifest, Path, Diagnostics], AbstractAsyncContextManager[RunSession]
]


async def run_headless(
    options: HeadlessOptions,
    configuration: Configuration,
    *,
    stop_requested: asyncio.Event,
    session_factory: SessionFactory | None = None,
    materials: EntryMaterials | None = None,
    user_input: UserInputSource | None = None,
    tool_port: int = 17878,
) -> RunEnded | None:
    if configuration.driver is Driver.BUILTIN:
        if configuration.model is None:
            raise ConfigurationError(
                "Headless startup requires builtin driving and a configured model."
            )
        model = configuration.model
        try:
            Llm.validate_configuration(model)
        except ModelUnavailable as error:
            raise ConfigurationError(str(error)) from None
    elif not 0 <= tool_port <= 65535:
        raise ConfigurationError("The tool port must be between 0 and 65535.")
    if stop_requested.is_set():
        return None
    try:
        async with OwnedHeadlessInstance(options, stop_requested=stop_requested) as instance:
            assert instance.process is not None
            diagnostics = instance.diagnostics
            assert diagnostics is not None
            diagnostics.configured(configuration, instance.port)
            diagnostics.native_status(
                native.Status(
                    presentation=None,
                    location=instance.opening.location,
                    input_readiness=instance.opening.input_readiness,
                    control_intent=native.ControlIntent.PAUSED,
                    receipt=None,
                ),
                True,
            )
            try:
                if stop_requested.is_set():
                    diagnostics.lifecycle(Lifecycle.STOPPED)
                    return None
                # Initial control is a host bootstrap fact, before Journal and gameplay ownership.
                async with ModClient(f"http://127.0.0.1:{instance.port}") as control:
                    try:
                        initial_control = await control.control(native.ControlIntent.RUNNING)
                    except ClientUnavailable as error:
                        instance.bootstrap(Endpoint.CONTROL, error=error.reason)
                        raise HeadlessError(
                            "Initial Start could not be confirmed; it will not be resent."
                        ) from error
                    instance.bootstrap(Endpoint.CONTROL, initial_control)
                (instance.directory / "initial-control.json").write_text(
                    initial_control.to_json(), encoding="utf-8"
                )
                if (
                    not isinstance(initial_control, native.ControlReply)
                    or initial_control.mode is not native.ControlIntent.RUNNING
                ):
                    raise HeadlessError("The native process did not confirm initial Start.")
            except BaseException:
                diagnostics.lifecycle(Lifecycle.FAILED)
                raise
            if configuration.driver is Driver.EXTERNAL:
                from sts2_harness.external_http import serve_external

                child_exited = False

                async def watch_external_child() -> None:
                    nonlocal child_exited
                    assert instance.process is not None
                    await instance.process.wait()
                    child_exited = True
                    stop_requested.set()

                ready_path = instance.directory / "external-ready.json"

                def write_ready(bound_port: int) -> None:
                    assert instance.process is not None
                    payload = {
                        "tool_url": f"http://127.0.0.1:{bound_port}",
                        "tool_port": bound_port,
                        "mod_port": instance.port,
                        "backend_pid": os.getpid(),
                        "game_pid": instance.process.pid,
                        "run_id": instance.opening.location.run_id,
                        "seed": instance.receipt.seed,
                        "character": options.recipe.character.value,
                        **(
                            {"game_mode": options.recipe.game_mode.value}
                            if options.recipe.game_mode is not HeadlessGameMode.STANDARD
                            else {}
                        ),
                        "ascension": options.recipe.ascension,
                        "instance_dir": str(instance.directory),
                        "presentation": options.presentation.value,
                    }
                    ready_text = json.dumps(payload, ensure_ascii=False)
                    tmp_path = instance.directory / "external-ready.json.tmp"
                    tmp_path.write_text(ready_text + "\n", encoding="utf-8")
                    os.replace(tmp_path, ready_path)
                    print(ready_text, flush=True)

                monitor = asyncio.create_task(watch_external_child())
                try:
                    diagnostics.lifecycle(Lifecycle.RUNNING)
                    ended = await serve_external(
                        ModClient(f"http://127.0.0.1:{instance.port}"),
                        tool_port=tool_port,
                        diagnostics=diagnostics,
                        stop_requested=stop_requested,
                        materials=materials,
                        auto_pause=False,
                        display_reasons=True,
                        default_ascension=options.recipe.ascension,
                        on_listening=write_ready,
                        stop_on_terminal=True,
                    )
                    if ended is not None:
                        diagnostics.lifecycle(Lifecycle.TERMINAL)
                        return ended
                    if child_exited or instance.process.returncode is not None:
                        raise HeadlessError(
                            "The owned game exited before the external session stopped."
                        )
                    diagnostics.lifecycle(Lifecycle.STOPPED)
                    return None
                except BaseException:
                    diagnostics.lifecycle(Lifecycle.FAILED)
                    raise
                finally:
                    with suppress(FileNotFoundError):
                        ready_path.unlink()
                    monitor.cancel()
                    with suppress(asyncio.CancelledError):
                        await monitor
            assert configuration.model is not None
            model = configuration.model
            run_id = instance.opening.location.run_id
            assert run_id is not None
            manifest = Manifest(
                minimal=configuration.minimal,
                deck_context_policy=DeckContextPolicy.ACT_LOCAL_V1,
                capacity_policy=CapacityPolicy.for_configuration(model),
                materials=materials.settings
                if materials is not None
                else SessionMaterials(
                    entry_documents_enabled=False, act_guidance={}, battle_guidance=()
                ),
                recording_id=uuid4().hex,
                game_instance_id=instance.opening.location.game_instance_id,
                run_id=run_id,
                initial_notes="",
                seed=instance.receipt.seed,
                template=instance.template.manifest_sha256,
                game_version=instance.game_version,
                headless=HeadlessInitialConditions(
                    requested_character=options.recipe.character,
                    requested_ascension=options.recipe.ascension,
                    requested_game_mode=(
                        options.recipe.game_mode
                        if options.recipe.game_mode is not HeadlessGameMode.STANDARD
                        else MISSING
                    ),
                    effective_settings_sha256=instance.template.settings_sha256,
                    game_assembly_sha256=instance.template.game_assembly_sha256,
                    mod_version=instance.mod_version,
                    mod_sha256=instance.mod_sha256,
                    start_receipt=instance.receipt,
                    initial_control=initial_control,
                    initial_observation_sha256=hashlib.sha256(
                        instance.opening.to_json().encode()
                    ).hexdigest(),
                ),
                **current_core_identity(),
            )
            archive = instance.directory / "archive.sqlite"
            diagnostics.bind_recording(manifest.recording_id, instance.opening.location, archive)

            def new_session(
                manifest: Manifest, archive: Path, diagnostics: Diagnostics
            ) -> AbstractAsyncContextManager[RunSession]:
                return live_session(
                    ModClient(f"http://127.0.0.1:{instance.port}"),
                    manifest,
                    archive,
                    model=Llm(model),
                    documents=materials.documents(
                        MaterialContext(options.recipe.ascension, configuration.minimal)
                    )
                    if materials is not None
                    else None,
                    diagnostics=diagnostics,
                    stop_requested=stop_requested.is_set,
                    user_input=user_input,
                )

            factory = session_factory or new_session

            async def watch_child() -> None:
                assert instance.process is not None
                await instance.process.wait()
                stop_requested.set()

            monitor = asyncio.create_task(watch_child())
            try:
                async with factory(manifest, archive, diagnostics) as session:
                    diagnostics.lifecycle(Lifecycle.RUNNING)
                    ended = await session.run()
                    diagnostics.lifecycle(
                        Lifecycle.TERMINAL
                        if ended.reason is RunEndReason.TERMINAL
                        else Lifecycle.STOPPED
                    )
                    return ended
            except SessionStopped:
                if instance.process.returncode is not None:
                    diagnostics.lifecycle(Lifecycle.FAILED)
                    raise HeadlessError("The owned game exited before the run completed.") from None
                diagnostics.lifecycle(Lifecycle.STOPPING)
                diagnostics.lifecycle(Lifecycle.STOPPED)
                return None
            except BaseException:
                diagnostics.lifecycle(Lifecycle.FAILED)
                raise
            finally:
                monitor.cancel()
                with suppress(asyncio.CancelledError):
                    await monitor
    except SessionStopped:
        return None
