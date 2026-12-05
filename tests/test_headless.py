import hashlib
import json
import sys
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import pytest

from sts2_harness.session import RunSession


def template_fixture(directory: Path) -> Path:
    source = directory / "template"
    files: list[dict[str, str]] = []
    for relative in (
        "default/1/settings.save",
        "default/1/modded/profile1/saves/progress.save",
        "default/1/modded/profile1/saves/prefs.save",
    ):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())
        path.chmod(0o444)
        files.append({"path": relative, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    manifest = directory / "template.manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "files": files,
                "game_assembly_sha256": "a" * 64,
                "generator_sha256": "b" * 64,
                "epochs": 1,
                "cards": 1,
                "relics": 1,
                "potions": 1,
                "characters": [
                    f"CHARACTER.{name}"
                    for name in ("IRONCLAD", "SILENT", "REGENT", "NECROBINDER", "DEFECT")
                ],
                "ascension_total": 50,
                "runs": 1,
                "bosses_seen": ["ENCOUNTER.VANTOM_BOSS"],
                "history": 0,
                "has_run": False,
                "has_multiplayer_run": False,
                "tutorials_seen": True,
                "ascension_ftue_seen": True,
            }
        )
    )
    return manifest


def test_each_instance_copies_the_verified_template_without_reusing_progress(
    tmp_path: Path,
) -> None:
    from sts2_harness.native_template import NativeTemplate

    manifest = template_fixture(tmp_path)
    template = NativeTemplate(manifest)
    first = tmp_path / "first"
    second = tmp_path / "second"
    retained = tmp_path / "archive" / "templates"
    evidence = template.copy_to(first, retained)
    progress = Path("default/1/modded/profile1/saves/progress.save")
    (first / progress).write_text("mutated")
    assert template.copy_to(second, retained) == evidence
    assert (second / progress).read_text() == progress.as_posix()
    assert (tmp_path / "template" / progress).read_text() == progress.as_posix()
    assert len(list(retained.iterdir())) == 1
    assert evidence.settings_sha256 == hashlib.sha256(b"default/1/settings.save").hexdigest()
    with pytest.raises(FileExistsError):
        template.copy_to(first, retained)


def test_corrupt_template_is_rejected_before_creating_a_writable_profile(tmp_path: Path) -> None:
    from sts2_harness.native_template import NativeTemplate, TemplateError

    manifest = template_fixture(tmp_path)
    settings = tmp_path / "template/default/1/settings.save"
    settings.chmod(0o644)
    settings.write_text("changed")
    settings.chmod(0o444)
    with pytest.raises(TemplateError):
        NativeTemplate(manifest).copy_to(tmp_path / "instance", tmp_path / "archive")
    assert not (tmp_path / "instance").exists()


@pytest.mark.parametrize(
    "changes", [{"runs": 0}, {"runs": True}, {"bosses_seen": None}, {"bosses_seen": []}]
)
def test_template_requires_veteran_progress(tmp_path: Path, changes: dict[str, object]) -> None:
    from sts2_harness.native_template import NativeTemplate, TemplateError

    manifest = template_fixture(tmp_path)
    values = json.loads(manifest.read_text())
    for field, value in changes.items():
        if value is None:
            del values[field]
        else:
            values[field] = value
    manifest.write_text(json.dumps(values))

    with pytest.raises(TemplateError, match="Regenerate"):
        NativeTemplate(manifest)


def game_fixture(
    tmp_path: Path, *, actual_ascension: int | None = None, actual_seed: str | None = None
) -> tuple[Path, Path]:
    import platform

    from test_interactive import ready_run
    from test_lifecycle import terminal

    observation = ready_run()
    observation = observation.model_copy(
        update={
            "state": observation.state.model_copy(
                update={
                    "player": observation.state.player.model_copy(
                        update={"definition_id": "CHARACTER.IRONCLAD"}
                    )
                }
            )
        }
    )
    script = """#!/usr/bin/env python3
import http.server, json, os, pathlib, sys
if "--script" in sys.argv:
    override = pathlib.Path(sys.argv[sys.argv.index("--path") + 1], "override.cfg").read_text()
    names = [line.split("=", 1)[1].strip('"') for line in override.splitlines()
             if line.startswith("config/custom_user_dir_name=")]
    name = names[0]
    user_directory = pathlib.Path(os.environ["HOME"], "Library/Application Support", name)
    (user_directory / "logs").mkdir(parents=True)
    (user_directory / "logs/godot.log").write_text("probe startup log")
    print("HARNESS_USER_DATA=" + str(user_directory))
    print("HARNESS_SENTRY_PRELAUNCH_CONFIG_OK")
    print("HARNESS_AUDIO_PRELAUNCH_OK")
    pathlib.Path(sys.argv[sys.argv.index("--path") + 1], "audio/overlay.pck").write_bytes(b"audio")
    sys.exit(0)
initial = json.loads(INITIAL)
ended = json.loads(ENDED)
initial["location"]["game_instance_id"] = str(os.getpid())
initial["stamp"]["game_instance_id"] = str(os.getpid())
ended["location"]["game_instance_id"] = str(os.getpid())
ended["stamp"]["game_instance_id"] = str(os.getpid())
mode = "paused"
state = initial
startup_reads = 0
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        global startup_reads
        busy = startup_reads in (0, 2)
        if self.path == "/status":
            value = {"location": state["location"],
                     "input_readiness": "busy" if busy else state["input_readiness"],
                     "control_intent": mode, "receipt": None, "presentation": None}
        else:
            observation = json.loads(json.dumps(state))
            if busy:
                observation["location"]["node_id"] = "transition-node"
                observation["input_readiness"] = "busy"
                observation["state"]["control"] = "busy"
                observation["state"]["screen"] = "transition"
                observation["state"]["actions"] = []
            value = {"status": "completed", "observation": observation}
            startup_reads += 1
        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(value).encode())
    def do_POST(self):
        global mode, state
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/control":
            assert value["mode"] == "running"
            mode = "running"
            with (start.parent / "control.jsonl").open("a") as control_log:
                control_log.write(json.dumps(value) + "\\n")
            result = {"mode": mode}
        elif self.path in ("/map/present", "/map/restore/verify"):
            result = {"operation_id": value["operation_id"], "status": "rejected",
                      "error": {"code": "action_unavailable",
                                "message": "Presentation is unavailable."}}
        else:
            assert self.path == "/action"
            state = ended
            result = {"operation_id": value["operation_id"],
                      "status": "completed", "boundary": "ready"}
        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(result).encode())
server = http.server.HTTPServer(("127.0.0.1", int(os.environ["STS2AGENT_PORT"])), Handler)
start = pathlib.Path(os.environ["STS2AGENT_START_RUN_FILE"])
recipe = json.loads(start.read_text())
initial["run_rules"]["ascension"] = ACTUAL_ASCENSION
receipt = {"status":"completed", "effect_verified":True,
           "reason_code":None, "seed":ACTUAL_SEED}
pathlib.Path(str(start) + ".result.json").write_text(json.dumps(receipt))
server.serve_forever()
"""
    script = script.replace("INITIAL", repr(observation.to_json())).replace(
        "ENDED", repr(terminal(observation).to_json())
    )
    script = script.replace(
        "ACTUAL_ASCENSION",
        "recipe['ascension']" if actual_ascension is None else repr(actual_ascension),
    ).replace(
        "ACTUAL_SEED",
        "(recipe['seed'] or 'RANDOM').replace('I', '1').replace('O', '0')"
        if actual_seed is None
        else repr(actual_seed),
    )
    executable = tmp_path / "Game.app/Contents/MacOS/Game"
    executable.parent.mkdir(parents=True)
    executable.write_text(script)
    executable.chmod(0o755)
    resources = executable.parent.parent / "Resources"
    resources.mkdir()
    (resources / "Game.pck").write_bytes(b"pack")
    (resources / "release_info.json").write_text('{"version":"test-version"}')

    assembly = resources / f"data_sts2_macos_{platform.machine()}" / "sts2.dll"
    assembly.parent.mkdir()
    assembly.write_bytes(b"assembly")
    mod = executable.parent / "mods/sts2agent"
    mod.mkdir(parents=True)
    (mod / "sts2agent.dll").write_bytes(b"mod")
    (mod / "mod_manifest.json").write_text('{"version":"test-mod"}')
    template = template_fixture(tmp_path)
    values = json.loads(template.read_text())
    values["game_assembly_sha256"] = hashlib.sha256(b"assembly").hexdigest()
    template.write_text(json.dumps(values))
    return executable, template


@pytest.mark.skipif(sys.platform != "darwin", reason="The native launcher targets macOS.")
def test_headless_start_reports_that_an_old_template_must_be_regenerated(tmp_path: Path) -> None:
    import asyncio

    from sts2_harness.headless import HeadlessError, HeadlessOptions, OwnedHeadlessInstance

    game, manifest = game_fixture(tmp_path)
    values = json.loads(manifest.read_text())
    values["runs"] = 0
    del values["bosses_seen"]
    manifest.write_text(json.dumps(values))
    instance = tmp_path / "instance"

    async def start() -> None:
        options = HeadlessOptions(
            game=game, template_manifest=manifest, instance_directory=instance
        )
        async with OwnedHeadlessInstance(options):
            pytest.fail("The old template was accepted.")

    with pytest.raises(HeadlessError, match="Regenerate"):
        asyncio.run(start())
    assert not instance.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="The native launcher targets macOS.")
@pytest.mark.parametrize(
    ("requested_seed", "ascension", "seed", "matches"),
    [
        ("FOOLI", 10, "F00L1", True),
        ("FOOLI", 9, "F00L1", False),
        ("FOOLI", 10, "F00L2", False),
        ("straßei", 10, "STRAßE1", True),
        ("\x1cfoi\x1c", 10, "\x1cF01\x1c", True),
    ],
)
def test_headless_ready_requires_the_requested_ascension_and_canonical_seed(
    tmp_path: Path, requested_seed: str, ascension: int, seed: str, matches: bool
) -> None:
    import asyncio

    from sts2_harness.headless import (
        HeadlessError,
        HeadlessOptions,
        OwnedHeadlessInstance,
        StandardRunRecipe,
    )
    from sts2_harness.journal import StandardCharacter

    executable, template = game_fixture(tmp_path, actual_ascension=ascension, actual_seed=seed)
    options = HeadlessOptions(
        executable,
        template,
        tmp_path / "runs",
        recipe=StandardRunRecipe(
            character=StandardCharacter.IRONCLAD, ascension=10, seed=requested_seed
        ),
    )

    async def launch() -> None:
        async with OwnedHeadlessInstance(options) as instance:
            assert instance.receipt is not None and instance.receipt.seed == seed

    if matches:
        asyncio.run(launch())
    else:
        with pytest.raises(HeadlessError, match="did not match the paused run recipe"):
            asyncio.run(launch())


@pytest.mark.skipif(sys.platform != "darwin", reason="The native launcher targets macOS.")
def test_headless_owns_two_concurrent_children_and_runs_one_session_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    import httpx2 as httpx
    from test_combat import reply
    from test_responses import configuration

    from sts2_harness.config import Configuration, Driver
    from sts2_harness.diagnostics import Diagnostics
    from sts2_harness.headless import HeadlessOptions, StandardRunRecipe, run_headless
    from sts2_harness.journal import Journal, Manifest, StandardCharacter
    from sts2_harness.live_session import live_session
    from sts2_harness.llm.client import Llm

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    executable, template = game_fixture(tmp_path)
    paths: list[Path] = []

    def session(
        manifest: Manifest, archive: Path, diagnostics: Diagnostics
    ) -> AbstractAsyncContextManager[RunSession]:
        from sts2_harness.client import ModClient

        paths.append(archive)
        status = json.loads((archive.parent / "status.json").read_text())
        port = status["mod_port"]

        def provider(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content=reply(
                    ("move", "run_act", '{"steps":[{"kind":"interact","action":"travel"}]}')
                ),
                headers={"Content-Type": "text/event-stream"},
            )

        return live_session(
            ModClient(f"http://127.0.0.1:{port}"),
            manifest,
            archive,
            model=Llm(configuration(tmp_path), transport=httpx.MockTransport(provider)),
            diagnostics=diagnostics,
        )

    async def scenario() -> None:
        outcomes = await asyncio.gather(
            *(
                run_headless(
                    HeadlessOptions(
                        executable,
                        template,
                        tmp_path / "runs",
                        recipe=StandardRunRecipe(
                            character=StandardCharacter.IRONCLAD,
                            ascension=index,
                            seed=f"SEED{index}",
                        ),
                    ),
                    Configuration(Driver.BUILTIN, configuration(tmp_path), minimal=bool(index)),
                    stop_requested=asyncio.Event(),
                    session_factory=session,
                )
                for index in range(2)
            )
        )
        assert all(
            outcome is not None and outcome.reason.value == "terminal" for outcome in outcomes
        )

    asyncio.run(scenario())

    assert len(paths) == 2 and paths[0] != paths[1]
    manifests: list[Manifest] = []
    for archive in paths:
        reader = Journal.open(archive)
        manifests.append(reader.manifest)
        assert reader.gaps == ()
        assert reader.manifest.initial_notes == ""
        assert reader.manifest.headless is not None
        assert reader.manifest.minimal is bool(reader.manifest.headless.requested_ascension)
        assert reader.manifest.headless.initial_control.mode.value == "running"
        opening = json.loads((archive.parent / "initial-observation.json").read_text())
        assert opening["input_readiness"] == "ready"
        bootstrap = [
            json.loads(line)
            for line in (archive.parent / "bootstrap.jsonl").read_text().splitlines()
        ]
        assert bootstrap[0]["reply"]["input_readiness"] == "busy"
        assert bootstrap[1]["reply"]["observation"]["state"]["screen"] == "transition"
        assert [
            attempt["reply"]["observation"]["input_readiness"]
            for attempt in bootstrap
            if attempt["endpoint"] == "state"
        ] == ["busy", "ready", "busy", "ready", "ready"]
        assert len((archive.parent / "control.jsonl").read_text().splitlines()) == 1
        reader.close()
        status = json.loads((archive.parent / "status.json").read_text())
        import configparser

        overrides = configparser.ConfigParser()
        overrides.read(archive.parent / "engine/override.cfg")
        assert overrides["application"]["run/main_scene"] == '"res://harness_audio/game.tscn"'
        assert overrides["Fmod"]["General/auto_initialize"] == "false"
        manager = json.loads(overrides["autoload"]["FmodManager"])
        assert manager == "*" + (archive.parent / "engine/audio/manager.gd").as_posix()
        assert all(
            (archive.parent / f"engine/audio/{name}.gd").is_file()
            for name in ("manager", "audio_proxy", "music_proxy")
        )
        assert status["lifecycle"] == "terminal"
        assert not Path(status["user_data_alias"]).exists()
        assert (archive.parent / "engine/audio/overlay.pck").read_bytes() == b"audio"
        import os

        with pytest.raises(ProcessLookupError):
            os.kill(status["game_process_id"], 0)
    assert {manifest.seed for manifest in manifests} == {"SEED0", "SEED1"}
    assert len({manifest.game_instance_id for manifest in manifests}) == 2
    assert len(list((tmp_path / "runs/templates").iterdir())) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="The native launcher targets macOS.")
def test_explicit_port_conflict_preserves_the_other_listener_and_cleans_alias(
    tmp_path: Path,
) -> None:
    import asyncio
    import socket

    from sts2_harness.headless import HeadlessError, HeadlessOptions, OwnedHeadlessInstance

    game, template = game_fixture(tmp_path)
    directory = tmp_path / "owned"
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]

        async def scenario() -> None:
            with pytest.raises(HeadlessError, match="The requested Mod port is unavailable"):
                async with OwnedHeadlessInstance(
                    HeadlessOptions(game, template, tmp_path / "runs", directory, port)
                ):
                    pytest.fail("An occupied listener must not be adopted.")

        asyncio.run(scenario())

        assert other.fileno() >= 0
    assert not directory.exists()
    assert not (tmp_path / "runs").exists()


def test_shutdown_refuses_changed_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from sts2_harness.headless import HeadlessError, HeadlessOptions, OwnedHeadlessInstance

    profile = tmp_path / "profile"
    other = tmp_path / "other"
    profile.mkdir()
    other.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(other, target_is_directory=True)
    instance = OwnedHeadlessInstance(HeadlessOptions(tmp_path, tmp_path))
    instance.user_directory = profile
    monkeypatch.setattr(instance, "_alias", alias)
    with pytest.raises(HeadlessError, match="alias no longer matches"):
        asyncio.run(instance.aclose())
    assert alias.is_symlink() and alias.readlink() == other
    assert profile.is_dir() and other.is_dir()


@pytest.mark.skipif(sys.platform != "darwin", reason="The native launcher targets macOS.")
def test_headless_writes_default_and_custom_max_fps_and_rejects_nonpositive(
    tmp_path: Path,
) -> None:
    import asyncio
    import configparser

    from sts2_harness.headless import (
        DEFAULT_HEADLESS_INSTANT_MAX_FPS,
        DEFAULT_HEADLESS_MAX_FPS,
        HeadlessError,
        HeadlessOptions,
        OwnedHeadlessInstance,
        PresentationMode,
        StandardRunRecipe,
    )
    from sts2_harness.journal import StandardCharacter

    game, template = game_fixture(tmp_path)
    recipe = StandardRunRecipe(character=StandardCharacter.IRONCLAD)
    assert HeadlessOptions(game, template).presentation is PresentationMode.INSTANT
    assert (
        HeadlessOptions(game, template).effective_max_fps == DEFAULT_HEADLESS_INSTANT_MAX_FPS == 60
    )
    assert (
        HeadlessOptions(game, template, presentation=PresentationMode.NORMAL).effective_max_fps
        == DEFAULT_HEADLESS_MAX_FPS
        == 30
    )

    def read_override_max_fps(instance_dir: Path) -> str | None:
        parser = configparser.ConfigParser()
        parser.read(instance_dir / "engine/override.cfg", encoding="utf-8")
        return parser.get("application", "run/max_fps", fallback=None)

    async def scenario() -> None:
        default_dir = tmp_path / "default-fps"
        async with OwnedHeadlessInstance(
            HeadlessOptions(game, template, tmp_path / "runs", default_dir, recipe=recipe)
        ) as inst:
            assert read_override_max_fps(default_dir) == "60"
            assert inst.environment.get("STS2AGENT_PRESENTATION") == "instant"

        normal_dir = tmp_path / "normal-fps"
        async with OwnedHeadlessInstance(
            HeadlessOptions(
                game,
                template,
                tmp_path / "runs",
                normal_dir,
                recipe=recipe,
                presentation=PresentationMode.NORMAL,
            )
        ) as normal_inst:
            assert read_override_max_fps(normal_dir) == "30"
            assert "STS2AGENT_PRESENTATION" not in normal_inst.environment

        custom_dir = tmp_path / "custom-fps"
        async with OwnedHeadlessInstance(
            HeadlessOptions(
                game, template, tmp_path / "runs", custom_dir, recipe=recipe, max_fps=45
            )
        ):
            assert read_override_max_fps(custom_dir) == "45"

        replay_dir = tmp_path / "replay-fps"
        async with OwnedHeadlessInstance(
            HeadlessOptions(game, template, tmp_path / "runs", replay_dir, recipe=recipe),
            development_replay=True,
        ):
            assert read_override_max_fps(replay_dir) is None

        for bad_fps in (0, -1):
            bad_dir = tmp_path / f"bad-fps-{bad_fps}"
            with pytest.raises(HeadlessError, match="FPS limit must be positive"):
                async with OwnedHeadlessInstance(
                    HeadlessOptions(
                        game,
                        template,
                        tmp_path / "runs",
                        bad_dir,
                        recipe=recipe,
                        max_fps=bad_fps,
                    )
                ):
                    pytest.fail("Non-positive max_fps must be rejected.")
            assert not bad_dir.exists()

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform != "darwin", reason="The native launcher targets macOS.")
def test_headless_caches_audio_overlay_and_skips_repeat_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from sts2_harness.headless import HeadlessOptions, OwnedHeadlessInstance, StandardRunRecipe
    from sts2_harness.journal import StandardCharacter

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    executable, template = game_fixture(tmp_path)
    recipe = StandardRunRecipe(character=StandardCharacter.IRONCLAD)

    async def scenario() -> None:
        first_dir = tmp_path / "first"
        async with OwnedHeadlessInstance(
            HeadlessOptions(executable, template, tmp_path / "runs", first_dir, recipe=recipe)
        ):
            assert (first_dir / "probe-user-data/logs/godot.log").read_text() == "probe startup log"
            assert (first_dir / "engine/audio/overlay.pck").read_bytes() == b"audio"

        second_dir = tmp_path / "second"
        async with OwnedHeadlessInstance(
            HeadlessOptions(executable, template, tmp_path / "runs", second_dir, recipe=recipe)
        ):
            assert not (second_dir / "probe-user-data").exists()
            assert (second_dir / "engine/audio/overlay.pck").read_bytes() == b"audio"

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform != "darwin", reason="The native launcher targets macOS.")
def test_headless_external_ready_metadata_cleanup_and_single_failed_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import os

    from sts2_harness.config import Configuration, Driver
    from sts2_harness.headless import (
        HeadlessError,
        HeadlessOptions,
        StandardRunRecipe,
        run_headless,
    )
    from sts2_harness.journal import StandardCharacter

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    executable, template = game_fixture(tmp_path)
    recipe = StandardRunRecipe(character=StandardCharacter.IRONCLAD, ascension=1, seed="EXT1")

    async def scenario() -> None:
        # 1. Clean stop: external-ready.json has backend_pid/game_pid/run_id and is unlinked after.
        clean_dir = tmp_path / "ext-clean"
        stop = asyncio.Event()
        ready_path = clean_dir / "external-ready.json"
        observed_ready: dict[str, object] = {}

        async def wait_and_stop() -> None:
            for _ in range(300):
                if ready_path.exists():
                    observed_ready.update(json.loads(ready_path.read_text(encoding="utf-8")))
                    stop.set()
                    return
                await asyncio.sleep(0.05)
            pytest.fail("external-ready.json was not written.")

        stopper = asyncio.create_task(wait_and_stop())
        try:
            result = await run_headless(
                HeadlessOptions(executable, template, tmp_path / "runs", clean_dir, recipe=recipe),
                Configuration(Driver.EXTERNAL, None),
                stop_requested=stop,
                tool_port=0,
            )
            await stopper
        finally:
            if not stopper.done():
                stopper.cancel()

        assert result is None
        assert observed_ready["backend_pid"] == os.getpid()
        assert isinstance(observed_ready["game_pid"], int) and observed_ready["game_pid"] > 0
        assert isinstance(observed_ready["run_id"], str) and observed_ready["run_id"]
        assert isinstance(observed_ready["tool_port"], int) and observed_ready["tool_port"] > 0
        assert not ready_path.exists()

        # 2. Unexpected child exit: emits Lifecycle.FAILED once and unlinks external-ready.json.
        crash_dir = tmp_path / "ext-crash"
        stop2 = asyncio.Event()
        crash_ready = crash_dir / "external-ready.json"

        async def kill_child_when_ready() -> None:
            for _ in range(300):
                if crash_ready.exists():
                    info = json.loads(crash_ready.read_text(encoding="utf-8"))
                    os.kill(int(info["game_pid"]), 9)
                    return
                await asyncio.sleep(0.05)
            pytest.fail("external-ready.json was not written before crash test.")

        killer = asyncio.create_task(kill_child_when_ready())
        try:
            with pytest.raises(HeadlessError, match="exited before the external session stopped"):
                await run_headless(
                    HeadlessOptions(
                        executable, template, tmp_path / "runs", crash_dir, recipe=recipe
                    ),
                    Configuration(Driver.EXTERNAL, None),
                    stop_requested=stop2,
                    tool_port=0,
                )
            await killer
        finally:
            if not killer.done():
                killer.cancel()

        assert not crash_ready.exists()
        events = [
            json.loads(line)
            for line in (crash_dir / "diagnostics.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        failed_events = [
            ev
            for ev in events
            if ev.get("event") == "lifecycle_changed" and ev.get("result") == "failed"
        ]
        assert len(failed_events) == 1

    asyncio.run(scenario())


def test_reap_child_signals_process_group_and_falls_back_on_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import os
    import signal

    from sts2_harness.headless import HeadlessOptions, OwnedHeadlessInstance

    class FakeProcess:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.returncode: int | None = None
            self.terminated = False
            self.killed = False
            self._done = asyncio.Event()

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = -15
            self._done.set()

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9
            self._done.set()

        async def wait(self) -> int:
            await self._done.wait()
            assert self.returncode is not None
            return self.returncode

    async def scenario() -> None:
        # 1. Uses os.killpg(pid, SIGTERM) when available.
        proc1 = FakeProcess(424242)
        sent: list[tuple[int, int]] = []

        def fake_killpg_ok(pgid: int, sig: int) -> None:
            if sig == 0:
                if proc1.returncode is not None:
                    raise ProcessLookupError()
                return
            sent.append((pgid, sig))
            proc1.returncode = -sig
            proc1._done.set()  # pyright: ignore[reportPrivateUsage]

        monkeypatch.setattr(os, "killpg", fake_killpg_ok)
        inst1 = OwnedHeadlessInstance(HeadlessOptions(tmp_path, tmp_path))
        inst1.process = proc1  # type: ignore[assignment]
        await inst1._reap_child()  # pyright: ignore[reportPrivateUsage]
        assert sent == [(424242, signal.SIGTERM)]
        assert not proc1.terminated

        # 2. Falls back to process.terminate() when os.killpg raises OSError.
        proc2 = FakeProcess(434343)

        def fake_killpg_fail(pgid: int, sig: int) -> None:
            raise PermissionError("not permitted")

        monkeypatch.setattr(os, "killpg", fake_killpg_fail)
        inst2 = OwnedHeadlessInstance(HeadlessOptions(tmp_path, tmp_path))
        inst2.process = proc2  # type: ignore[assignment]
        await inst2._reap_child()  # pyright: ignore[reportPrivateUsage]
        assert proc2.terminated

    asyncio.run(scenario())


def test_ready_terminates_lsof_subprocess_on_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from sts2_harness.game import SessionStopped
    from sts2_harness.headless import HeadlessOptions, OwnedHeadlessInstance

    class FakeLsof:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.terminated = False
            self.waited = False
            self.started = asyncio.Event()
            self._done = asyncio.Event()

        async def communicate(self) -> tuple[bytes, bytes]:
            self.started.set()
            await self._done.wait()
            return b"", b""

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = -15
            self._done.set()

        def kill(self) -> None:
            self.returncode = -9
            self._done.set()

        async def wait(self) -> int:
            self.waited = True
            await self._done.wait()
            assert self.returncode is not None
            return self.returncode

    class AliveGame:
        pid = 99999
        returncode: int | None = None

    async def scenario() -> None:
        stop = asyncio.Event()
        fake_lsof = FakeLsof()

        async def fake_exec(*args: object, **kwargs: object) -> FakeLsof:
            del args, kwargs
            return fake_lsof

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        inst = OwnedHeadlessInstance(HeadlessOptions(tmp_path, tmp_path), stop_requested=stop)
        inst.port = 17877
        inst.process = AliveGame()  # type: ignore[assignment]

        task = asyncio.create_task(inst._ready(tmp_path / "start.json"))  # pyright: ignore[reportPrivateUsage]
        await asyncio.wait_for(fake_lsof.started.wait(), timeout=2)
        stop.set()
        with pytest.raises(SessionStopped):
            await task
        assert fake_lsof.terminated
        assert fake_lsof.waited

    asyncio.run(scenario())


def test_reap_child_escalates_sigkill_for_descendant_after_leader_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import os
    import sys

    from sts2_harness import headless as headless_mod
    from sts2_harness.child_output import BoundedChildOutput, ChildStream
    from sts2_harness.headless import HeadlessOptions, OwnedHeadlessInstance

    monkeypatch.setattr(headless_mod, "_TERMINATE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(headless_mod, "_CLEANUP_TIMEOUT_SECONDS", 2.0)

    pid_file = tmp_path / "grandchild.pid"
    leader_script = (
        "import pathlib, signal, subprocess, sys\n"
        "child_code = (\n"
        "    'import signal, time; '\n"
        "    'signal.signal(signal.SIGTERM, signal.SIG_IGN); '\n"
        "    'time.sleep(60)'\n"
        ")\n"
        "proc = subprocess.Popen([sys.executable, '-c', child_code])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(proc.pid), encoding='utf-8')\n"
        "sys.stdout.write('leader-done\\n')\n"
        "sys.stdout.flush()\n"
    )

    async def scenario() -> None:
        inst = OwnedHeadlessInstance(HeadlessOptions(tmp_path, tmp_path))
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            leader_script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        assert process.stdout is not None and process.stderr is not None
        out_sink = BoundedChildOutput(tmp_path, ChildStream.STDOUT)
        err_sink = BoundedChildOutput(tmp_path, ChildStream.STDERR)
        inst.process = process
        inst._outputs = (out_sink, err_sink)  # pyright: ignore[reportPrivateUsage]
        inst._drains = (  # pyright: ignore[reportPrivateUsage]
            asyncio.create_task(out_sink.drain(process.stdout)),
            asyncio.create_task(err_sink.drain(process.stderr)),
        )
        try:
            # Wait until the leader itself has exited (returncode set) while the SIGTERM-ignoring
            # grandchild still holds stdout/stderr open (so asyncio's process.wait() stays blocked).
            for _ in range(200):
                if process.returncode is not None and pid_file.exists():
                    break
                await asyncio.sleep(0.02)
            assert process.returncode == 0
            grandchild_pid = int(pid_file.read_text(encoding="utf-8"))
            os.kill(grandchild_pid, 0)

            await asyncio.wait_for(inst._reap_child(), timeout=5)  # pyright: ignore[reportPrivateUsage]
            assert inst.process is None
            with pytest.raises(ProcessLookupError):
                os.kill(grandchild_pid, 0)
        finally:
            out_sink.close()
            err_sink.close()

    asyncio.run(scenario())


def test_serve_external_stops_on_terminal_and_bounds_stalled_http_shutdown(
    tmp_path: Path,
) -> None:
    import asyncio
    import json

    import httpx2 as httpx
    from test_interactive import ready_run

    from sts2_harness.client import ModClient
    from sts2_harness.client import models as native
    from sts2_harness.diagnostics import Diagnostics
    from sts2_harness.external_http import serve_external
    from sts2_harness.game import RunEnded, RunEndReason

    def terminal_observation() -> native.Observation:
        base = ready_run()
        assert isinstance(base.state, native.RunState)
        return base.model_copy(
            update={
                "location": base.location.model_copy(update={"owner": None}),
                "input_readiness": native.InputReadiness.TERMINAL,
                "state": native.TerminalState(
                    phase=native.Phase.TERMINAL,
                    control=native.StateControl.UNAVAILABLE,
                    progress=base.state.progress,
                    player=native.Player(
                        name=base.state.player.name,
                        definition_id=base.state.player.definition_id,
                        hp=base.state.player.hp,
                        max_hp=base.state.player.max_hp,
                        gold=base.state.player.gold,
                        potion_slot_count=base.state.player.potion_slot_count,
                        empty_potion_slot_count=base.state.player.empty_potion_slot_count,
                    ),
                    relics=base.state.relics,
                    potions=base.state.potions,
                    actions=(),
                    selection=None,
                    screen=native.TerminalScreen.RUN_COMPLETE,
                    result=native.TerminalResult.VICTORY,
                    deck=base.state.deck,
                ),
            }
        )

    class TerminalMod:
        def __init__(self, start_terminal: bool = False) -> None:
            self.observation = terminal_observation() if start_terminal else ready_run()
            self.control = native.ControlIntent.RUNNING
            self.action_entered: asyncio.Event | None = None
            self.action_release: asyncio.Event | None = None

        async def respond(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/status":
                return httpx.Response(
                    200,
                    content=native.Status(
                        presentation=None,
                        location=self.observation.location,
                        control_intent=self.control,
                        input_readiness=self.observation.input_readiness,
                        receipt=None,
                    ).to_json(),
                )
            if request.url.path == "/action":
                step = native.StepRequest.model_validate_json(request.content)
                if self.action_entered is not None and self.action_release is not None:
                    self.action_entered.set()
                    await self.action_release.wait()
                self.observation = terminal_observation()
                return httpx.Response(
                    200,
                    json={
                        "operation_id": step.operation_id,
                        "status": "completed",
                        "boundary": "terminal",
                    },
                )
            assert request.url.path == "/state"
            return httpx.Response(
                200,
                content=native.StateCompleted(
                    status=native.ResultStatus.COMPLETED, observation=self.observation
                ).to_json(),
            )

        def client(self) -> ModClient:
            return ModClient("http://mod", transport=httpx.MockTransport(self.respond))

    async def scenario() -> None:
        # 1. Terminal action delivers terminal response to HTTP caller, then shuts down cleanly.
        mod1 = TerminalMod(start_terminal=False)
        diag1 = Diagnostics(None, directory=tmp_path / "term-act")
        stop1 = asyncio.Event()
        port1_ready: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        server1 = asyncio.create_task(
            serve_external(
                mod1.client(),
                tool_port=0,
                diagnostics=diag1,
                stop_requested=stop1,
                auto_pause=False,
                stop_on_terminal=True,
                on_listening=port1_ready.set_result,
                graceful_shutdown_timeout=1,
            )
        )
        try:
            port1 = await asyncio.wait_for(port1_ready, timeout=5)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port1}") as http:
                await http.post("/tools/run_inspect", json={"area": "state"})
                act_reply = await http.post(
                    "/tools/run_act",
                    json={"steps": [{"kind": "interact", "action": "travel"}]},
                )
                assert act_reply.status_code == 200
                body = json.loads(act_reply.content)
                assert body["outcome"] == {"status": "completed", "completed_steps": 1}
                assert body["state"]["phase"] == "terminal"
            ended1 = await asyncio.wait_for(server1, timeout=5)
            assert isinstance(ended1, RunEnded)
            assert ended1.reason is RunEndReason.TERMINAL
            assert ended1.observation is not None
            assert ended1.observation.state.phase is native.Phase.TERMINAL
        finally:
            stop1.set()
            if not server1.done():
                await asyncio.wait_for(server1, timeout=5)
            diag1.close()

        # 2. Idle terminal detection shuts down cleanly without any HTTP request.
        mod2 = TerminalMod(start_terminal=True)
        diag2 = Diagnostics(None, directory=tmp_path / "term-idle")
        stop2 = asyncio.Event()
        ended2 = await asyncio.wait_for(
            serve_external(
                mod2.client(),
                tool_port=0,
                diagnostics=diag2,
                stop_requested=stop2,
                auto_pause=False,
                stop_on_terminal=True,
                graceful_shutdown_timeout=1,
            ),
            timeout=5,
        )
        diag2.close()
        assert isinstance(ended2, RunEnded)
        assert ended2.reason is RunEndReason.TERMINAL

        # 3. Stalled HTTP request body does not hang shutdown beyond graceful_shutdown_timeout.
        mod3 = TerminalMod(start_terminal=False)
        diag3 = Diagnostics(None, directory=tmp_path / "stalled")
        stop3 = asyncio.Event()
        port3_ready: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        server3 = asyncio.create_task(
            serve_external(
                mod3.client(),
                tool_port=0,
                diagnostics=diag3,
                stop_requested=stop3,
                auto_pause=False,
                stop_on_terminal=True,
                on_listening=port3_ready.set_result,
                graceful_shutdown_timeout=1,
            )
        )
        writer: asyncio.StreamWriter | None = None
        try:
            port3 = await asyncio.wait_for(port3_ready, timeout=5)
            _, writer = await asyncio.open_connection("127.0.0.1", port3)
            writer.write(
                b"POST /tools/run_inspect HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Length: 100\r\n"
                b"\r\n"
            )
            await writer.drain()
            await asyncio.sleep(0.05)
            stop3.set()
            ended3 = await asyncio.wait_for(server3, timeout=4)
            assert ended3 is None
        finally:
            if writer is not None:
                writer.close()
                await writer.wait_closed()
            stop3.set()
            if not server3.done():
                await asyncio.wait_for(server3, timeout=5)
            diag3.close()

        # 4. Client disconnect during accepted terminal action still settles and shuts down.
        mod4 = TerminalMod(start_terminal=False)
        mod4.action_entered = asyncio.Event()
        mod4.action_release = asyncio.Event()
        diag4 = Diagnostics(None, directory=tmp_path / "term-disconnect")
        stop4 = asyncio.Event()
        port4_ready: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        server4 = asyncio.create_task(
            serve_external(
                mod4.client(),
                tool_port=0,
                diagnostics=diag4,
                stop_requested=stop4,
                auto_pause=False,
                stop_on_terminal=True,
                on_listening=port4_ready.set_result,
                graceful_shutdown_timeout=1,
            )
        )
        try:
            port4 = await asyncio.wait_for(port4_ready, timeout=5)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port4}") as http:
                await http.post("/tools/run_inspect", json={"area": "state"})
                inflight = asyncio.create_task(
                    http.post(
                        "/tools/run_act",
                        json={"steps": [{"kind": "interact", "action": "travel"}]},
                    )
                )
                await asyncio.wait_for(mod4.action_entered.wait(), timeout=5)
                inflight.cancel()
                await asyncio.gather(inflight, return_exceptions=True)
            mod4.action_release.set()
            ended4 = await asyncio.wait_for(server4, timeout=5)
            assert isinstance(ended4, RunEnded)
            assert ended4.reason is RunEndReason.TERMINAL
            assert ended4.observation is not None
            assert ended4.observation.state.phase is native.Phase.TERMINAL
        finally:
            mod4.action_release.set()
            stop4.set()
            if not server4.done():
                await asyncio.wait_for(server4, timeout=5)
            diag4.close()

    asyncio.run(scenario())
