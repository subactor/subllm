from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from subllm import (
    CURSOR_WORKER_TIMEOUT_CODE,
    PROVIDER_CHAIN_EXHAUSTED_CODE,
    PROVIDER_RATE_LIMIT_CODE,
    PROVIDER_UNAVAILABLE_CODE,
    CompletionError,
    client,
    client_cli,
    client_code_edit,
    client_routes,
    client_types,
    client_workers,
    complete,
    execute_code_edit,
    provider_health,
)
from subllm.client import (
    CodeEditResponse,
    CompletionAttempt,
    CompletionResponse,
    code_edit_main,
    completion_main,
)


@pytest.mark.parametrize("diagnostic,outcome", [
    ("SUBLLM-CODEX-TIMEOUT", "timeout"),
    ("SUBLLM-CODEX-UNAVAILABLE", "provider_unavailable"),
    ("SUBLLM-CODEX-HTTP-429", "quota_exhausted"),
])
def test_transient_cli_failure_uses_next_permitted_transport(monkeypatch, diagnostic, outcome):
    from subllm import codex_cli
    calls = []
    def unavailable(*args):
        calls.append("codex-cli")
        raise CompletionError("local failure", diagnostic_code=diagnostic)
    def worker(request, **kwargs):
        calls.append(request["provider"])
        return _worker_success("ok")
    monkeypatch.setattr(codex_cli, "invoke", unavailable)
    monkeypatch.setattr(client_workers, "_run_openai_worker", worker)
    monkeypatch.setattr("subllm.resolver.shutil.which", lambda name, **kwargs: "/bin/" + name)
    result = complete("heyasa", "command", [{"role": "user", "content": "ok"}],
                      environ={"SUBLLM_PROVIDER_ORDER": "codex-cli,ollama", "OLLAMA_API_KEY": "test-ollama"})
    assert calls == ["codex-cli", "ollama"]
    assert result.provider == "ollama"
    assert result.attempts[0].outcome == outcome
    assert result.attempts[0].diagnostic_code == diagnostic


def test_cli_format_failure_does_not_spend_another_candidate(monkeypatch):
    from subllm import codex_cli
    def invalid(*args):
        raise CompletionError("bad contract", diagnostic_code="SUBLLM-CLI-UNSUPPORTED-CONTENT")
    monkeypatch.setattr(codex_cli, "invoke", invalid)
    monkeypatch.setattr("subllm.resolver.shutil.which", lambda name, **kwargs: "/bin/" + name)
    monkeypatch.setattr(client_workers, "_run_openai_worker", lambda *a, **kw: pytest.fail("unexpected fallback"))
    with pytest.raises(CompletionError, match="bad contract"):
        complete("heyasa", "command", [{"role": "user", "content": "ok"}],
                 environ={"SUBLLM_PROVIDER_ORDER": "codex-cli,ollama", "OLLAMA_API_KEY": "test-ollama"})


def test_complete_provider_order_overrides_one_call_without_mutating_environment(monkeypatch):
    seen = []
    def worker(request, **kwargs):
        seen.append(request["provider"])
        return _worker_success("ok")
    monkeypatch.setattr(client_workers, "_run_openai_worker", worker)
    environ = {"SUBLLM_PROVIDER_ORDER": "codex", "OPENAI_API_KEY": "test-openai",
               "OLLAMA_API_KEY": "test-ollama"}
    result = complete("heyasa", "command", [{"role": "user", "content": "ok"}],
                      environ=environ, provider_order=("ollama",))
    assert result.provider == "ollama"
    assert seen == ["ollama"]
    assert environ["SUBLLM_PROVIDER_ORDER"] == "codex"
    assert "SUBLLM_PROVIDER_ORDER" not in os.environ or os.environ["SUBLLM_PROVIDER_ORDER"] != "ollama"


def test_complete_rejects_invalid_provider_order():
    messages = [{"role": "user", "content": "ok"}]
    with pytest.raises(CompletionError):
        complete("heyasa", "command", messages, provider_order=())
    with pytest.raises(CompletionError):
        complete("heyasa", "command", messages, provider_order=("ollama", "ollama"))
    with pytest.raises(CompletionError):
        complete("heyasa", "command", messages, provider_order=(" ",))


def test_quota_diagnostic_is_distinct_from_temporary_rate_limit():
    assert client_types._attempt_diagnostic_code("quota_exhausted") == "SUBLLM-PROVIDER-QUOTA-EXHAUSTED"
    assert client_types._attempt_diagnostic_code("http_429") == PROVIDER_RATE_LIMIT_CODE


def test_completion_shared_source_reaches_transport_instead_of_stale_process_key(monkeypatch, tmp_path):
    shared = tmp_path / "subllm.env"
    shared.write_text("OPENAI_API_KEY=test-k1\n")
    shared.chmod(0o600)
    monkeypatch.setenv("SUBLLM_CREDENTIAL_SOURCE", "shared")
    monkeypatch.setenv("SUBLLM_ENV_FILE", str(shared))
    monkeypatch.setenv("SUBLLM_PROVIDER_ORDER", "codex")
    monkeypatch.setenv("OPENAI_API_KEY", "test-k2")
    def worker(request, **kwargs):
        assert request["provider"] == "codex" and request["api_key"] == "test-k1"
        return _worker_success("ok")
    monkeypatch.setattr(client_workers, "_run_openai_worker", worker)
    assert complete("koru-agent", "nl-to-koru-dsl", [{"role": "user", "content": "ok"}]).provider == "codex"
    assert os.environ["OPENAI_API_KEY"] == "test-k2"


def test_cli_failure_preserves_an_explicit_model_restriction(monkeypatch):
    from subllm import codex_cli
    def unavailable(*args):
        raise CompletionError("timeout", diagnostic_code="SUBLLM-CODEX-TIMEOUT")
    monkeypatch.setattr(codex_cli, "invoke", unavailable)
    monkeypatch.setattr("subllm.resolver.shutil.which", lambda name, **kwargs: "/bin/" + name)
    monkeypatch.setattr(client_workers, "_run_openai_worker",
                        lambda *a, **kw: pytest.fail("model restriction bypassed"))
    with pytest.raises(CompletionError) as failure:
        complete("heyasa", "command", [{"role": "user", "content": "ok"}], model="gpt-6-luna",
                 environ={"SUBLLM_PROVIDER_ORDER": "codex-cli,ollama", "OLLAMA_API_KEY": "test-ollama"})
    assert failure.value.diagnostic_code == PROVIDER_CHAIN_EXHAUSTED_CODE


def test_completion_ignores_another_clients_cooldown(monkeypatch, tmp_path):
    from subllm.health import record_failure
    from subllm.policy_config import load_policy_config

    record_failure("zai", reason="http_402", latency_seconds=0.5,
                   policy=load_policy_config().execution)
    global_path = Path(os.environ["SUBLLM_HEALTH_STATE_FILE"])
    before = global_path.read_bytes()
    isolated = tmp_path / "willman-health.json"
    monkeypatch.setattr(client_routes, "_complete_route", lambda route, messages, **kwargs:
                        CompletionResponse("ok", route.provider, route.wire_model))
    response = complete("todo2code", "semantic", [{"role": "user", "content": "canary"}],
                        environ={"ZAI_API_KEY": "id.secret", "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
                                 "SUBLLM_HEALTH_STATE_FILE": str(isolated)})
    assert response.provider == "zai"
    assert global_path.read_bytes() == before
    assert json.loads(isolated.read_text())["providers"]["zai"]["reason"] == ""


def test_completion_failover_updates_only_the_callers_health(monkeypatch, tmp_path):
    from subllm.client_types import _RetryableAttemptError

    isolated = tmp_path / "willman-health.json"
    global_path = Path(os.environ["SUBLLM_HEALTH_STATE_FILE"])
    calls = []

    def invoke(route, messages, **kwargs):
        calls.append(route.provider)
        if route.provider == "zai":
            raise _RetryableAttemptError("payment required", outcome="http_402")
        return CompletionResponse("ok", route.provider, route.wire_model)

    monkeypatch.setattr(client_routes, "_complete_route", invoke)
    response = complete("todo2code", "semantic", [{"role": "user", "content": "canary"}],
                        environ={"ZAI_API_KEY": "id.secret", "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
                                 "SUBLLM_HEALTH_STATE_FILE": str(isolated)})
    assert response.provider == "openrouter" and calls == ["zai", "openrouter"]
    assert not global_path.exists()
    state = json.loads(isolated.read_text())["providers"]
    assert state["zai"]["reason"] == "http_402" and state["openrouter"]["reason"] == ""


def _worker_success(content: str, *, usage: dict[str, object] | None = None) -> dict[str, object]:
    return {
        "schema": "subllm.openai-worker-result/v1",
        "status": "SUCCESS",
        "content": content,
        "usage": usage or {},
        "finish_reason": "stop",
    }


def _process_is_running(pid: int) -> bool:
    """Distinguish an executing process from a dead zombie on minimal containers."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()[2]
    except (FileNotFoundError, ProcessLookupError, OSError):
        return False
    return state not in {"X", "Z"}


def test_complete_executes_direct_zai_full_semantic_route(monkeypatch) -> None:
    observed: dict[str, object] = {}

    def run_worker(request, **kwargs):
        observed.update(request=request, **kwargs)
        return _worker_success('{"ok":true}', usage={"total_tokens": 9})

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "todo2code",
        "semantic",
        [{"role": "user", "content": "Classify this change"}],
        request_id="todo2code-test-0001",
        timeout_seconds=12,
        environ={"ZAI_API_KEY": "id.secret"},
    )

    assert result.content == '{"ok":true}'
    assert result.provider == "zai"
    assert result.model == "glm-5.4"
    assert result.usage == {"total_tokens": 9}
    assert observed["timeout_seconds"] == pytest.approx(12, abs=0.01)
    request = observed["request"]
    assert request["api_base"] == "https://api.z.ai/api/coding/paas/v4"
    assert request["wire_model"] == "glm-5.4"
    assert request["model_parameters"]["reasoning_effort"] == "low"
    assert request["messages"] == [{"role": "user", "content": "Classify this change"}]
    assert request["request_fields"] == {"request_id": "todo2code-test-0001", "user_id": "todo2code"}
    assert "id.secret" not in repr(result)


def test_complete_sends_vision_image_parts_on_nexu_route(monkeypatch) -> None:
    observed: dict[str, object] = {}
    image = {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,aaa"},
    }

    def run_worker(request, **kwargs):
        observed.update(request=request, **kwargs)
        return _worker_success("a button")

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "autogrammar-nexu",
        "vision",
        [{"role": "user", "content": [image, {"type": "text", "text": "label this"}]}],
        environ={"OPENROUTER_API_KEY": "test-sk-or-v1-testkey"},
    )

    assert result.content == "a button"
    assert result.provider == "openrouter"
    assert result.model == "z-ai/glm-4.5v"
    request = observed["request"]
    assert request["api_base"] == "https://openrouter.ai/api/v1"
    assert request["messages"][0]["content"][0] == image
    assert request["wire_model"] == "z-ai/glm-4.5v"
    assert request["extra_headers"]["X-OpenRouter-Title"] == "nexu"


def test_complete_rejects_images_on_text_routes() -> None:
    with pytest.raises(CompletionError, match="vision SubLLM route"):
        complete(
            "autogrammar-nexu",
            "cinema",
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aaa"}},
                        {"type": "text", "text": "x"},
                    ],
                }
            ],
            environ={"OPENROUTER_API_KEY": "test-sk-or-v1-testkey"},
        )


def test_complete_rejects_vision_route_without_image() -> None:
    with pytest.raises(CompletionError, match="at least one image_url"):
        complete(
            "autogrammar-nexu",
            "vision",
            [{"role": "user", "content": "no image"}],
            environ={"OPENROUTER_API_KEY": "test-sk-or-v1-testkey"},
        )


def test_complete_rejects_file_image_urls() -> None:
    with pytest.raises(CompletionError, match="https or data:image"):
        complete(
            "autogrammar-nexu",
            "vision",
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "file:///tmp/x.png"}},
                    ],
                }
            ],
            environ={"OPENROUTER_API_KEY": "test-sk-or-v1-testkey"},
        )


def test_complete_dispatches_koru_cursor_route(monkeypatch, tmp_path, enabled_cursor_policy) -> None:
    observed: dict[str, object] = {}

    def complete_cursor(route, messages, **kwargs):
        observed.update(route=route, messages=messages, **kwargs)
        return client.CompletionResponse(
            content="cursor answer",
            provider=route.provider,
            model=route.wire_model,
        )

    monkeypatch.setattr(client_routes, "_complete_cursor", complete_cursor)
    result = complete(
        "koru-agent",
        "planning-assistant",
        [{"role": "user", "content": "x"}],
        environ={"CURSOR_API_KEY": "test-cursor_test-not-a-secret"},
        cwd=tmp_path,
    )

    assert result.content == "cursor answer"
    assert result.provider == "cursor"
    assert result.model == "gpt-5.6-sol"
    assert observed["cwd"] == tmp_path
    assert observed["messages"] == [{"role": "user", "content": "x"}]


def test_complete_koru_route_includes_zai_glm53_flash_fallback(monkeypatch) -> None:
    calls = []

    def run_worker(request, **kwargs):
        calls.append((request["provider"], request["wire_model"]))
        if request["wire_model"] in {"glm-5.4", "glm-5.3"}:
            # Model-specific failures: glm-5.4 and glm-5.3 fail, allowing fallback to glm-5.3-flash on same provider
            raise client_types._RetryableAttemptError(
                "model unavailable", outcome="model_unavailable", provider_level=False
            )
        return _worker_success("flash answer")

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "koru-agent",
        "queue-executor",
        [{"role": "user", "content": "process queue"}],
        environ={"ZAI_API_KEY": "id.secret"},
    )

    assert result.content == "flash answer"
    assert result.provider == "zai"
    assert result.model == "glm-5.3-flash"
    assert calls == [("zai", "glm-5.4"), ("zai", "glm-5.3"), ("zai", "glm-5.3-flash")]


def test_complete_default_and_coding_routes_include_zai_glm53_flash_fallback(monkeypatch) -> None:
    routes_to_check = [
        ("skills-agent", "developer"),
        ("repair-agent", "repair-plan"),
        ("onedev-agent", "code-edit"),
        ("doctor-agent", "repair-proposal"),
    ]
    def make_worker(calls_list):
        def run_worker(request, **kwargs):
            calls_list.append((request["provider"], request["wire_model"]))
            if request["wire_model"] in {"glm-5.4", "glm-5.3"}:
                raise client_types._RetryableAttemptError(
                    "model unavailable", outcome="model_unavailable", provider_level=False
                )
            return _worker_success("flash answer")
        return run_worker

    for app, func in routes_to_check:
        calls: list[tuple[str, str]] = []
        monkeypatch.setattr(client_workers, "_run_openai_worker", make_worker(calls))
        result = complete(
            app,
            func,
            [{"role": "user", "content": "task"}],
            environ={"ZAI_API_KEY": "id.secret"},
        )
        assert result.provider == "zai"
        assert result.model == "glm-5.3-flash"
        assert calls == [("zai", "glm-5.4"), ("zai", "glm-5.3"), ("zai", "glm-5.3-flash")]


def test_complete_cursor_uses_tool_free_sdk_with_caller_directory(monkeypatch, tmp_path, enabled_cursor_policy) -> None:
    observed: dict[str, object] = {}

    def run_worker(request, **kwargs):
        observed.update(request=request, **kwargs)
        return {
            "schema": "subllm.cursor-worker-result/v1",
            "status": "SUCCESS",
            "content": "cursor answer",
            "usage": {"total_tokens": 3},
            "finish_reason": "",
            "run_id": "run-1",
        }

    monkeypatch.setattr(client_workers, "_run_cursor_worker", run_worker)

    result = complete(
        "koru-agent",
        "planning-assistant",
        [{"role": "system", "content": "JSON only"}, {"role": "user", "content": "plan"}],
        environ={"CURSOR_API_KEY": "test-cursor_test-not-a-secret"},
        cwd=tmp_path,
    )

    assert result.content == "cursor answer"
    assert observed["cwd"] == tmp_path
    # An attempt gets the remaining caller budget, bounded by the policy cap.
    # The default caller budget is 30 s and the cap is 90 s, so the clamp is the
    # caller budget less the time already spent resolving the route.
    assert 29.0 < float(observed["timeout_seconds"]) <= 30.0
    request = observed["request"]
    assert request["cwd"] == str(tmp_path)
    assert request["model"] == "gpt-5.6-sol"
    assert "<system>\nJSON only\n</system>" in request["prompt"]


def test_cursor_worker_timeout_terminates_the_process_group(monkeypatch, tmp_path) -> None:
    observed: list[tuple[int, signal.Signals]] = []

    class Process:
        pid = 4312
        returncode = None
        waits = 0

        def communicate(self, **_kwargs):
            raise subprocess.TimeoutExpired([sys.executable], 0.1)

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired([sys.executable], timeout)
            self.returncode = -signal.SIGKILL
            return self.returncode

    process = Process()
    monkeypatch.setattr(client_workers.subprocess, "Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr(client_workers.os, "killpg", lambda pid, sig: observed.append((pid, sig)))

    with pytest.raises(CompletionError, match="worker timed out") as raised:
        client_workers._run_cursor_worker(
            {"schema": "subllm.cursor-worker-request/v1"},
            timeout_seconds=0.1,
            cwd=tmp_path,
        )

    assert raised.value.diagnostic_code == CURSOR_WORKER_TIMEOUT_CODE
    assert observed == [(4312, signal.SIGTERM), (4312, signal.SIGKILL)]


def test_cursor_worker_timeout_reaps_real_descendant(monkeypatch, tmp_path) -> None:
    assert os.name == "posix", "the governed completion runtime requires POSIX process groups"
    child_pid_file = tmp_path / "cursor-child.pid"
    source_root = Path(client.__file__).resolve().parents[1]
    fixture_root = Path(__file__).resolve().parent / "fixtures" / "hanging_cursor_sdk"
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(fixture_root), str(source_root))))
    monkeypatch.setenv("SUBLLM_TEST_CHILD_PID_FILE", str(child_pid_file))

    with pytest.raises(CompletionError, match="worker timed out") as raised:
        client_workers._run_cursor_worker(
            {
                "schema": "subllm.cursor-worker-request/v1",
                "model": "gpt-5.6-sol",
                "api_key": "test-cursor_test-not-a-secret",
                "cwd": str(tmp_path),
                "name": "subllm-timeout-test",
                "prompt": "wait",
            },
            timeout_seconds=1.0,
            cwd=tmp_path,
        )

    assert raised.value.diagnostic_code == CURSOR_WORKER_TIMEOUT_CODE
    child_pid = int(child_pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and _process_is_running(child_pid):
        time.sleep(0.05)
    if _process_is_running(child_pid):
        pytest.fail(f"Cursor worker descendant {child_pid} remained alive")


def test_openai_worker_deadline_reaps_real_descendant(monkeypatch, tmp_path) -> None:
    assert os.name == "posix", "the governed completion runtime requires POSIX process groups"
    child_pid_file = tmp_path / "openai-child.pid"
    fixture_root = Path(__file__).resolve().parent / "fixtures" / "hanging_openai_worker"
    monkeypatch.setenv("SUBLLM_TEST_CHILD_PID_FILE", str(child_pid_file))
    real_popen = client_workers.subprocess.Popen

    def hanging_worker(argv, *args, **kwargs):
        # Explicitly launch the real timeout fixture. Production workers now
        # pin their own source ahead of inherited PYTHONPATH entries.
        return real_popen([argv[0], str(fixture_root / "subllm" / "openai_worker.py")],
                          *args, **kwargs)

    monkeypatch.setattr(client_workers.subprocess, "Popen", hanging_worker)

    with pytest.raises(CompletionError, match="worker timed out"):
        client_workers._run_openai_worker(
            {"schema": "subllm.openai-worker-request/v1"},
            timeout_seconds=1.0,
        )

    child_pid = int(child_pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and _process_is_running(child_pid):
        time.sleep(0.05)
    if _process_is_running(child_pid):
        pytest.fail(f"OpenAI worker descendant {child_pid} remained alive")


def test_complete_executes_nfo_analysis_through_direct_zai(monkeypatch) -> None:
    observed: dict[str, object] = {}

    def run_worker(request, **kwargs):
        observed.update(request=request, **kwargs)
        return _worker_success("root cause", usage={"total_tokens": 5})

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "semcod-nfo",
        "analyze",
        [{"role": "user", "content": "Analyze this error"}],
        request_id="nfo-test-0001",
        environ={"ZAI_API_KEY": "id.secret"},
    )

    assert result.provider == "zai"
    assert result.model == "glm-5.4"
    assert result.content == "root cause"
    assert observed["request"]["wire_model"] == "glm-5.4"
    assert observed["request"]["messages"] == [{"role": "user", "content": "Analyze this error"}]
    assert observed["request"]["request_fields"] == {
        "request_id": "nfo-test-0001", "user_id": "semcod-nfo",
    }


def test_complete_rejects_empty_messages() -> None:
    with pytest.raises(CompletionError, match="at least one message"):
        complete("todo2code", "semantic", [], environ={"ZAI_API_KEY": "id.secret"})


def test_complete_forwards_structured_response_format(monkeypatch) -> None:
    observed = {}

    def run_worker(request, **kwargs):
        observed.update(request=request, **kwargs)
        return _worker_success("{}")

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    complete(
        "autogrammar-hillm",
        "invoke",
        [{"role": "user", "content": "translate"}],
        response_format={"type": "json_object"},
        environ={"ZAI_API_KEY": "id.secret"},
    )

    assert observed["request"]["response_format"] == {"type": "json_object"}


def test_complete_fails_over_after_provider_timeout_and_reports_attempts(monkeypatch) -> None:
    providers: list[str] = []

    def run_worker(request, **_kwargs):
        providers.append(request["api_base"])
        if request["provider"] == "zai":
            return {
                "schema": "subllm.openai-worker-result/v1",
                "status": "ERROR",
                "outcome": "timeout",
                "provider_level": True,
                "retryable": True,
            }
        return _worker_success("fallback")

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "repair-agent",
        "repair-plan",
        [{"role": "user", "content": "repair"}],
        timeout_seconds=20,
        environ={
            "ZAI_API_KEY": "id.secret",
            "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
        },
    )

    assert result.provider == "openrouter"
    assert result.model == "z-ai/glm-5.3"
    assert [attempt.outcome for attempt in result.attempts] == ["timeout", "success"]
    assert [attempt.diagnostic_code for attempt in result.attempts] == [
        PROVIDER_UNAVAILABLE_CODE,
        None,
    ]
    assert providers == [
        "https://api.z.ai/api/coding/paas/v4",
        "https://openrouter.ai/api/v1",
    ]
    zai = next(receipt for receipt in provider_health() if receipt.provider == "zai")
    assert zai.status == "degraded"
    assert zai.reason == "timeout"


def test_complete_codes_rate_limit_before_successful_failover(monkeypatch) -> None:
    providers: list[str] = []

    def run_worker(request, **_kwargs):
        providers.append(request["api_base"])
        if request["provider"] == "zai":
            return {
                "schema": "subllm.openai-worker-result/v1",
                "status": "ERROR",
                "outcome": "http_429",
                "provider_level": True,
                "retryable": True,
            }
        return _worker_success("fallback")

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "todo2code",
        "semantic",
        [{"role": "user", "content": "classify"}],
        timeout_seconds=20,
        environ={
            "ZAI_API_KEY": "id.secret",
            "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
        },
    )

    assert result.provider == "openrouter"
    assert [attempt.diagnostic_code for attempt in result.attempts] == [
        PROVIDER_RATE_LIMIT_CODE,
        None,
    ]
    assert len(providers) == 2


def test_complete_caches_uncredited_account_and_skips_on_next_request(monkeypatch) -> None:
    providers: list[str] = []

    def run_worker(request, **_kwargs):
        providers.append(request["provider"])
        if request["provider"] == "zai":
            return {
                "schema": "subllm.openai-worker-result/v1",
                "status": "ERROR",
                "outcome": "http_402",
                "provider_level": True,
                "retryable": True,
            }
        return _worker_success("success from fallback")

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    env = {
        "ZAI_API_KEY": "id.secret",
        "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
    }

    # First request: zai returns 402 (payment required / insufficient credits)
    # Failover kicks in to openrouter, and zai is recorded as uncredited (extended cooldown).
    result1 = complete(
        "todo2code",
        "semantic",
        [{"role": "user", "content": "first attempt"}],
        timeout_seconds=20,
        environ=env,
    )
    assert result1.provider == "openrouter"
    assert [attempt.outcome for attempt in result1.attempts] == ["http_402", "success"]
    assert providers == ["zai", "openrouter"]

    # Health record verifies zai is in degraded cooldown with reason http_402
    zai_health = next(receipt for receipt in provider_health() if receipt.provider == "zai")
    assert zai_health.status == "degraded"
    assert zai_health.reason == "http_402"
    assert zai_health.cooldown_remaining_seconds > 1000

    # Second request: zai is cooling down, so SubLLM skips trying zai entirely
    # and routes directly to the next healthy provider (openrouter) without wasting time.
    providers.clear()
    result2 = complete(
        "todo2code",
        "semantic",
        [{"role": "user", "content": "second attempt"}],
        timeout_seconds=20,
        environ=env,
    )
    assert result2.provider == "openrouter"
    assert [attempt.outcome for attempt in result2.attempts] == ["success"]
    assert providers == ["openrouter"]


def test_complete_codes_exhausted_bounded_provider_chain(monkeypatch) -> None:
    calls = 0

    def run_worker(_request, **_kwargs):
        nonlocal calls
        calls += 1
        return {
            "schema": "subllm.openai-worker-result/v1",
            "status": "ERROR",
            "outcome": "timeout",
            "provider_level": True,
            "retryable": True,
        }

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    with pytest.raises(CompletionError, match="all bounded candidates failed") as raised:
        complete(
            "todo2code",
            "semantic",
            [{"role": "user", "content": "classify"}],
            timeout_seconds=20,
            environ={
                "ZAI_API_KEY": "id.secret",
                "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
            },
        )

    assert raised.value.diagnostic_code == PROVIDER_CHAIN_EXHAUSTED_CODE
    assert calls == 2

    # Every provider is cooling for a transient reason, so the next request is
    # still served by a bounded last-resort probe instead of failing unattempted.
    with pytest.raises(CompletionError, match="all bounded candidates failed") as probed:
        complete(
            "todo2code",
            "semantic",
            [{"role": "user", "content": "classify again"}],
            timeout_seconds=20,
            environ={
                "ZAI_API_KEY": "id.secret",
                "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
            },
        )

    assert probed.value.diagnostic_code == PROVIDER_CHAIN_EXHAUSTED_CODE
    assert calls == 4


def test_complete_prefers_healthy_provider_during_cooldown(monkeypatch) -> None:
    providers: list[str] = []
    failures = 0

    def run_worker(request, **_kwargs):
        nonlocal failures
        providers.append(request["api_base"])
        if failures == 0:
            failures += 1
            return {
                "schema": "subllm.openai-worker-result/v1",
                "status": "ERROR",
                "outcome": "timeout",
                "provider_level": True,
                "retryable": True,
            }
        return _worker_success("ok")

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    credentials = {
        "ZAI_API_KEY": "id.secret",
        "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
    }
    complete(
        "todo2code",
        "semantic",
        [{"role": "user", "content": "first"}],
        timeout_seconds=20,
        environ=credentials,
    )
    providers.clear()

    result = complete(
        "todo2code",
        "semantic",
        [{"role": "user", "content": "second"}],
        timeout_seconds=20,
        environ=credentials,
    )

    assert result.provider == "openrouter"
    assert providers == ["https://openrouter.ai/api/v1"]


def test_complete_does_not_replay_non_retryable_bad_request(monkeypatch) -> None:
    calls = 0

    def run_worker(_request, **_kwargs):
        nonlocal calls
        calls += 1
        return {
            "schema": "subllm.openai-worker-result/v1",
            "status": "ERROR",
            "outcome": "http_400",
            "provider_level": True,
            "retryable": False,
        }

    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    with pytest.raises(CompletionError, match="HTTP 400"):
        complete(
            "todo2code",
            "semantic",
            [{"role": "user", "content": "bad"}],
            environ={
                "ZAI_API_KEY": "id.secret",
                "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
            },
        )

    assert calls == 1


def test_code_edit_uses_llm_selection_and_dsl_edit_routes(monkeypatch, tmp_path) -> None:
    from subllm import dsl_edit
    from subllm.code_context import CodeContext

    (tmp_path / ".git").mkdir()
    source = b"def allow(user):\n    return True\n"
    (tmp_path / "auth.py").write_bytes(source)
    record = {
        "schemaVersion": "t2c.intent/v1", "id": "auth",
        "statement": {"kind": "python_symbol_fact", "text": "declare allow"},
        "epistemic": {"class": "fact"},
        "source": {"path": "auth.py", "lines": {"start": 1, "end": 2}, "symbol": "allow",
                   "extractor": "t2c/python-ast@5", "rawExcerpt": source.decode().rstrip("\n")},
    }
    context = CodeContext([record], {"auth.py": source}, {"source_sha": "a" * 40})
    monkeypatch.setattr(dsl_edit, "extract_context", lambda *args: context)
    calls = []

    def completion(application, function, messages, **kwargs):
        calls.append((application, function, messages, kwargs))
        if function == "code-context":
            assert "rawExcerpt" not in json.dumps(messages)
            content = {"ids": ["auth"]}
        else:
            selected = json.loads(messages[1]["content"])["records"][0]
            content = {"edits": [{"id": "auth", "file_sha256": selected["file_sha256"],
                                  "replacement": "def allow(user):\n    return user is not None\n"}],
                       "summary": "Fixed authentication"}
        return CompletionResponse(json.dumps(content), "zai", "glm-5.3")

    monkeypatch.setattr(client_code_edit, "complete", completion)
    result = execute_code_edit("onedev-agent", "code-edit", "Fix authentication; run tests and docs",
                               worktree=tmp_path, provider="zai", environ={"ZAI_API_KEY": "id.secret"})
    assert [call[1] for call in calls] == ["code-context", "code-edit"]
    assert all(call[3]["environ"]["SUBLLM_PROVIDER_ORDER"] == "zai" for call in calls)
    assert "id.secret" not in repr(result)
    assert "id.secret" not in repr([call[2] for call in calls])
    assert result.provider == "zai"
    assert (tmp_path / "auth.py").read_text() == "def allow(user):\n    return user is not None\n"
    assert json.loads(result.response)["schema"] == "subllm.dsl-edit-receipt/v1"


def test_code_edit_rejects_a_generic_executable(tmp_path) -> None:
    (tmp_path / ".git").mkdir()
    with pytest.raises(CompletionError, match="requires an aider executable"):
        execute_code_edit(
            "onedev-agent",
            "code-edit",
            "Fix it",
            worktree=tmp_path,
            aider_bin="sh",
            environ={"ZAI_API_KEY": "id.secret"},
        )


def test_code_edit_cli_emits_secret_free_machine_result(tmp_path, monkeypatch, capsys) -> None:
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Fix it", encoding="utf-8")
    monkeypatch.setattr(
        client_code_edit,
        "execute_code_edit",
        lambda *_args, **_kwargs: CodeEditResponse("zai", "glm-5.3", "done"),
    )

    assert code_edit_main([
        "onedev-agent", "code-edit", "--worktree", str(tmp_path),
        "--prompt-file", str(prompt),
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "schema": "subllm.code-edit-result/v1",
        "status": "SUCCESS",
        "provider": "zai",
        "model": "glm-5.3",
        "response": "done",
    }


def test_completion_cli_executes_policy_transport_and_emits_attempt_receipt(
    monkeypatch, capsys,
) -> None:
    request = {
        "schema": "subllm.completion-request/v1",
        "messages": [{"role": "user", "content": "assess"}],
        "response_format": {"type": "json_object"},
        "request_id": "supervisor-test-1",
    }
    monkeypatch.setattr(
        client_cli.sys,
        "stdin",
        SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode())),
    )
    observed: dict[str, object] = {}

    def run_complete(application, function, messages, **kwargs):
        observed.update(application=application, function=function, messages=messages, **kwargs)
        return CompletionResponse(
            content='{"action":"observe"}',
            provider="cursor",
            model="gpt-5.6-sol",
            usage={"total_tokens": 7},
            finish_reason="stop",
            attempts=(CompletionAttempt(
                "zai",
                "glm-5.3",
                "http_429",
                12,
                PROVIDER_RATE_LIMIT_CODE,
            ),),
        )

    monkeypatch.setattr(client_cli, "complete", run_complete)
    assert completion_main(["supervisor", "assessment", "--timeout", "120"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "schema": "subllm.completion-result/v1",
        "status": "SUCCESS",
        "content": '{"action":"observe"}',
        "provider": "cursor",
        "model": "gpt-5.6-sol",
        "usage": {"total_tokens": 7},
        "finish_reason": "stop",
        "attempts": [
            {
                "provider": "zai",
                "model": "glm-5.3",
                "outcome": "http_429",
                "duration_ms": 12,
                "diagnostic_code": PROVIDER_RATE_LIMIT_CODE,
            }
        ],
    }
    assert observed == {
        "application": "supervisor",
        "function": "assessment",
        "messages": request["messages"],
        "timeout_seconds": 120.0,
        "request_id": "supervisor-test-1",
        "response_format": {"type": "json_object"},
    }


@pytest.mark.parametrize(
    "payload_input,error",
    [
        ({"schema": "subllm.completion-request/v1", "messages": [], "extra": True}, "closed JSON object"),
        ({"schema": "other/v1", "messages": [{"role": "user"}]}, "schema is not supported"),
    ],
)
def test_completion_cli_rejects_unbounded_or_unknown_input(
    monkeypatch, capsys, payload_input, error,
) -> None:
    monkeypatch.setattr(
        client_cli.sys,
        "stdin",
        SimpleNamespace(buffer=io.BytesIO(json.dumps(payload_input).encode())),
    )
    assert completion_main(["supervisor", "assessment"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert error in captured.err


def test_cursor_model_run_failure_tries_next_registered_cursor_model(monkeypatch, enabled_cursor_policy):
    from subllm.errors import CursorRunError
    calls = []

    def provider_failure(*args, **kwargs):
        pytest.fail("a model run failure must not cool down the whole provider")

    monkeypatch.setattr(client_routes, "record_failure", provider_failure)

    def run_worker(request, **kwargs):
        calls.append(request["model"])
        if request["model"] == "gpt-5.6-sol":
            raise CursorRunError("Cursor SDK model run failed")
        return {"schema": "subllm.cursor-worker-result/v1", "status": "SUCCESS",
                "content": "ready", "usage": {}, "finish_reason": "", "run_id": "run-2"}

    monkeypatch.setattr(client_workers, "_run_cursor_worker", run_worker)
    result = complete("onedev-agent", "code-context", [{"role": "user", "content": "Select evidence"}],
                      environ={"CURSOR_API_KEY": "test-key_test-value-for-unit-tests",
                               "SUBLLM_PROVIDER_ORDER": "cursor"})
    assert calls == ["gpt-5.6-sol", "grok-4.6"]
    assert result.provider == "cursor" and result.model == "grok-4.6"
    assert [a.outcome for a in result.attempts] == ["model_unavailable", "success"]


def test_cursor_worker_error_keeps_model_scope_only_for_exact_error_envelope(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from subllm.errors import CursorRunError

    valid = {"schema": "subllm.cursor-worker-error/v1", "error": "model_run_failed"}
    for payload, error_type in [(valid, CursorRunError), (valid | {"extra": "untrusted"}, CompletionError)]:
        process = SimpleNamespace(returncode=2,
                                  communicate=lambda payload=payload, **kwargs: (json.dumps(payload).encode(), None))
        monkeypatch.setattr(client_workers.subprocess, "Popen", lambda *args, process=process, **kwargs: process)
        with pytest.raises(error_type) as caught:
            client_workers._run_cursor_worker({}, timeout_seconds=1, cwd=tmp_path)
        assert type(caught.value) is error_type


def test_payment_required_uses_worker_classification_and_next_allowed_provider(monkeypatch) -> None:
    from urllib.error import HTTPError

    from subllm import openai_worker

    providers = []

    def reject_payment(request, **_kwargs):
        raise HTTPError(request.full_url, 402, "payment required", {}, None)

    def run_worker(request, **_kwargs):
        providers.append(request["provider"])
        if request["provider"] == "openrouter":
            return openai_worker._execute(request)
        return _worker_success("fallback")

    monkeypatch.setattr(openai_worker, "urlopen", reject_payment)
    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "onedev-agent", "code-edit", [{"role": "user", "content": "repair"}],
        timeout_seconds=20,
        environ={"SUBLLM_PROVIDER_ORDER": "openrouter,zai",
                 "ZAI_API_KEY": "id.secret", "OPENROUTER_API_KEY": "test-sk-or-v1-testkey"},
    )
    assert result.provider == "zai"
    assert providers == ["openrouter", "zai"]
    assert [attempt.outcome for attempt in result.attempts] == ["http_402", "success"]
    receipt = next(row for row in provider_health() if row.provider == "openrouter")
    assert receipt.reason == "http_402"


def test_truncated_reasoning_fails_over_to_next_provider(monkeypatch) -> None:
    from subllm import openai_worker

    providers = []

    class _TruncatedResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, size: int = -1) -> bytes:
            return json.dumps({
                "choices": [{
                    "message": {
                        "content": "",
                        "reasoning_content": "Long reasoning...",
                    },
                    "finish_reason": "length",
                }],
                "usage": {
                    "total_tokens": 64,
                    "completion_tokens_details": {"reasoning_tokens": 50},
                },
            }).encode("utf-8")

    def run_worker(request, **_kwargs):
        providers.append(request["provider"])
        if request["provider"] == "openrouter":
            return openai_worker._execute(request)
        return _worker_success("fallback")

    monkeypatch.setattr(openai_worker, "urlopen", lambda req, **_kw: _TruncatedResponse())
    monkeypatch.setattr(client_workers, "_run_openai_worker", run_worker)
    result = complete(
        "onedev-agent", "code-edit", [{"role": "user", "content": "repair"}],
        timeout_seconds=20,
        environ={"SUBLLM_PROVIDER_ORDER": "openrouter,zai",
                 "ZAI_API_KEY": "id.secret", "OPENROUTER_API_KEY": "test-sk-or-v1-testkey"},
    )
    assert result.provider == "zai"
    assert providers == ["openrouter", "zai"]
    assert [attempt.outcome for attempt in result.attempts] == ["truncated", "success"]
    receipt = next(row for row in provider_health() if row.provider == "openrouter")
    assert receipt.reason == "truncated"
    assert receipt.status == "degraded"


def test_complete_code_edit_slow_success_keeps_primary_healthy(monkeypatch, tmp_path) -> None:
    providers: list[str] = []
    now = [100.0]

    def fake_monotonic() -> float:
        return now[0]

    def slow_worker(request, **_kwargs):
        providers.append(request["provider"])
        now[0] += 15.0
        return _worker_success("patched")

    monkeypatch.setattr(client_routes.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(client_workers, "_run_openai_worker", slow_worker)
    env = {
        "SUBLLM_HEALTH_STATE_FILE": str(tmp_path / "codegen-health.json"),
        "SUBLLM_SLOW_RESPONSE_SECONDS": "10",
        "SUBLLM_PROVIDER_ORDER": "zai,openrouter",
        "ZAI_API_KEY": "id.secret",
        "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
    }

    first = complete("onedev-agent", "code-edit", [{"role": "user", "content": "patch"}],
                     timeout_seconds=60, environ=env)
    assert first.provider == "zai"
    assert first.degradation is None
    assert provider_health(environ=env)[0].status == "healthy"

    second = complete("onedev-agent", "code-edit", [{"role": "user", "content": "patch2"}],
                      timeout_seconds=60, environ=env)
    assert second.provider == "zai"
    assert second.degradation is None
    assert providers == ["zai", "zai"]


def test_complete_surfaces_slow_response_and_cooldown_fallback_degradation(monkeypatch, tmp_path) -> None:
    providers: list[str] = []
    now = [100.0]

    def fake_monotonic() -> float:
        return now[0]

    def worker(request, **_kwargs):
        providers.append(request["provider"])
        if request["provider"] == "zai":
            now[0] += 15.0
        else:
            now[0] += 0.2
        return _worker_success("ok")

    monkeypatch.setattr(client_routes.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(client_workers, "_run_openai_worker", worker)
    env = {
        "SUBLLM_HEALTH_STATE_FILE": str(tmp_path / "semantic-health.json"),
        "SUBLLM_SLOW_RESPONSE_SECONDS": "10",
        "SUBLLM_PROVIDER_ORDER": "zai,openrouter",
        "ZAI_API_KEY": "id.secret",
        "OPENROUTER_API_KEY": "test-sk-or-v1-testkey",
    }

    first = complete("todo2code", "semantic", [{"role": "user", "content": "classify"}],
                     timeout_seconds=60, environ=env)
    assert first.provider == "zai"
    assert first.degradation == "slow_response"
    zai = next(row for row in provider_health(environ=env) if row.provider == "zai")
    assert zai.status == "degraded" and zai.reason == "slow_response"

    second = complete("todo2code", "semantic", [{"role": "user", "content": "classify2"}],
                      timeout_seconds=60, environ=env)
    assert second.provider == "openrouter"
    assert second.degradation == "cooldown_fallback:zai"
    assert providers == ["zai", "openrouter"]
