"""claude-cli can run on another Claude Code login via SUBLLM_CLAUDE_CONFIG_DIR (ticket-249)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from subllm.claude_cli import CONFIG_DIR_ENV
from subllm.claude_cli import invoke as claude_invoke
from subllm.errors import CompletionError

MESSAGES = [{"role": "user", "content": "hello"}]

# The fake CLI answers with the CLAUDE_CONFIG_DIR it received ("-" when unset) and
# fails if any other non-allowlisted variable leaks through.
ECHO_CONFIG_DIR = '''import json, os
leaked = sorted(k for k in os.environ if k not in {"HOME", "PATH", "LANG", "LC_ALL", "TMPDIR",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "CLAUDE_CONFIG_DIR", "LC_CTYPE"})
assert not leaked, leaked
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
  "result": os.environ.get("CLAUDE_CONFIG_DIR", "-"), "usage": {"input_tokens": 1, "output_tokens": 1}}))
'''


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "claude"
    script.write_text(f"#!{sys.executable}\n" + ECHO_CONFIG_DIR)
    script.chmod(0o700)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.delenv(CONFIG_DIR_ENV, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/should/not/leak")
    monkeypatch.setenv("UNRELATED_SECRET_TOKEN", "x")
    return tmp_path


def test_default_login_is_unchanged(fake_claude):
    content, _ = claude_invoke("claude-sonnet-5", MESSAGES, 5, None)
    assert content == "-"


def test_configured_dir_is_passed_as_claude_config_dir(fake_claude, monkeypatch):
    profile: Path = fake_claude / "claude2"
    profile.mkdir()
    monkeypatch.setenv(CONFIG_DIR_ENV, str(profile))
    content, _ = claude_invoke("claude-sonnet-5", MESSAGES, 5, None)
    assert content == str(profile)


def test_home_relative_dir_is_expanded(fake_claude, monkeypatch):
    (fake_claude / ".claude2").mkdir()
    monkeypatch.setenv("HOME", str(fake_claude))
    monkeypatch.setenv(CONFIG_DIR_ENV, "~/.claude2")
    content, _ = claude_invoke("claude-sonnet-5", MESSAGES, 5, None)
    assert content == str(fake_claude / ".claude2")


@pytest.mark.parametrize("value", ["relative/dir", "/nonexistent/claude-profile"])
def test_invalid_dir_fails_closed_before_running_cli(fake_claude, monkeypatch, value):
    monkeypatch.setenv(CONFIG_DIR_ENV, value)
    with pytest.raises(CompletionError) as exc:
        claude_invoke("claude-sonnet-5", MESSAGES, 5, None)
    assert exc.value.diagnostic_code == "SUBLLM-CLAUDE-CONFIG-DIR"
