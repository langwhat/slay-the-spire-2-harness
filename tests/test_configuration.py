import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from sts2_harness.cli import main as cli_main
from sts2_harness.config import Driver, load_configuration


@dataclass(frozen=True)
class CliResult:
    returncode: int
    stdout: str
    stderr: str


def run_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    *arguments: str,
    environment: dict[str, str] | None = None,
) -> CliResult:
    for key in list(os.environ):
        if key.startswith(("STS2_", "LLM_")):
            monkeypatch.delenv(key, raising=False)
    for key, value in (environment or {}).items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(tmp_path)
    capsys.readouterr()
    code = cli_main(list(arguments))
    captured = capsys.readouterr()
    return CliResult(code, captured.out, captured.err)


def test_precedence_and_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    defaults = tmp_path / ".env"
    defaults.write_text("LLM_MODEL=local\nLLM_API_KEY=local-key\nLLM_REQUEST_TIMEOUT_S=50\n")
    environment = {"LLM_REQUEST_TIMEOUT_S": "60"}
    config = load_configuration(defaults, environment, {"LLM_EXTRA_RETRIES": "3"})
    defaults.write_text("STS2_DRIVER=external\n")
    environment["LLM_REQUEST_TIMEOUT_S"] = "90"
    assert config.driver is Driver.BUILTIN
    assert config.minimal is True
    assert config.model is not None
    assert config.model.model == "local"
    assert config.model.authentication.secret == "local-key"
    assert config.model.timeout_seconds == 60
    assert config.model.extra_retries == 3
    result = run_cli(
        monkeypatch,
        capsys,
        tmp_path,
        "check-config",
        "--set",
        "STS2_DRIVER=builtin",
        "--set",
        "LLM_MODEL=override",
        "--set",
        "LLM_AUTH=none",
        "--set",
        "LLM_REQUEST_TIMEOUT_S=70",
        environment=environment,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[1])["timeout_seconds"] == 70


def test_external_and_minimal_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ext = run_cli(monkeypatch, capsys, tmp_path, "check-config", "--set", "STS2_DRIVER=external")
    assert ext.returncode == 0
    assert json.loads(ext.stdout) == {
        "driver": "external",
        "model_configured": False,
        "minimal": False,
        "shadow_ahead": False,
    }
    defaults = tmp_path / ".env"
    defaults.write_text("STS2_MINIMAL=false\nLLM_MODEL=fake\nLLM_AUTH=none\n")
    assert not load_configuration(defaults, {}, {}).minimal
    assert load_configuration(defaults, {"STS2_MINIMAL": "true"}, {}).minimal
    assert not load_configuration(
        defaults, {"STS2_MINIMAL": "true"}, {"STS2_MINIMAL": "false"}
    ).minimal
    forced = run_cli(
        monkeypatch,
        capsys,
        tmp_path,
        "start",
        "--minimal",
        "--set",
        "STS2_DRIVER=external",
    )
    assert forced.returncode == 2
    assert "Minimal mode requires builtin driving." in forced.stderr


@pytest.mark.parametrize("setting", ["LLM_PROTOCOL=SECRET", "LLM_HEADERS=SECRET"])
def test_invalid_configuration_is_safe(
    tmp_path: Path,
    setting: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = run_cli(
        monkeypatch,
        capsys,
        tmp_path,
        "check-config",
        "--set",
        setting,
        environment={
            "LLM_MODEL": "model",
            "LLM_API_KEY": "key",
            "LLM_AUTH": "api-key",
        },
    )
    assert result.returncode == 2
    assert "Configuration error:" in result.stderr
    assert "SECRET" not in result.stdout + result.stderr


def test_headless_and_removed_role_effort_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = run_cli(
        monkeypatch,
        capsys,
        tmp_path,
        "headless",
        "--set",
        "LLM_MODEL=local",
        "--set",
        "LLM_AUTH=none",
    )
    assert missing.returncode == 2
    assert "Headless startup requires --game and --template." in missing.stderr
    assert not (tmp_path / "runs").exists()
    removed = run_cli(
        monkeypatch,
        capsys,
        tmp_path,
        "check-config",
        "--set",
        "LLM_PROTOCOL=messages",
        "--set",
        "LLM_MODEL=model",
        "--set",
        "LLM_AUTH=none",
        "--set",
        "LLM_REASONING_EFFORT_RUN=high",
    )
    assert removed.returncode == 2
    assert "Unknown" in removed.stderr
