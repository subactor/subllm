"""Quota recovery for configured model classes, shared by API and route consumers.

SUBLLM_ADAPTIVE_POLICY points to operator-owned JSON, for example::

    {"classes": {"fast": ["gpt-5.6-luna"],
                 "strong": ["gemini-3.1-pro-high"], "any": ["cursor-auto"]},
     "aliases": {"external-pro": "strong"},
     "routes": {"validator-agent/direct-pr-review": "strong"}}

Classes are operator requirements, not measured benchmark equivalence. A lower
class never satisfies a higher one; unknown/Auto models only satisfy ``any``.
Only declared models with enabled, credential-ready transports are attempted.
Ordinary requests use the first working compatible route by policy priority,
without speculative probes. Per-model observations and shared provider health
skip known failures until their bounded cooldown expires.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path

from .client_types import CompletionAttempt, _RetryableAttemptError
from .errors import PROVIDER_CHAIN_EXHAUSTED_CODE, CompletionError
from .health import (
    order_with_last_resort,
    provider_health,
    record_failure,
    record_success,
    response_output_chars,
    success_degradation,
)

LEVELS = {"any": 0, "fast": 1, "balanced": 2, "strong": 3}


def policy(environ=None):
    env = os.environ if environ is None else environ
    path = env.get("SUBLLM_ADAPTIVE_POLICY")
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text())
        classes = data["classes"]
        if not isinstance(classes, dict) or not classes:
            raise ValueError()
        seen = set()
        for tier, models in classes.items():
            if tier not in LEVELS or not isinstance(models, list):
                raise ValueError()
            for model in models:
                if not isinstance(model, str) or not model or model in seen:
                    raise ValueError()
                seen.add(model)
        for name in ("aliases", "routes"):
            if not isinstance(data.get(name, {}), dict):
                raise ValueError()
            if any(not isinstance(k, str) or v not in LEVELS for k, v in data.get(name, {}).items()):
                raise ValueError()
        for key, default in (("probe_timeout", 60), ("sweep_budget", 180), ("ttl", 900), ("sweep_interval", 300)):
            value = data.setdefault(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError()
        data["state"] = env.get("SUBLLM_ADAPTIVE_STATE", str(Path(path).with_suffix(".sqlite3")))
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CompletionError("invalid adaptive routing policy", diagnostic_code="SUBLLM-ADAPTIVE-POLICY") from exc


def requested_class(config, model):
    if model in config.get("aliases", {}):
        return config["aliases"][model]
    return next((tier for tier, models in config["classes"].items() if model in models), None)


def failure_kind(exc):
    if isinstance(exc, _RetryableAttemptError):
        return exc.outcome
    code = getattr(exc, "diagnostic_code", "") or ""
    if code.endswith("HTTP-402"):
        return "http_402"
    if code.endswith(("HTTP-429", "QUOTA")):
        return "http_429"
    if code.endswith(("TIMEOUT", "FAILED", "UNAVAILABLE")):
        return "provider_unavailable"
    return None


@contextmanager
def _connect(config):
    path = Path(config["state"]).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Create privately before sqlite opens it. No prompts or credentials stored.
    # Closing any descriptor of an existing database drops this process's SQLite locks.
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    db = sqlite3.connect(path, timeout=2)
    db.execute(
        "CREATE TABLE IF NOT EXISTS availability (provider TEXT, model TEXT, format TEXT, status TEXT, "
        "observed REAL, latency REAL, PRIMARY KEY(provider,model,format))"
    )
    db.execute("CREATE TABLE IF NOT EXISTS sweeps (format TEXT PRIMARY KEY, started REAL)")
    try:
        with db:
            yield db
    finally:
        db.close()


def _key(route, fmt):
    return route.provider, route.model, fmt


def _save(config, route, fmt, status, duration):
    try:
        with _connect(config) as db:
            db.execute(
                "INSERT OR REPLACE INTO availability VALUES (?,?,?,?,?,?)",
                (*_key(route, fmt), status, time.time(), duration),
            )
    except (OSError, sqlite3.Error):
        pass  # Health observations must not prevent an otherwise valid request.


def _observations(config, fmt):
    try:
        with _connect(config) as db:
            return {
                (p, m): (s, latency, observed)
                for p, m, s, latency, observed in db.execute(
                    "SELECT provider,model,status,latency,observed FROM availability WHERE format=? AND observed>?",
                    (fmt, time.time() - config["ttl"]),
                )
            }
    except (OSError, sqlite3.Error):
        return {}


def _recovered_timeouts(eligible, attempted, observed, execution, environ):
    """Use a real request after the provider's timeout backoff has elapsed.

    A cached model failure can live longer than the provider cooldown. Require
    evidence of recovery from a timeout on that provider. Missing health data,
    refusals and model-only errors keep their normal observation lifetime.
    """
    cutoff = time.time() - execution.cooldown_seconds
    waiting = [
        r for r in eligible
        if (r.provider, r.model) not in attempted
        and (failure := observed.get((r.provider, r.model))) is not None
        and failure[0] == "timeout"
        and failure[2] <= cutoff
    ]
    if not waiting:
        return []
    recovered = {
        receipt.provider
        for receipt in provider_health(environ=environ)
        if receipt.status == "healthy" and receipt.reason == "timeout"
        and receipt.consecutive_failures >= execution.failure_threshold
    }
    return [r for r in waiting if r.provider in recovered]


def _recheckable_text(eligible, observed, execution, environ):
    """A bad answer can be specific to the previous prompt. Require a clean account."""
    cutoff = time.time() - execution.cooldown_seconds
    waiting = [
        r for r in eligible
        if (failure := observed.get((r.provider, r.model))) is not None
        and failure[0] == "invalid_response" and failure[2] <= cutoff
    ]
    if not waiting:
        return []
    healthy = {
        receipt.provider for receipt in provider_health(environ=environ)
        if receipt.status == "healthy" and not receipt.reason and receipt.consecutive_failures == 0
    }
    return [r for r in waiting if r.provider in healthy]


def _claim_text_recheck(config, route, observed_at):
    """Only one caller may reuse this exact failure. Keep the original expiry on crash."""
    try:
        with _connect(config) as db:
            return db.execute(
                "UPDATE availability SET status='invalid_response_retried' "
                "WHERE provider=? AND model=? AND format='text' AND status='invalid_response' AND observed=?",
                (route.provider, route.model, observed_at),
            ).rowcount == 1
    except (OSError, sqlite3.Error):
        return False


def _claim_sweep(config, fmt):
    try:
        with _connect(config) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT started FROM sweeps WHERE format=?", (fmt,)).fetchone()
            if row and time.time() - row[0] < max(config["sweep_interval"], config["sweep_budget"]):
                return False
            db.execute("INSERT OR REPLACE INTO sweeps VALUES (?,?)", (fmt, time.time()))
            return True
    except (OSError, sqlite3.Error):
        return False  # Cannot coordinate a sweep: ordinary bounded failover still works.


def _compatible(route, messages, fmt):
    if fmt == "json_schema" and route.transport == "cursor-cli":
        return False
    nontext = any(
        isinstance(m.get("content"), list) and any(p.get("type") != "text" for p in m["content"]) for m in messages
    )
    if nontext:
        from .policy import MODELS

        spec = MODELS.get(route.model)
        return bool(spec and spec.vision and route.transport == "openai-compatible")
    return True


def _check_response(response, fmt):
    if not response.content.strip():
        raise _RetryableAttemptError("empty provider response", outcome="invalid_response", provider_level=False)
    if fmt in {"json_object", "json_schema"}:
        try:
            value = json.loads(response.content)
        except ValueError as exc:
            raise _RetryableAttemptError(
                "provider returned invalid JSON", outcome="invalid_response", provider_level=False
            ) from exc
        if fmt == "json_object" and not isinstance(value, dict):
            raise _RetryableAttemptError(
                "provider returned a non-object JSON response", outcome="invalid_response", provider_level=False
            )


def execute(
    config,
    requested,
    messages,
    *,
    build_routes,
    invoke,
    timeout_seconds,
    response_format=None,
    request_id=None,
    cwd=None,
    environ=None,
    minimum_class=None,
    function=None,
):
    """Use actual requests in compatible-class priority order, sharing cooldowns.

    Budget failures are cached across models and processes through the existing
    provider health store. No balance query or availability sweep is required.
    Each call retains its attempt and wall-clock limits.
    """
    tier = requested_class(config, requested)
    if tier is None:
        raise CompletionError("requested model has no declared replacement class")
    if minimum_class is not None:
        if minimum_class not in LEVELS:
            raise CompletionError("unknown required model class")
        if LEVELS[minimum_class] > LEVELS[tier]:
            tier = minimum_class
    fmt = (response_format or {}).get("type", "text")
    if not messages or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise CompletionError("messages and a positive finite timeout are required")
    from .policy_config import load_policy_config

    execution = load_policy_config(environ=environ).execution
    deadline = time.monotonic() + timeout_seconds
    catalog = {m: LEVELS[t] for t, models in config["classes"].items() for m in models}
    pool = []
    for model in catalog:
        pool.extend(r for r in build_routes(model) if _compatible(r, messages, fmt))
    # A builder can expose the same provider/model from several aliases.
    pool = list({(r.provider, r.model): r for r in pool}.values())
    eligible = [r for r in pool if catalog[r.model] >= LEVELS[tier]]
    if not eligible:
        raise CompletionError(
            "no enabled provider meets the requested model class", diagnostic_code="SUBLLM-NO-EQUIVALENT-MODEL"
        )
    attempts = []
    attempted = set()
    while len(attempts) < (execution.max_attempts if execution.failover_enabled else 1):
        observed = _observations(config, fmt)
        candidates = [
            r
            for r in eligible
            if (r.provider, r.model) not in attempted and observed.get((r.provider, r.model), ("ok", 0))[0] == "ok"
        ]
        candidates = list(order_with_last_resort(tuple(candidates), environ=environ))
        if not candidates and execution.failover_enabled:
            candidates = _recovered_timeouts(eligible, attempted, observed, execution, environ)
        recheck = (
            not candidates and not attempted and execution.failover_enabled and fmt == "text"
            and all(isinstance(m.get("content"), str) for m in messages)
        )
        if recheck:
            candidates = _recheckable_text(eligible, observed, execution, environ)

        def rank(r, observed=observed):
            status = observed.get((r.provider, r.model))
            return (
                catalog[r.model] - LEVELS[tier] if tier != "any" else 0,
                r.priority,
                0 if r.model == requested else 1,
                status[1] if status else float("inf"),
            )

        candidates.sort(key=rank)
        remaining = deadline - time.monotonic()
        if not candidates or remaining <= 0:
            break
        route = candidates[0]
        if recheck:
            if not _claim_text_recheck(config, route, observed[(route.provider, route.model)][2]):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
        attempted.add((route.provider, route.model))
        started = time.monotonic()
        try:
            from .policy_config import resolve_attempt_timeout

            budget = resolve_attempt_timeout(
                route.provider, route.wire_model, default=execution.attempt_timeout_seconds, environ=environ
            )
            response = invoke(
                route,
                messages,
                timeout_seconds=min(remaining, budget),
                response_format=response_format,
                request_id=request_id,
                cwd=cwd or Path.cwd(),
            )
            _check_response(response, fmt)
        except CompletionError as exc:
            kind = failure_kind(exc)
            if kind is None:
                raise
            duration = time.monotonic() - started
            # Task-specific rejection is not a global availability observation:
            # another prompt on this model may satisfy its own contract.
            provider_level = getattr(exc, "provider_level", kind in {"http_401", "http_402", "http_403"})
            if kind != "quality_rejected":
                # Another model on this account may have its own provider timeout.
                status = "model_timeout" if kind == "timeout" and not provider_level else kind
                if recheck and kind == "invalid_response":
                    status = "invalid_response_retried"
                _save(config, route, fmt, status, duration)
            attempts.append(CompletionAttempt(route.provider, route.wire_model, kind, round(duration * 1000)))
            if provider_level:
                record_failure(route.provider, reason=kind, latency_seconds=duration,
                               policy=execution, environ=environ)
            continue
        duration = time.monotonic() - started
        _save(config, route, fmt, "ok", duration)
        health_receipt = record_success(
            route.provider,
            latency_seconds=duration,
            policy=execution,
            environ=environ,
            function=function,
            output_chars=response_output_chars(response),
        )
        attempts.append(CompletionAttempt(route.provider, route.wire_model, "success", round(duration * 1000)))
        degradation = success_degradation(health_receipt)
        return replace(response, attempts=tuple(attempts), degradation=degradation)
    summary = ", ".join(f"{a.provider}/{a.model}:{a.outcome}" for a in attempts) or "cached cooldown or elapsed budget"
    raise CompletionError(
        f"no available class-compatible working API/model within the request budget: {summary}",
        diagnostic_code=PROVIDER_CHAIN_EXHAUSTED_CODE,
    )


def _sweep(config, pool, attempted, fmt, response_format, invoke, deadline, cwd):
    candidates = [r for r in pool if (r.provider, r.model) not in attempted]
    stop = time.monotonic() + min(config["sweep_budget"], max(0, deadline - time.monotonic()) / 2)
    prompt = [
        {
            "role": "user",
            "content": (
                "Availability test. Return a minimal valid response matching the requested format. "
                'For JSON object return {"ok":true}.'
            ),
        }
    ]
    for index, route in enumerate(candidates):
        remaining = stop - time.monotonic()
        if remaining <= 0:
            break
        start = time.monotonic()
        try:
            result = invoke(
                route,
                prompt,
                timeout_seconds=min(config["probe_timeout"], remaining / (len(candidates) - index)),
                response_format=response_format,
                request_id=None,
                cwd=cwd or Path.cwd(),
            )
            _check_response(result, fmt)
            status = "ok"
        except Exception as exc:
            status = failure_kind(exc) or "probe_failed"
        _save(config, route, fmt, status, time.monotonic() - start)
