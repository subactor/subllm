from __future__ import annotations

import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

from subllm import cli, cli_parser

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_main_version_flags_exit_cleanly_without_policy_bus(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    def _fail_policy_bus() -> object:
        raise AssertionError("PolicyBus must not be initialized for version introspection")

    monkeypatch.setattr(cli, "PolicyBus", _fail_policy_bus)
    with pytest.raises(SystemExit) as exc:
        cli.main([flag])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"subllm {cli_parser._resolve_version()}\n"


def test_resolve_version_falls_back_to_pyproject(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_missing(_name: str) -> str:
        raise metadata.PackageNotFoundError

    monkeypatch.setattr(metadata, "version", _raise_missing)
    version = cli_parser._resolve_version()
    assert version
    assert version != "0.0.0"


def test_cli_module_version_subprocess_exits_zero() -> None:
    env = {**os.environ, "PYTHONPATH": str(_SRC_DIR)}
    completed = subprocess.run(
        [sys.executable, "-m", "subllm.cli", "--version"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stdout.startswith("subllm ")


@pytest.mark.parametrize(
    ("argv", "expected_command"),
    [
        (["check"], "check"),
        (["list"], "list"),
        (["providers"], "providers"),
        (["applications"], "applications"),
        (["resolve", "app", "fn"], "resolve"),
    ],
)
def test_existing_subcommands_still_parse(argv: list[str], expected_command: str) -> None:
    parsed = cli_parser._parser().parse_args(argv)
    assert parsed.command == expected_command
