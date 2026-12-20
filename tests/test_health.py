from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from subllm import (
    ExecutionPolicyConfig,
    available_routes,
    provider_health,
    reset_provider_health,
)
from subllm.health import order_by_health, order_with_last_resort, record_failure, record_success

_POLICY = ExecutionPolicyConfig(
    failover_enabled=True,
    attempt_timeout_seconds=12.0,
    slow_response_seconds=10.0,
    cooldown_seconds=60.0,
    failure_threshold=1,
    max_attempts=6,
)


def _routes():
    return available_routes(
        "todo2code",
        "semantic",
        environ={
            "ZAI_API_KEY": "id.secret",
            "OPENROUTER_API_KEY": "test-openrouter-key",
        },
    )


def test_exhausted_quota_is_not_a_transient_last_resort(tmp_path):
    env = {"SUBLLM_HEALTH_STATE_FILE": str(tmp_path / "quota.json")}
    routes = _routes()
    for route in routes:
        record_failure(route.provider, reason="quota_exhausted", latency_seconds=0.5,
                       policy=_POLICY, now=100, environ=env)
    assert order_with_last_resort(routes, now=101, environ=env) == ()
    assert all(r.cooldown_remaining_seconds > 60 for r in provider_health(now=101, environ=env))


def test_explicit_environment_isolates_persisted_health_and_reset(tmp_path):
    first = {"SUBLLM_HEALTH_STATE_FILE": str(tmp_path / "first.json")}
    second = {"SUBLLM_HEALTH_STATE_FILE": str(tmp_path / "second.json")}
    record_failure("zai", reason="http_402", latency_seconds=0.5,
                   policy=_POLICY, now=100.0, environ=first)

    assert order_by_health(_routes(), now=101.0, environ=first)[0].provider == "openrouter"
    assert order_by_health(_routes(), now=101.0, environ=second)[0].provider == "zai"
    assert provider_health(now=101.0, environ=second) == ()
    record_success("openrouter", latency_seconds=0.1, policy=_POLICY,
                   now=102.0, environ=second)
    reset_provider_health(environ=second)
    assert not (tmp_path / "second.json").exists()
    receipt = provider_health(now=103.0, environ=first)[0]
    assert receipt.provider == "zai" and receipt.reason == "http_402"


def test_unavailable_stores_keep_separate_in_memory_cooldowns(tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("unavailable store")
    first = {"SUBLLM_HEALTH_STATE_FILE": str(blocker / "first.json")}
    second = {"SUBLLM_HEALTH_STATE_FILE": str(blocker / "second.json")}
    record_failure("zai", reason="timeout", latency_seconds=12,
                   policy=_POLICY, now=100.0, environ=first)
    assert provider_health(now=101.0, environ=second) == ()
    record_failure("openrouter", reason="http_402", latency_seconds=0.5,
                   policy=_POLICY, now=101.0, environ=second)
    assert [r.provider for r in provider_health(now=102.0, environ=first)] == ["zai"]
    assert [r.provider for r in provider_health(now=102.0, environ=second)] == ["openrouter"]
    assert order_by_health(_routes(), now=161.0, environ=first)[0].provider == "zai"
    reset_provider_health(environ=first)
    assert provider_health(now=102.0, environ=first) == ()
    assert provider_health(now=102.0, environ=second)[0].reason == "http_402"


def test_explicit_health_store_survives_a_fresh_process(tmp_path):
    isolated = tmp_path / "caller-health.json"
    script = """
import sys
from subllm import ExecutionPolicyConfig
from subllm.health import record_failure
record_failure('zai', reason='timeout', latency_seconds=12.0,
    policy=ExecutionPolicyConfig(True, 12.0, 10.0, 60.0, 1, 6), now=100.0,
    environ={'SUBLLM_HEALTH_STATE_FILE': sys.argv[1]})
"""
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    subprocess.run([sys.executable, "-c", script, str(isolated)],
                   check=True, env=environment, timeout=10)
    assert provider_health(now=101.0) == ()
    caller = {"SUBLLM_HEALTH_STATE_FILE": str(isolated)}
    assert order_by_health(_routes(), now=101.0, environ=caller)[0].provider == "openrouter"
    assert order_by_health(_routes(), now=161.0, environ=caller)[0].provider == "zai"


def test_empty_unavailable_store_probes_do_not_forget_a_cooldown(tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("unavailable store")
    caller = {"SUBLLM_HEALTH_STATE_FILE": str(blocker / "caller.json")}
    record_failure("zai", reason="timeout", latency_seconds=12,
                   policy=_POLICY, now=100.0, environ=caller)
    for index in range(100):
        empty = {"SUBLLM_HEALTH_STATE_FILE": str(blocker / f"probe-{index}.json")}
        assert provider_health(now=101.0, environ=empty) == ()
    assert provider_health(now=102.0, environ=caller)[0].reason == "timeout"


def test_explicit_state_home_overrides_the_process_health_path(tmp_path):
    caller = {"SUBLLM_HEALTH_STATE_FILE": "", "XDG_STATE_HOME": str(tmp_path / "caller")}
    record_failure("zai", reason="timeout", latency_seconds=12,
                   policy=_POLICY, now=100.0, environ=caller)
    assert (tmp_path / "caller/subllm/provider-health.json").exists()
    assert provider_health(now=101.0) == ()
    assert provider_health(now=101.0, environ=caller)[0].reason == "timeout"


def test_provider_recovers_to_policy_order_after_cooldown() -> None:
    routes = _routes()
    assert routes[0].provider == "zai"
    record_failure(
        "zai",
        reason="timeout",
        latency_seconds=12.0,
        policy=_POLICY,
        now=100.0,
    )

    assert order_by_health(routes, now=101.0)[0].provider == "openrouter"
    assert order_by_health(routes, now=161.0)[0].provider == "zai"


def test_uncredited_failure_applies_extended_cooldown_immediately() -> None:
    routes = _routes()
    assert routes[0].provider == "zai"
    record_failure(
        "zai",
        reason="http_402",
        latency_seconds=0.5,
        policy=_POLICY,
        now=100.0,
    )

    # Cooldown should be 3600s (uncredited_cooldown_seconds) immediately on first failure
    assert order_by_health(routes, now=101.0)[0].provider == "openrouter"
    assert order_by_health(routes, now=3699.0)[0].provider == "openrouter"
    assert order_by_health(routes, now=3701.0)[0].provider == "zai"

    receipt = next(item for item in provider_health(now=101.0) if item.provider == "zai")
    assert receipt.status == "degraded"
    assert receipt.reason == "http_402"
    assert round(receipt.cooldown_remaining_seconds) == 3599


def test_cooling_providers_are_not_retried_by_the_next_process() -> None:
    routes = _routes()
    record_failure(
        "zai",
        reason="timeout",
        latency_seconds=12.0,
        policy=_POLICY,
        now=100.0,
    )
    record_failure(
        "openrouter",
        reason="timeout",
        latency_seconds=12.0,
        policy=_POLICY,
        now=100.0,
    )

    assert order_by_health(routes, now=101.0) == ()
    assert [route.provider for route in order_by_health(routes, now=161.0)] == [
        "zai",
        "zai",
        "zai",
        "openrouter",
    ]


def test_slow_success_is_returned_but_marks_provider_degraded() -> None:
    record_success("zai", latency_seconds=10.5, policy=_POLICY, now=100.0)

    receipt = next(item for item in provider_health(now=101.0) if item.provider == "zai")
    assert receipt.status == "degraded"
    assert receipt.reason == "slow_response"
    assert receipt.last_latency_ms == 10_500


def test_provider_cooldown_survives_a_fresh_completion_process() -> None:
    script = """
from subllm import ExecutionPolicyConfig
from subllm.health import record_failure
record_failure(
    'zai', reason='timeout', latency_seconds=30.0,
    policy=ExecutionPolicyConfig(True, 30.0, 20.0, 60.0, 1, 6), now=100.0,
)
"""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    subprocess.run([sys.executable, "-c", script], check=True, env=environment)

    routes = _routes()
    assert order_by_health(routes, now=101.0)[0].provider == "openrouter"
    assert order_by_health(routes, now=161.0)[0].provider == "zai"


def test_persisted_health_is_secret_free_and_recovers_from_malformed_state(
    monkeypatch,
    tmp_path: Path,
) -> None:
    state_file = tmp_path / "shared-health.json"
    monkeypatch.setenv("SUBLLM_HEALTH_STATE_FILE", str(state_file))
    state_file.write_text('{"not":"the schema"}\n', encoding="utf-8")

    record_failure(
        "zai",
        reason="credential.value.must.not.persist",
        latency_seconds=12.0,
        policy=_POLICY,
        now=100.0,
    )

    payload = json.loads(state_file.read_text(encoding="utf-8"))
    assert payload == {
        "schema": "subllm.provider-health/v1",
        "providers": {
            "zai": {
                "consecutive_failures": 1,
                "cooldown_until": 160.0,
                "last_latency_ms": 12000,
                "reason": "provider_error",
            },
        },
    }
    assert state_file.stat().st_mode & 0o777 == 0o600


def test_concurrent_processes_serialize_provider_failure_updates(tmp_path: Path, monkeypatch) -> None:
    state_file = tmp_path / "concurrent-health.json"
    monkeypatch.setenv("SUBLLM_HEALTH_STATE_FILE", str(state_file))
    script = """
from subllm import ExecutionPolicyConfig
from subllm.health import record_failure
record_failure(
    'zai', reason='timeout', latency_seconds=1.0,
    policy=ExecutionPolicyConfig(True, 30.0, 20.0, 60.0, 1, 6), now=100.0,
)
"""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    processes = [
        subprocess.Popen([sys.executable, "-c", script], env=environment)
        for _ in range(6)
    ]
    assert [process.wait(timeout=10) for process in processes] == [0] * 6

    payload = json.loads(state_file.read_text(encoding="utf-8"))
    assert payload["providers"]["zai"]["consecutive_failures"] == 6


def test_last_resort_keeps_breaker_while_a_healthy_provider_exists() -> None:
    routes = _routes()
    record_failure("zai", reason="timeout", latency_seconds=12.0, policy=_POLICY, now=100.0)

    assert {route.provider for route in order_with_last_resort(routes, now=101.0)} == {"openrouter"}


def test_last_resort_probes_transient_cooldowns_in_priority_order() -> None:
    routes = _routes()
    for provider in ("zai", "openrouter"):
        record_failure(provider, reason="timeout", latency_seconds=12.0, policy=_POLICY, now=100.0)

    assert order_by_health(routes, now=101.0) == ()
    assert order_with_last_resort(routes, now=101.0) == routes


def test_last_resort_never_probes_credit_or_credential_refusals() -> None:
    routes = _routes()
    record_failure("zai", reason="timeout", latency_seconds=12.0, policy=_POLICY, now=100.0)
    record_failure("openrouter", reason="http_402", latency_seconds=0.5, policy=_POLICY, now=100.0)

    probed = order_with_last_resort(routes, now=101.0)
    assert probed and {route.provider for route in probed} == {"zai"}

    record_failure("zai", reason="http_401", latency_seconds=0.5, policy=_POLICY, now=102.0)
    assert order_with_last_resort(routes, now=103.0) == ()


def test_repeated_transient_failures_apply_capped_exponential_cooldown_backoff() -> None:
    policy = ExecutionPolicyConfig(
        failover_enabled=True,
        attempt_timeout_seconds=12.0,
        slow_response_seconds=10.0,
        cooldown_seconds=60.0,
        failure_threshold=1,
        max_attempts=6,
        uncredited_cooldown_seconds=240.0,
    )
    record_failure("zai", reason="http_429", latency_seconds=0.5, policy=policy, now=100.0)
    assert round(provider_health(now=100.0)[0].cooldown_remaining_seconds) == 60

    record_failure("zai", reason="http_429", latency_seconds=0.5, policy=policy, now=160.0)
    assert round(provider_health(now=160.0)[0].cooldown_remaining_seconds) == 120

    record_failure("zai", reason="http_429", latency_seconds=0.5, policy=policy, now=280.0)
    assert round(provider_health(now=280.0)[0].cooldown_remaining_seconds) == 240

    # Must stay capped at uncredited_cooldown_seconds even after many failures
    record_failure("zai", reason="http_429", latency_seconds=0.5, policy=policy, now=520.0)
    assert round(provider_health(now=520.0)[0].cooldown_remaining_seconds) == 240

    record_success("zai", latency_seconds=0.2, policy=policy, now=521.0)
    receipt = provider_health(now=521.0)[0]
    assert receipt.status == "healthy"
    assert receipt.consecutive_failures == 0
    assert receipt.cooldown_remaining_seconds == 0.0


def test_last_resort_prefers_fewer_consecutive_failures_over_thrashing_providers() -> None:
    routes = _routes()
    # First provider in policy order ("zai") fails repeatedly; second ("openrouter") fails once.
    for offset in range(4):
        record_failure("zai", reason="http_429", latency_seconds=0.5, policy=_POLICY, now=100.0 + offset)
    record_failure("openrouter", reason="timeout", latency_seconds=12.0, policy=_POLICY, now=105.0)

    probed = order_with_last_resort(routes, now=106.0)
    assert [route.provider for route in probed] == ["openrouter", "zai", "zai", "zai"]


@pytest.mark.parametrize("function", ["code-edit", "repair", "generate", "refactor"])
def test_slow_success_for_code_generation_function_does_not_cooldown_provider(function: str) -> None:
    receipt = record_success(
        "zai",
        latency_seconds=90.0,
        policy=_POLICY,
        now=100.0,
        function=function,
    )

    assert receipt.status == "healthy"
    assert receipt.reason == ""
    assert receipt.cooldown_remaining_seconds == 0.0
    assert order_by_health(_routes(), now=101.0)[0].provider == "zai"


def test_slow_success_scales_threshold_with_output_chars() -> None:
    scaled = record_success(
        "zai",
        latency_seconds=25.0,
        policy=_POLICY,
        now=100.0,
        function="chat",
        output_chars=4000,
    )
    assert scaled.status == "healthy"
    assert scaled.reason == ""
    assert scaled.cooldown_remaining_seconds == 0.0

    tiny = record_success(
        "zai",
        latency_seconds=25.0,
        policy=_POLICY,
        now=100.0,
        function="chat",
        output_chars=100,
    )
    assert tiny.status == "degraded"
    assert tiny.reason == "slow_response"
    assert tiny.cooldown_remaining_seconds == 60.0
