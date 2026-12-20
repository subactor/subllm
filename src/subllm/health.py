from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .policy_config import ExecutionPolicyConfig
from .types import ResolvedRoute


@dataclass(frozen=True)
class ProviderHealthReceipt:
    provider: str
    status: str
    consecutive_failures: int
    cooldown_remaining_seconds: float
    last_latency_ms: int | None
    reason: str


@dataclass
class _ProviderHealth:
    consecutive_failures: int = 0
    cooldown_until: float = 0.0
    last_latency_ms: int | None = None
    reason: str = ""


_LOCK = threading.Lock()
_HEALTH: dict[str, _ProviderHealth] = {}
_FALLBACK_HEALTH: dict[Path, dict[str, _ProviderHealth]] = {}
_FALLBACK_LIMIT = 64
_STATE_SCHEMA = "subllm.provider-health/v1"
_STATE_FILE_ENV = "SUBLLM_HEALTH_STATE_FILE"
_PROVIDER = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_REASON = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
UNCREDITED_REASONS = frozenset({"http_401", "http_402", "http_403", "quota_exhausted"})
CODE_GENERATION_FUNCTIONS = frozenset({
    "autofix",
    "code-edit",
    "developer",
    "generate",
    "oql-generation",
    "process-editor",
    "program-generation",
    "refactor",
    "repair",
    "repair-plan",
    "repair-proposal",
    "voice-programming",
})
_SLOW_RESPONSE_OUTPUT_CHARS_PER_SECOND = 200.0


def effective_slow_response_seconds(
    policy: ExecutionPolicyConfig,
    *,
    function: str | None = None,
    output_chars: int = 0,
) -> float | None:
    """Return the slow-response cooldown threshold, or None for code-generation calls."""
    if isinstance(function, str) and function.strip().lower() in CODE_GENERATION_FUNCTIONS:
        return None
    extra = max(0, output_chars) / _SLOW_RESPONSE_OUTPUT_CHARS_PER_SECOND
    return policy.slow_response_seconds + extra


def response_output_chars(response: Any) -> int:
    """Estimate output size in characters from content, tool calls, and token usage."""
    content_len = len(getattr(response, "content", "") or "")
    tool_calls = getattr(response, "tool_calls", ()) or ()
    tool_len = sum(len(json.dumps(call, ensure_ascii=False, sort_keys=True, default=str)) for call in tool_calls)
    usage = getattr(response, "usage", None) or {}
    tokens = usage.get("completion_tokens")
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
        tokens = usage.get("output_tokens")
    token_chars = tokens * 4 if (isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0) else 0
    return max(content_len + tool_len, token_chars)


def success_degradation(
    receipt: Any,
    *,
    primary_provider: str | None = None,
    actual_provider: str | None = None,
    primary_attempted: bool = False,
) -> str | None:
    """Return a caller-facing degradation reason when a response was slowed or fell back."""
    if isinstance(receipt, ProviderHealthReceipt) and receipt.status == "degraded" and receipt.reason:
        return receipt.reason
    if (
        primary_provider is not None
        and actual_provider is not None
        and actual_provider != primary_provider
        and not primary_attempted
    ):
        return f"cooldown_fallback:{primary_provider}"
    return None


def _clock() -> float:
    # Cooldown deadlines cross process boundaries, so a monotonic value from
    # one process cannot be compared by the next CLI invocation.
    return time.time()


def _state_path(environ: Mapping[str, str] | None = None) -> Path:
    environment = os.environ if environ is None else {**os.environ, **environ}
    configured = environment.get(_STATE_FILE_ENV, "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_absolute():
            return candidate
    state_home = environment.get("XDG_STATE_HOME", "").strip()
    root = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return root / "subllm" / "provider-health.json"


def _bounded_state(payload: Any) -> dict[str, _ProviderHealth]:
    if not isinstance(payload, dict) or set(payload) != {"schema", "providers"}:
        return {}
    if payload.get("schema") != _STATE_SCHEMA or not isinstance(payload.get("providers"), dict):
        return {}
    result: dict[str, _ProviderHealth] = {}
    for provider, row in payload["providers"].items():
        if not isinstance(provider, str) or not _PROVIDER.fullmatch(provider):
            continue
        expected = {
            "consecutive_failures", "cooldown_until", "last_latency_ms", "reason",
        }
        if not isinstance(row, dict) or set(row) != expected:
            continue
        failures = row["consecutive_failures"]
        cooldown = row["cooldown_until"]
        latency = row["last_latency_ms"]
        reason = row["reason"]
        if (
            isinstance(failures, bool)
            or not isinstance(failures, int)
            or not 0 <= failures <= 1_000_000
            or isinstance(cooldown, bool)
            or not isinstance(cooldown, (int, float))
            or not 0 <= float(cooldown) <= 32_503_680_000
            or not (
                latency is None
                or (isinstance(latency, int) and not isinstance(latency, bool) and 0 <= latency <= 3_600_000)
            )
            or not isinstance(reason, str)
            or not (reason == "" or _REASON.fullmatch(reason))
        ):
            continue
        result[provider] = _ProviderHealth(
            consecutive_failures=failures,
            cooldown_until=float(cooldown),
            last_latency_ms=latency,
            reason=reason,
        )
    return result


def _read_state(path: Path) -> dict[str, _ProviderHealth]:
    try:
        return _bounded_state(json.loads(path.read_text(encoding="utf-8")))
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _write_state(path: Path, state: dict[str, _ProviderHealth]) -> None:
    payload = {
        "schema": _STATE_SCHEMA,
        "providers": {
            provider: {
                "consecutive_failures": entry.consecutive_failures,
                "cooldown_until": entry.cooldown_until,
                "last_latency_ms": entry.last_latency_ms,
                "reason": entry.reason,
            }
            for provider, entry in sorted(state.items())
            if _PROVIDER.fullmatch(provider)
        },
    }
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def _open_private_lock(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_CREAT, 0o600)


def _with_persisted_state(mutator=None, *, environ=None) -> dict[str, _ProviderHealth]:
    path = _state_path(environ)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = path.with_name(f"{path.name}.lock")
        # The file object is the only owner. A second close here could hit a
        # descriptor that another thread has opened in the meantime.
        with open(lock_path, "r+", opener=_open_private_lock) as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            state = _read_state(path)
            if mutator is not None:
                mutator(state)
                _write_state(path, state)
            _FALLBACK_HEALTH.pop(path, None)
            return state
    except OSError:
        # Provider health is a routing optimization, not an authority source.
        # A read-only or temporarily unavailable state directory must not make
        # every model route unusable.
        # Separate unavailable stores too: the last client's observed state
        # must not become another client's in-memory circuit breaker.
        state = {provider: _ProviderHealth(**vars(entry))
                 for provider, entry in _FALLBACK_HEALTH.get(path, {}).items()}
        if mutator is not None:
            mutator(state)
        _FALLBACK_HEALTH.pop(path, None)
        # Empty observation probes must not evict a real cooldown.
        if state:
            _FALLBACK_HEALTH[path] = state
        if len(_FALLBACK_HEALTH) > _FALLBACK_LIMIT:
            _FALLBACK_HEALTH.pop(next(iter(_FALLBACK_HEALTH)))
        return state


def _replace_memory(state: dict[str, _ProviderHealth]) -> None:
    _HEALTH.clear()
    _HEALTH.update({provider: _ProviderHealth(**vars(entry)) for provider, entry in state.items()})


def order_by_health(
    routes: tuple[ResolvedRoute, ...],
    *,
    now: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[ResolvedRoute, ...]:
    observed_at = _clock() if now is None else now
    with _LOCK:
        _replace_memory(_with_persisted_state(environ=environ))
        cooling = {
            provider: state.cooldown_until > observed_at
            for provider, state in _HEALTH.items()
        }
    # A cooldown is a circuit-breaker decision, not merely a preference hint.
    # Retrying a cooling provider from every short-lived CLI process defeats
    # the shared health projection and recreates the original timeout chain.
    # Malformed or unavailable state still reads as empty, so advisory health
    # can never create an indefinite lockout.
    return tuple(route for route in routes if not cooling.get(route.provider, False))


def order_with_last_resort(
    routes: tuple[ResolvedRoute, ...],
    *,
    now: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[ResolvedRoute, ...]:
    """Prefer healthy providers; when none remain, probe transiently cooling ones.

    The circuit breaker still hides a cooling provider while any healthy
    candidate exists, so short-lived processes do not recreate a timeout chain.
    When every candidate is cooling, failing the request without contacting
    anything would turn a transient fault into an outage.  Providers cooling
    for a transient reason (timeout, 5xx, rate limit) are then probed in the
    declared priority order.  Providers whose cooldown records an
    authentication, payment or permission refusal stay excluded: they cannot
    serve until credentials or credit change, and the attempt itself is bounded
    by the caller's ``max_attempts`` and deadline.
    """
    healthy = order_by_health(routes, now=now, environ=environ)
    if healthy or not routes:
        return healthy
    with _LOCK:
        _replace_memory(_with_persisted_state(environ=environ))
        refused = {
            provider
            for provider, state in _HEALTH.items()
            if state.reason in UNCREDITED_REASONS
        }
        failures = {
            provider: state.consecutive_failures
            for provider, state in _HEALTH.items()
        }
    probed = [route for route in routes if route.provider not in refused]
    return tuple(
        route
        for _idx, route in sorted(
            enumerate(probed),
            key=lambda pair: (failures.get(pair[1].provider, 0), pair[0]),
        )
    )


def record_failure(
    provider: str,
    *,
    reason: str,
    latency_seconds: float,
    policy: ExecutionPolicyConfig,
    now: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> None:
    observed_at = _clock() if now is None else now
    bounded_reason = reason if _REASON.fullmatch(reason) else "provider_error"
    is_uncredited = bounded_reason in UNCREDITED_REASONS
    with _LOCK:
        def update(state: dict[str, _ProviderHealth]) -> None:
            entry = state.setdefault(provider, _ProviderHealth())
            entry.consecutive_failures += 1
            entry.last_latency_ms = max(0, min(3_600_000, round(latency_seconds * 1000)))
            entry.reason = bounded_reason
            if is_uncredited:
                entry.cooldown_until = observed_at + policy.uncredited_cooldown_seconds
            elif entry.consecutive_failures >= policy.failure_threshold:
                backoff_steps = min(10, entry.consecutive_failures - policy.failure_threshold)
                max_cooldown = max(policy.cooldown_seconds, policy.uncredited_cooldown_seconds)
                backoff_seconds = min(max_cooldown, policy.cooldown_seconds * (2 ** backoff_steps))
                entry.cooldown_until = observed_at + backoff_seconds

        _replace_memory(_with_persisted_state(update, environ=environ))


def record_success(
    provider: str,
    *,
    latency_seconds: float,
    policy: ExecutionPolicyConfig,
    now: float | None = None,
    environ: Mapping[str, str] | None = None,
    function: str | None = None,
    output_chars: int = 0,
) -> ProviderHealthReceipt:
    """Record a successful completion and return the updated provider health receipt."""
    observed_at = _clock() if now is None else now
    threshold = effective_slow_response_seconds(policy, function=function, output_chars=output_chars)
    with _LOCK:
        def update(state: dict[str, _ProviderHealth]) -> None:
            entry = state.setdefault(provider, _ProviderHealth())
            entry.consecutive_failures = 0
            entry.last_latency_ms = max(0, min(3_600_000, round(latency_seconds * 1000)))
            if threshold is not None and latency_seconds >= threshold:
                entry.cooldown_until = observed_at + policy.cooldown_seconds
                entry.reason = "slow_response"
            else:
                entry.cooldown_until = 0.0
                entry.reason = ""

        persisted = _with_persisted_state(update, environ=environ)
        _replace_memory(persisted)
        entry = persisted[provider]
        return ProviderHealthReceipt(
            provider=provider,
            status="degraded" if entry.cooldown_until > observed_at else "healthy",
            consecutive_failures=entry.consecutive_failures,
            cooldown_remaining_seconds=max(0.0, entry.cooldown_until - observed_at),
            last_latency_ms=entry.last_latency_ms,
            reason=entry.reason,
        )


def provider_health(*, now: float | None = None,
                    environ: Mapping[str, str] | None = None) -> tuple[ProviderHealthReceipt, ...]:
    """Observe the caller's health store, defaulting to the process environment."""
    observed_at = _clock() if now is None else now
    with _LOCK:
        _replace_memory(_with_persisted_state(environ=environ))
        return tuple(
            ProviderHealthReceipt(
                provider=provider,
                status="degraded" if state.cooldown_until > observed_at else "healthy",
                consecutive_failures=state.consecutive_failures,
                cooldown_remaining_seconds=max(0.0, state.cooldown_until - observed_at),
                last_latency_ms=state.last_latency_ms,
                reason=state.reason,
            )
            for provider, state in sorted(_HEALTH.items())
        )


def reset_provider_health(*, environ: Mapping[str, str] | None = None) -> None:
    with _LOCK:
        _HEALTH.clear()
        path = _state_path(environ)
        _FALLBACK_HEALTH.pop(path, None)
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


__all__ = [
    "CODE_GENERATION_FUNCTIONS",
    "ProviderHealthReceipt",
    "effective_slow_response_seconds",
    "provider_health",
    "reset_provider_health",
    "response_output_chars",
    "success_degradation",
]
