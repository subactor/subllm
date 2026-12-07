from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from importlib import metadata
from pathlib import Path

import pytest

from subllm import cli, cli_parser, client, gateway, gateway_stdio, proxy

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


@pytest.mark.parametrize(
    ("entrypoint", "expected_prog"),
    [
        (client.code_edit_main, "subllm-code-edit"),
        (client.completion_main, "subllm-complete"),
        (gateway.main, "subllm-gateway"),
        (gateway_stdio.main, "subllm-mcp-proxy"),
        (lambda argv: proxy.serve_proxy(argv=argv), "subllm-proxy"),
    ],
)
@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_remaining_entrypoints_version_flags_exit_cleanly(
    capsys: pytest.CaptureFixture[str],
    entrypoint: Callable[[Sequence[str] | None], object],
    expected_prog: str,
    flag: str,
) -> None:
    with pytest.raises(SystemExit) as exc:
        entrypoint([flag])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"{expected_prog} {cli_parser._resolve_version()}\n"


def test_serve_proxy_direct_call_bypasses_cli_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int, str, bool]] = []

    class _DummyServer:
        def serve_forever(self) -> None:
            calls[-1] = (*calls[-1][:3], True)

        def server_close(self) -> None:
            pass

    def _fake_make_proxy_server(host: str, port: int, ollama_upstream: str) -> _DummyServer:
        calls.append((host, port, ollama_upstream, False))
        return _DummyServer()

    monkeypatch.setattr(proxy, "make_proxy_server", _fake_make_proxy_server)
    proxy.serve_proxy(host="127.0.0.1", port=11435, ollama_upstream="http://127.0.0.1:11434")
    assert calls == [("127.0.0.1", 11435, "http://127.0.0.1:11434", True)]
