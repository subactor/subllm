"""Multi-account rotation and cooldown tests for subscription CLI transports."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from subllm import agy_cli, claude_cli, cli_accounts, client_routes, codex_cli, cursor_cli
from subllm.errors import CompletionError
from subllm.types import ResolvedRoute

MESSAGES = [{"role": "user", "content": "hello"}]


@pytest.fixture(autouse=True)
def _clean_cooldowns(monkeypatch):
    cli_accounts.reset_account_cooldowns()
    monkeypatch.delenv(cli_accounts.HOMES_DIR_ENV, raising=False)
    monkeypatch.delenv(cli_accounts.ACCOUNTS_ENV, raising=False)
    monkeypatch.delenv(cli_accounts.COOLDOWN_SECONDS_ENV, raising=False)
    monkeypatch.delenv(claude_cli.CONFIG_DIR_ENV, raising=False)
    yield
    cli_accounts.reset_account_cooldowns()


def _make_hub(tmp_path: Path) -> Path:
    hub = tmp_path / "hub-homes"
    hub.mkdir()
    for acc, subdirs in {
        "anna": (".config",),
        "prototypowanie": (".gemini", ".claude", ".codex", ".cursor"),
        "sapletta": (".gemini", ".claude2", ".codex"),
        "test": (".config/antigravity",),
    }.items():
        acc_dir = hub / acc
        acc_dir.mkdir()
        for rel in subdirs:
            (acc_dir / rel).mkdir(parents=True)
    return hub


def _install_fake_clis(tmp_path: Path, monkeypatch) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("UNRELATED_SECRET_TOKEN", "must-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")

    common_guard = (
        "import json, os\n"
        "leaked = sorted(k for k in os.environ if 'SECRET' in k or 'API_KEY' in k)\n"
        "assert not leaked, leaked\n"
    )
    scripts = {
        "agy": (
            common_guard
            + "print(json.dumps({'status': 'SUCCESS', 'response': os.environ['HOME'] + '|' "
            "+ os.environ.get('XDG_CONFIG_HOME', ''), 'usage': {'input_tokens': 1, 'output_tokens': 1}}))"
        ),
        "claude": (
            common_guard
            + "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
            "'result': os.environ['HOME'] + '|' + os.environ.get('CLAUDE_CONFIG_DIR', ''), "
            "'usage': {'input_tokens': 1, 'output_tokens': 1}}))"
        ),
        "codex": (
            "import json, os, sys\n"
            "leaked = sorted(k for k in os.environ if 'SECRET' in k or 'API_KEY' in k)\n"
            "assert not leaked, leaked\n"
            "out = sys.argv[sys.argv.index('--output-last-message') + 1]\n"
            "with open(out, 'w') as fh:\n"
            "    fh.write(os.environ['HOME'] + '|' + os.environ.get('CODEX_HOME', ''))\n"
            "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}}))"
        ),
        "cursor-agent": (
            common_guard
            + "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
            "'result': os.environ['HOME'] + '|' + os.environ.get('XDG_DATA_HOME', ''), "
            "'usage': {'input_tokens': 1, 'output_tokens': 1}}))"
        ),
    }
    for name, body in scripts.items():
        exe = bindir / name
        exe.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
        exe.chmod(0o700)
    return bindir


def test_unconfigured_default_keeps_single_slot_and_none_health():
    slots = cli_accounts.resolve_account_slots("claude-cli", environ={})
    assert len(slots) == 1
    assert slots[0].slot_id == "default"
    assert slots[0].extra_env == {}
    assert cli_accounts.account_hub_status(environ={}) is None


def test_auto_discovery_includes_default_and_skips_missing_transport_subdirs(tmp_path):
    hub = _make_hub(tmp_path)
    env = {cli_accounts.HOMES_DIR_ENV: str(hub)}

    agy_slots = [s.slot_id for s in cli_accounts.resolve_account_slots("agy-cli", environ=env)]
    claude_slots = [s.slot_id for s in cli_accounts.resolve_account_slots("claude-cli", environ=env)]
    codex_slots = [s.slot_id for s in cli_accounts.resolve_account_slots("codex-cli", environ=env)]
    cursor_slots = [s.slot_id for s in cli_accounts.resolve_account_slots("cursor-cli", environ=env)]

    assert agy_slots == ["default", "prototypowanie", "sapletta", "test"]
    assert claude_slots == ["default", "prototypowanie", "sapletta"]
    assert codex_slots == ["default", "prototypowanie", "sapletta"]
    assert cursor_slots == ["default", "prototypowanie"]


def test_explicit_account_order_and_validation_fail_closed(tmp_path):
    hub = _make_hub(tmp_path)
    env = {
        cli_accounts.HOMES_DIR_ENV: str(hub),
        cli_accounts.ACCOUNTS_ENV: "sapletta, default, prototypowanie",
    }
    slots = cli_accounts.resolve_account_slots("claude-cli", environ=env)
    assert [s.slot_id for s in slots] == ["sapletta", "default", "prototypowanie"]
    assert slots[0].extra_env["CLAUDE_CONFIG_DIR"] == str(hub / "sapletta" / ".claude2")
    assert slots[1].extra_env == {}
    assert slots[2].extra_env["CLAUDE_CONFIG_DIR"] == str(hub / "prototypowanie" / ".claude")

    bad_configs = [
        {cli_accounts.HOMES_DIR_ENV: "relative/homes"},
        {cli_accounts.HOMES_DIR_ENV: str(tmp_path / "missing-hub")},
        {cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "prototypowanie,prototypowanie"},
        {cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "prototypowanie,"},
        {cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "../escape"},
        {cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "nonexistent"},
        {cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "sapletta"},  # cursor-cli only
    ]
    for cfg in bad_configs[:-1]:
        with pytest.raises(CompletionError) as exc:
            cli_accounts.resolve_account_slots("agy-cli", environ=cfg)
        assert exc.value.diagnostic_code == cli_accounts.CONFIG_ERROR_CODE

    with pytest.raises(CompletionError) as cursor_exc:
        cli_accounts.resolve_account_slots("cursor-cli", environ=bad_configs[-1])
    assert cursor_exc.value.diagnostic_code == cli_accounts.CONFIG_ERROR_CODE

    for bad_cd in ("0", "-5", "nan", "inf", "abc"):
        with pytest.raises(CompletionError) as cd_exc:
            cli_accounts.cooldown_seconds(environ={cli_accounts.COOLDOWN_SECONDS_ENV: bad_cd})
        assert cd_exc.value.diagnostic_code == cli_accounts.CONFIG_ERROR_CODE


def test_cli_transports_isolate_hub_env_and_keep_default_claude_dir(tmp_path, monkeypatch):
    hub = _make_hub(tmp_path)
    _install_fake_clis(tmp_path, monkeypatch)

    default_claude = tmp_path / "default-claude2"
    default_claude.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(claude_cli.CONFIG_DIR_ENV, str(default_claude))

    agy_slots = cli_accounts.resolve_account_slots(
        "agy-cli", environ={cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "prototypowanie"},
    )
    ans_agy, _ = agy_cli.invoke("gemini-4-hydrogen-medium", MESSAGES, 5, None, account_env=agy_slots[0].extra_env)
    assert ans_agy == f"{hub / 'prototypowanie'}|{hub / 'prototypowanie' / '.config'}"

    ans_claude_def, _ = claude_cli.invoke("claude-sonnet-5", MESSAGES, 5, None)
    assert ans_claude_def == f"{tmp_path}|{default_claude}"

    claude_slots = cli_accounts.resolve_account_slots(
        "claude-cli", environ={cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "prototypowanie"},
    )
    ans_claude_hub, _ = claude_cli.invoke("claude-sonnet-5", MESSAGES, 5, None, account_env=claude_slots[0].extra_env)
    assert ans_claude_hub == f"{hub / 'prototypowanie'}|{hub / 'prototypowanie' / '.claude'}"

    codex_slots = cli_accounts.resolve_account_slots(
        "codex-cli", environ={cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "sapletta"},
    )
    ans_codex, _ = codex_cli.invoke("gpt-5", MESSAGES, 5, None, account_env=codex_slots[0].extra_env)
    assert ans_codex == f"{hub / 'sapletta'}|{hub / 'sapletta' / '.codex'}"

    cursor_slots = cli_accounts.resolve_account_slots(
        "cursor-cli", environ={cli_accounts.HOMES_DIR_ENV: str(hub), cli_accounts.ACCOUNTS_ENV: "prototypowanie"},
    )
    ans_cursor, _ = cursor_cli.invoke("auto", MESSAGES, 5, None, account_env=cursor_slots[0].extra_env)
    assert ans_cursor == f"{hub / 'prototypowanie'}|{hub / 'prototypowanie' / '.local' / 'share'}"


def test_rotation_cooldown_and_recovery_probe(tmp_path):
    hub = _make_hub(tmp_path)
    env = {
        cli_accounts.HOMES_DIR_ENV: str(hub),
        cli_accounts.ACCOUNTS_ENV: "default,prototypowanie,sapletta",
        cli_accounts.COOLDOWN_SECONDS_ENV: "120",
    }
    now = [1000.0]
    calls: list[str] = []

    def call_slot(timeout_s: float, acc_env):
        slot = "default" if not acc_env else Path(acc_env["HOME"]).name
        calls.append(slot)
        if slot == "default":
            raise CompletionError("quota exceeded", diagnostic_code="SUBLLM-AGY-HTTP-429")
        return f"ok:{slot}:{int(timeout_s)}", {"input_tokens": 1, "output_tokens": 1}

    content, _ = cli_accounts.invoke_with_account_rotation(
        "agy-cli", call_slot, timeout_seconds=30.0, environ=env, now_fn=lambda: now[0],
    )
    assert content.startswith("ok:prototypowanie:")
    assert calls == ["default", "prototypowanie"]

    # Subsequent call skips cooled-down default and goes directly to prototypowanie.
    calls.clear()
    now[0] = 1010.0
    content2, _ = cli_accounts.invoke_with_account_rotation(
        "agy-cli", call_slot, timeout_seconds=30.0, environ=env, now_fn=lambda: now[0],
    )
    assert content2.startswith("ok:prototypowanie:")
    assert calls == ["prototypowanie"]

    status = cli_accounts.account_hub_status(environ=env, now_fn=lambda: now[0])
    assert status is not None
    assert status["configured"] is True
    assert status["cooled_down"]["agy-cli"] == ["default"]

    # Also put prototypowanie and sapletta into cooldown (-FAILED -> shorter cap), then check all-cooled probe.
    def fail_rest(timeout_s: float, acc_env):
        slot = "default" if not acc_env else Path(acc_env["HOME"]).name
        calls.append(slot)
        raise CompletionError("failed", diagnostic_code="SUBLLM-AGY-FAILED")

    calls.clear()
    with pytest.raises(CompletionError):
        cli_accounts.invoke_with_account_rotation(
            "agy-cli", fail_rest, timeout_seconds=30.0, environ=env, now_fn=lambda: now[0],
        )
    assert calls == ["prototypowanie", "sapletta"]

    # Now all 3 are cooled down: default until 1120, prototypowanie/sapletta until 1070 -> probes only prototypowanie.
    calls.clear()
    now[0] = 1020.0
    content3, _ = cli_accounts.invoke_with_account_rotation(
        "agy-cli", call_slot, timeout_seconds=30.0, environ=env, now_fn=lambda: now[0],
    )
    assert content3.startswith("ok:prototypowanie:")
    assert calls == ["prototypowanie"]


@pytest.mark.parametrize(
    "code",
    [
        "SUBLLM-AGY-UNAVAILABLE",
        "SUBLLM-AGY-BUDGET",
        "SUBLLM-AGY-TIMEOUT",
        "SUBLLM-AGY-OUTPUT",
        "SUBLLM-CURSOR-CLI-FORMAT",
        "SUBLLM-CURSOR-CLI-MODEL",
        "SUBLLM-CLAUDE-CONFIG-DIR",
        "SUBLLM-ACCOUNT-HUB-CONFIG",
    ],
)
def test_non_account_errors_fail_immediately_without_rotating(tmp_path, code):
    hub = _make_hub(tmp_path)
    env = {
        cli_accounts.HOMES_DIR_ENV: str(hub),
        cli_accounts.ACCOUNTS_ENV: "default,prototypowanie,sapletta",
    }
    calls: list[str] = []

    def call_slot(_timeout_s: float, acc_env):
        calls.append("default" if not acc_env else Path(acc_env["HOME"]).name)
        raise CompletionError("fatal", diagnostic_code=code)

    with pytest.raises(CompletionError) as exc:
        cli_accounts.invoke_with_account_rotation("agy-cli", call_slot, timeout_seconds=30.0, environ=env)
    assert exc.value.diagnostic_code == code
    assert calls == ["default"]


def test_client_routes_uses_account_rotation_on_429(tmp_path, monkeypatch):
    hub = _make_hub(tmp_path)
    monkeypatch.setenv(cli_accounts.HOMES_DIR_ENV, str(hub))
    monkeypatch.setenv(cli_accounts.ACCOUNTS_ENV, "default,prototypowanie")

    seen_homes: list[str] = []

    def fake_agy_invoke(model, messages, timeout_seconds, response_format, *, account_env=None):
        seen_homes.append("default" if not account_env else Path(account_env["HOME"]).name)
        if not account_env:
            raise CompletionError("Antigravity quota exhausted", diagnostic_code="SUBLLM-AGY-HTTP-429")
        return "rotated-answer", {"input_tokens": 2, "output_tokens": 3}

    monkeypatch.setattr(agy_cli, "invoke", fake_agy_invoke)
    route = ResolvedRoute(
        application="app",
        application_name="App",
        application_url="https://example.invalid",
        function="fn",
        provider="agy",
        model="gemini-4-hydrogen-medium",
        priority=1,
        api_base="",
        api_key_env="",
        litellm_model="agy/gemini-4-hydrogen-medium",
        wire_model="gemini-4-hydrogen-medium",
        extra_headers={},
        transport="agy-cli",
        api_key="",
    )
    resp = client_routes._invoke_route(
        route, MESSAGES, timeout_seconds=15.0, request_id="req-1", response_format=None, cwd=tmp_path,
    )
    assert resp.content == "rotated-answer"
    assert seen_homes == ["default", "prototypowanie"]


def test_account_hub_status_reports_error_on_bad_config(tmp_path):
    bad = cli_accounts.account_hub_status(environ={cli_accounts.HOMES_DIR_ENV: str(tmp_path / "missing")})
    assert bad == {"configured": False, "error": cli_accounts.CONFIG_ERROR_CODE}
    good = cli_accounts.account_hub_status(environ={cli_accounts.HOMES_DIR_ENV: str(_make_hub(tmp_path))})
    assert good is not None and good["configured"] is True
    assert "model_cooled_down" not in good
    assert json.loads(json.dumps(good))["slots"]["cursor-cli"] == ["default", "prototypowanie"]


def test_failed_cooldown_is_scoped_per_model_and_clears_on_recovery(tmp_path, monkeypatch):
    hub = _make_hub(tmp_path)
    monkeypatch.setenv(cli_accounts.HOMES_DIR_ENV, str(hub))
    monkeypatch.setenv(cli_accounts.ACCOUNTS_ENV, "default,prototypowanie")

    seen: list[tuple[str, str]] = []
    should_fail_sonnet = [True]

    def fake_agy_invoke(model, messages, timeout_seconds, response_format, *, account_env=None):
        slot = "default" if not account_env else Path(account_env["HOME"]).name
        seen.append((model, slot))
        if model == "claude-sonnet-5" and should_fail_sonnet[0]:
            raise CompletionError("unsupported model on agy", diagnostic_code="SUBLLM-AGY-FAILED")
        return f"{model}:{slot}", {"input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(agy_cli, "invoke", fake_agy_invoke)

    def _route(model_name: str) -> ResolvedRoute:
        return ResolvedRoute(
            application="app",
            application_name="App",
            application_url="https://example.invalid",
            function="fn",
            provider="agy",
            model=model_name,
            priority=1,
            api_base="",
            api_key_env="",
            litellm_model=f"agy/{model_name}",
            wire_model=model_name,
            extra_headers={},
            transport="agy-cli",
            api_key="",
        )

    with pytest.raises(CompletionError) as exc:
        client_routes._invoke_route(
            _route("claude-sonnet-5"), MESSAGES, timeout_seconds=15.0, request_id="r-1",
            response_format=None, cwd=tmp_path,
        )
    assert exc.value.diagnostic_code == "SUBLLM-AGY-FAILED"
    assert seen == [("claude-sonnet-5", "default"), ("claude-sonnet-5", "prototypowanie")]

    status = cli_accounts.account_hub_status()
    assert status is not None
    assert status["cooled_down"]["agy-cli"] == []
    assert status["model_cooled_down"] == {"agy-cli": {"claude-sonnet-5": ["default", "prototypowanie"]}}

    # Healthy model on the same accounts still starts with default cleanly.
    seen.clear()
    resp = client_routes._invoke_route(
        _route("gemini-4-hydrogen-medium"), MESSAGES, timeout_seconds=15.0, request_id="r-2",
        response_format=None, cwd=tmp_path,
    )
    assert resp.content == "gemini-4-hydrogen-medium:default"
    assert seen == [("gemini-4-hydrogen-medium", "default")]

    # Recovery probe on claude-sonnet-5 clears default from model_cooled_down.
    seen.clear()
    should_fail_sonnet[0] = False
    resp2 = client_routes._invoke_route(
        _route("claude-sonnet-5"), MESSAGES, timeout_seconds=15.0, request_id="r-3",
        response_format=None, cwd=tmp_path,
    )
    assert resp2.content == "claude-sonnet-5:default"
    assert seen == [("claude-sonnet-5", "default")]
    status_after = cli_accounts.account_hub_status()
    assert status_after is not None
    assert status_after["model_cooled_down"] == {"agy-cli": {"claude-sonnet-5": ["prototypowanie"]}}


def test_quota_429_cooldown_remains_account_wide_across_models(tmp_path):
    hub = _make_hub(tmp_path)
    env = {
        cli_accounts.HOMES_DIR_ENV: str(hub),
        cli_accounts.ACCOUNTS_ENV: "default,prototypowanie",
        cli_accounts.COOLDOWN_SECONDS_ENV: "120",
    }
    now = [2000.0]
    calls: list[tuple[str, str]] = []

    def make_call(model_name: str):
        def _call(_timeout_s: float, acc_env):
            slot = "default" if not acc_env else Path(acc_env["HOME"]).name
            calls.append((model_name, slot))
            if slot == "default":
                raise CompletionError("quota exceeded", diagnostic_code="SUBLLM-CLAUDE-HTTP-429")
            return f"{model_name}:{slot}", {"input_tokens": 1, "output_tokens": 1}

        return _call

    c1, _ = cli_accounts.invoke_with_account_rotation(
        "claude-cli", make_call("claude-sonnet-5"), timeout_seconds=15.0,
        model="claude-sonnet-5", environ=env, now_fn=lambda: now[0],
    )
    assert c1 == "claude-sonnet-5:prototypowanie"
    assert calls == [("claude-sonnet-5", "default"), ("claude-sonnet-5", "prototypowanie")]

    calls.clear()
    c2, _ = cli_accounts.invoke_with_account_rotation(
        "claude-cli", make_call("claude-opus-5"), timeout_seconds=15.0,
        model="claude-opus-5", environ=env, now_fn=lambda: now[0] + 5.0,
    )
    assert c2 == "claude-opus-5:prototypowanie"
    assert calls == [("claude-opus-5", "prototypowanie")]
    status = cli_accounts.account_hub_status(environ=env, now_fn=lambda: now[0] + 5.0)
    assert status is not None
    assert status["cooled_down"]["claude-cli"] == ["default"]
    assert "model_cooled_down" not in status
