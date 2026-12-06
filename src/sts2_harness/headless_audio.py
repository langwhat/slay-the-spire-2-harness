"""Stage instance-owned audio resources before native gameplay starts.

FMOD owns a native file thread independent of Godot's Dummy audio driver.
"""

import hashlib
import json
import os
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, ValidationError

_PCK_SAMPLE_BYTES = 65536


class _CachedProbeMeta(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    user_data_under_home: bool


def configure_audio(engine: Path) -> str:
    directory = engine / "audio"
    shutil.copytree(Path(__file__).with_name("native_audio"), directory)
    manager = json.dumps("*" + (directory / "manager.gd").as_posix())
    return f"\n[Fmod]\nGeneral/auto_initialize=false\n\n[autoload]\nFmodManager={manager}\n"


def audio_overlay_cache_dir(game_version: str, assembly_sha256: str, game_pck: Path) -> Path:
    hasher = hashlib.sha256()
    hasher.update(game_version.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(assembly_sha256.encode("utf-8"))
    hasher.update(b"\0")
    stat = game_pck.stat()
    hasher.update(str(stat.st_size).encode("ascii"))
    hasher.update(b"\0")
    with game_pck.open("rb") as source:
        hasher.update(source.read(_PCK_SAMPLE_BYTES))
        if stat.st_size > _PCK_SAMPLE_BYTES:
            source.seek(max(0, stat.st_size - _PCK_SAMPLE_BYTES))
            hasher.update(source.read(_PCK_SAMPLE_BYTES))
    audio_dir = Path(__file__).with_name("native_audio")
    for path in sorted(audio_dir.iterdir()):
        if path.is_file():
            hasher.update(b"\0")
            hasher.update(path.name.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(path.read_bytes())
    raw_root = os.environ.get("XDG_CACHE_HOME", "").strip()
    if raw_root:
        cache_root = Path(raw_root)
    elif sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        cache_root = Path(local_appdata) if local_appdata else Path.home() / "AppData/Local"
    elif sys.platform.startswith("linux"):
        cache_root = Path.home() / ".cache"
    else:
        cache_root = Path.home() / "Library/Caches"
    return cache_root / "sts2-harness/audio-overlay" / hasher.hexdigest()[:32]


def load_cached_audio_overlay(cache_dir: Path, destination: Path) -> bool | None:
    meta_path = cache_dir / "probe.json"
    pack_path = cache_dir / "overlay.pck"
    if not meta_path.is_file() or not pack_path.is_file():
        return None
    try:
        if pack_path.stat().st_size == 0:
            return None
        meta = _CachedProbeMeta.model_validate_json(meta_path.read_text(encoding="utf-8"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pack_path, destination)
        return meta.user_data_under_home
    except (OSError, ValidationError):
        return None


def store_cached_audio_overlay(
    cache_dir: Path, source: Path, *, user_data_under_home: bool
) -> None:
    with suppress(OSError):
        cache_dir.mkdir(parents=True, exist_ok=True)
        suffix = uuid4().hex
        tmp_pack = cache_dir / f"overlay.pck.tmp.{suffix}"
        tmp_meta = cache_dir / f"probe.json.tmp.{suffix}"
        try:
            shutil.copyfile(source, tmp_pack)
            os.replace(tmp_pack, cache_dir / "overlay.pck")
            tmp_meta.write_text(
                json.dumps({"user_data_under_home": user_data_under_home}),
                encoding="utf-8",
            )
            os.replace(tmp_meta, cache_dir / "probe.json")
        finally:
            tmp_pack.unlink(missing_ok=True)
            tmp_meta.unlink(missing_ok=True)
