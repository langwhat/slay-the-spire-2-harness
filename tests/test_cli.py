import asyncio
import json
import signal
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from sts2_harness import cli
from sts2_harness.config import Configuration
from sts2_harness.interactive import InteractiveOptions
from sts2_harness.journal import Journal, Manifest, SessionMaterials


def test_start_stops_on_ctrl_c_without_asyncio_signal_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(loop: asyncio.AbstractEventLoop, signum: int, callback: object) -> None:
        raise NotImplementedError

    started = False

    async def run_external(
        options: InteractiveOptions,
        configuration: Configuration,
        *,
        tool_port: int,
        stop_requested: asyncio.Event,
    ) -> None:
        nonlocal started
        started = True
        signal.raise_signal(signal.SIGINT)
        await asyncio.wait_for(stop_requested.wait(), timeout=2)

    monkeypatch.setattr(asyncio.SelectorEventLoop, "add_signal_handler", unsupported)
    monkeypatch.setattr(cli, "run_external", run_external)
    original = signal.getsignal(signal.SIGINT)
    assert (
        cli.main(["start", "--env-file", str(tmp_path / ".env"), "--set", "STS2_DRIVER=external"])
        == 0
    )
    assert started
    assert signal.getsignal(signal.SIGINT) == original


@pytest.mark.parametrize("historical", [False, True])
def test_journal_displays_recorded_core_identity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], historical: bool
) -> None:
    manifest = Manifest(
        schema_version=21 if historical else 22,
        recording_id="recording",
        core_version="1.2.3",
        core_revision=None if historical else "a" * 40 + "-dirty",
        game_instance_id="game",
        run_id="run",
        materials=SessionMaterials(
            entry_documents_enabled=False, act_guidance={}, battle_guidance=()
        ),
    )
    archive = tmp_path / "recording.sqlite"
    Journal.create(archive, manifest).close()
    if historical:
        with closing(sqlite3.connect(archive)) as connection:
            (value,) = connection.execute("SELECT value FROM manifest").fetchone()
        assert "core_revision" not in json.loads(value)

    assert cli.main(["journal", "--archive", str(archive)]) == 0
    shown = json.loads(capsys.readouterr().out)["manifest"]
    assert shown["schema_version"] == (21 if historical else 22)
    assert shown["core_version"] == manifest.core_version
    assert shown["core_revision"] == manifest.core_revision


def test_headless_max_fps_cli_options_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sts2_harness.headless import HeadlessOptions, PresentationMode

    seen: list[tuple[PresentationMode, int]] = []

    async def fake_headless(
        options: HeadlessOptions,
        configuration: Configuration,
        materials: object,
        input_port: int | None,
    ) -> None:
        del configuration, materials, input_port
        seen.append((options.presentation, options.effective_max_fps))

    monkeypatch.setattr(cli, "_headless", fake_headless)
    env_file = str(tmp_path / ".env")
    base = [
        "headless",
        "--env-file",
        env_file,
        "--set",
        "STS2_DRIVER=external",
        "--game",
        str(tmp_path / "game"),
        "--template",
        str(tmp_path / "template.manifest.json"),
    ]
    assert cli.main(base) == 0
    assert cli.main([*base, "--presentation", "normal"]) == 0
    assert cli.main([*base, "--max-fps", "45"]) == 0
    assert cli.main([*base, "--presentation", "normal", "--max-fps", "60"]) == 0
    assert seen == [
        (PresentationMode.INSTANT, 60),
        (PresentationMode.NORMAL, 30),
        (PresentationMode.INSTANT, 45),
        (PresentationMode.NORMAL, 60),
    ]

    for bad in ("0", "-1"):
        assert cli.main([*base, "--max-fps", bad]) == 2
        assert "FPS limit must be positive" in capsys.readouterr().err

    for non_headless in (
        ["start", "--env-file", env_file, "--max-fps", "30"],
        ["check-config", "--env-file", env_file, "--max-fps", "30"],
        ["journal", "--archive", str(tmp_path / "missing.sqlite"), "--max-fps", "30"],
    ):
        assert cli.main(non_headless) == 2
        assert "--max-fps requires headless" in capsys.readouterr().err

    for non_headless_pres in (
        ["start", "--env-file", env_file, "--presentation", "normal"],
        ["check-config", "--env-file", env_file, "--presentation", "instant"],
    ):
        assert cli.main(non_headless_pres) == 2
        assert "--presentation requires headless" in capsys.readouterr().err

    assert cli.main(["headless", "--env-file", env_file, "--no-shadow-ahead"]) == 2
    assert "--no-shadow-ahead requires start" in capsys.readouterr().err
