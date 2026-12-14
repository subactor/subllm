from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .client_types import CompletionResponse, _RetryableAttemptError
from .client_vision import _message_text
from .errors import (
    CURSOR_WORKER_TIMEOUT_CODE,
    CompletionError,
    CursorRunError,
)
from .interaction_context import ACTIVE_ARCHIVE
from .types import ResolvedRoute
from .worker_lifetime import owned_communicate, worker_environment

MAX_CURSOR_WORKER_RESULT_BYTES = 1_000_000
MAX_OPENAI_WORKER_RESULT_BYTES = 1_000_000


def _terminate_worker_process_group(process):
    from .worker_lifetime import stop_group
    stop_group(process)


def _run_cursor_worker(
    request: Mapping[str, Any],
    *,
    timeout_seconds: float,
    cwd: Path,
) -> Mapping[str, Any]:
    encoded = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    process = subprocess.Popen(  # noqa: S603 - fixed interpreter/module invocation
        [sys.executable, "-m", "subllm.cursor_worker"],
        cwd=str(cwd),
        env=worker_environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        output, _ = owned_communicate(process, encoded, timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        _terminate_worker_process_group(process)
        raise CompletionError(
            f"Cursor SDK worker timed out after {timeout_seconds:g}s",
            diagnostic_code=CURSOR_WORKER_TIMEOUT_CODE,
        ) from exc
    if process.returncode != 0:
        if len(output) <= MAX_CURSOR_WORKER_RESULT_BYTES:
            try:
                failure = json.loads(output.decode('utf-8'))
            except (ValueError, UnicodeError):
                failure = None
            if failure == {'schema': 'subllm.cursor-worker-error/v1', 'error': 'model_run_failed'}:
                raise CursorRunError('Cursor SDK model run failed')
        raise CompletionError("Cursor SDK worker failed")
    if len(output) > MAX_CURSOR_WORKER_RESULT_BYTES:
        raise CompletionError("Cursor SDK worker result exceeds 1000000 bytes")
    try:
        result = json.loads(output.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CompletionError("Cursor SDK worker returned invalid JSON") from exc
    if not isinstance(result, Mapping) or set(result) != {
        "schema", "status", "content", "usage", "finish_reason", "run_id",
    }:
        raise CompletionError("Cursor SDK worker returned an invalid result")
    if result.get("schema") != "subllm.cursor-worker-result/v1" or result.get("status") != "SUCCESS":
        raise CompletionError("Cursor SDK worker did not return success")
    if not isinstance(result.get("content"), str) or not result["content"]:
        raise CompletionError("Cursor SDK worker returned empty content")
    if not isinstance(result.get("usage"), Mapping):
        raise CompletionError("Cursor SDK worker returned invalid usage")
    return result


def _complete_cursor(
    route: ResolvedRoute,
    messages: Sequence[Mapping[str, Any]],
    *,
    timeout_seconds: float,
    cwd: Path,
) -> CompletionResponse:
    """Execute Cursor in a bounded process group without tools or shell access."""
    cursor = route.cursor_sdk_kwargs()
    result = _run_cursor_worker(
        {
            "schema": "subllm.cursor-worker-request/v1",
            "model": cursor["model"],
            "api_key": cursor["api_key"],
            "cwd": str(cwd),
            "name": f"subllm-{route.application}-{route.function}",
            "prompt": _message_text(messages),
        },
        timeout_seconds=timeout_seconds,
        cwd=cwd,
    )
    return CompletionResponse(
        content=str(result["content"]),
        provider=route.provider,
        model=route.wire_model,
        usage=dict(result["usage"]),
        finish_reason=str(result["finish_reason"]),
        raw={
            "transport": "cursor-sdk",
            "run_id": str(result["run_id"]),
            "status": "finished",
        },
    )


def api_worker_request(
    route: ResolvedRoute,
    messages: Sequence[Mapping[str, Any]],
    *,
    timeout_seconds: float,
    request_id: str | None,
    response_format: Mapping[str, Any] | None,
    tools: Sequence[Mapping[str, Any]] | None = None,
    tool_choice: Any = None,
    policy_file: Path | None = None,
) -> dict[str, Any]:
    worker_request: dict[str, Any] = {
        "schema": "subllm.openai-worker-request/v1",
        **({"capture_exchange": True} if ACTIVE_ARCHIVE.get() is not None else {}),
        "provider": route.provider,
        "api_base": route.api_base,
        "wire_model": route.wire_model,
        "api_key": route.api_key,
        "messages": [dict(message) for message in messages],
        "model_parameters": dict(route.model_parameters),
        "request_fields": dict(route.provider_request_fields(request_id=request_id)),
        "extra_headers": dict(route.extra_headers),
        "response_format": dict(response_format) if response_format is not None else None,
        "timeout_seconds": timeout_seconds,
        **({"tools": [dict(tool) for tool in tools]} if tools else {}),
        **({"tool_choice": tool_choice} if tools and tool_choice is not None else {}),
    }
    from .request_scope import current_scope
    scope = current_scope()
    if scope is not None:
        scope.before_effect()
        worker_request["policy_sha256"] = scope.snapshot.policy.source_sha256
        from .request_scope import catalog_digest
        worker_request["catalog_sha256"] = catalog_digest()
    if "max_tokens" in route.model_parameters:
        from .generation import token_limit

        worker_request["max_tokens"] = token_limit(route.model_parameters["max_tokens"], legacy_string=True)
    return worker_request


def _complete_openai_compatible(
    route,
    messages,
    *,
    timeout_seconds,
    request_id,
    response_format,
    tools=None,
    tool_choice=None,
    policy_file=None,
) -> CompletionResponse:
    worker_request = api_worker_request(
        route,
        messages,
        timeout_seconds=timeout_seconds,
        request_id=request_id,
        response_format=response_format,
        tools=tools,
        tool_choice=tool_choice,
    )
    result = _run_openai_worker(
        worker_request,
        timeout_seconds=timeout_seconds,
        **({"policy_file": policy_file} if policy_file is not None else {}),
    )
    if result["status"] == "ERROR":
        outcome = str(result["outcome"])
        status = outcome.removeprefix("http_") if outcome.startswith("http_") else ""
        if result.get("message"):
            message = f"{route.provider}/{route.wire_model} request failed: {result['message']}"
        elif status:
            message = (
                f"{route.provider}/{route.wire_model} request failed with HTTP {status}"
            )
        else:
            message = f"{route.provider}/{route.wire_model} request failed: {outcome}"
        error = (_RetryableAttemptError(message, outcome=outcome, provider_level=bool(result["provider_level"]))
                 if result["retryable"] else CompletionError(message))
        error.outcome = outcome
        error.private_exchange = result.get("exchange", {})
        raise error
    tool_calls = tuple(dict(call) for call in result.get("tool_calls", ()) if isinstance(call, Mapping))
    exchange = dict(result.get("exchange", {}))
    if tool_calls:
        exchange["tool_calls_present"] = True
    return CompletionResponse(
        content=str(result["content"]),
        provider=route.provider,
        model=route.wire_model,
        usage=dict(result["usage"]),
        finish_reason=str(result["finish_reason"]),
        raw=exchange,
        tool_calls=tool_calls,
    )


def _run_openai_worker(
    request: Mapping[str, Any],
    *,
    timeout_seconds: float,
    policy_file: Path | None = None,
) -> Mapping[str, Any]:
    encoded = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    env = dict(os.environ)
    if policy_file is not None:
        # The subprocess independently validates the same policy selected by
        # the caller, without changing the parent's global environment.
        env["SUBLLM_POLICY_FILE"] = str(policy_file)
    process = subprocess.Popen(  # noqa: S603 - fixed interpreter/module invocation
        [sys.executable, "-m", "subllm.openai_worker"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=worker_environment(env),
        start_new_session=True,
    )
    try:
        output, _ = owned_communicate(process, encoded, timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        _terminate_worker_process_group(process)
        raise _RetryableAttemptError(
            f"OpenAI-compatible worker timed out after {timeout_seconds:g}s",
            outcome="timeout",
        ) from exc
    if process.returncode != 0:
        raise _RetryableAttemptError("OpenAI-compatible worker failed", outcome="transport_error")
    if len(output) > MAX_OPENAI_WORKER_RESULT_BYTES:
        raise _RetryableAttemptError(
            "OpenAI-compatible worker result exceeds 1000000 bytes",
            outcome="invalid_response",
            provider_level=False,
        )
    try:
        result = json.loads(output.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _RetryableAttemptError(
            "OpenAI-compatible worker returned invalid JSON",
            outcome="invalid_response",
            provider_level=False,
        ) from exc
    success_fields = {"schema", "status", "content", "usage", "finish_reason"}
    error_fields = {"schema", "status", "outcome", "provider_level", "retryable"}
    base_fields = set(result) - {"exchange"} if isinstance(result, Mapping) else set()
    has_valid_tool_fields = (
        isinstance(result, Mapping)
        and result.get("status") == "SUCCESS"
        and "tool_calls" in base_fields
        and base_fields - {"tool_calls"} == success_fields
    )
    if not isinstance(result, Mapping) or (
        base_fields not in (success_fields, error_fields) and not has_valid_tool_fields
    ):
        raise _RetryableAttemptError(
            "OpenAI-compatible worker returned an invalid result",
            outcome="invalid_response",
            provider_level=False,
        )
    if "exchange" in result and not isinstance(result["exchange"], Mapping):
        raise _RetryableAttemptError("Invalid private exchange", outcome="invalid_response")
    if result.get("schema") != "subllm.openai-worker-result/v1":
        raise _RetryableAttemptError(
            "OpenAI-compatible worker result schema is not supported",
            outcome="invalid_response",
            provider_level=False,
        )
    if result.get("status") == "SUCCESS":
        tool_calls = result.get("tool_calls")
        if tool_calls is not None and (
            not isinstance(tool_calls, list)
            or not tool_calls
            or any(not isinstance(item, Mapping) for item in tool_calls)
        ):
            raise _RetryableAttemptError(
                "OpenAI-compatible worker returned invalid tool_calls",
                outcome="invalid_response",
                provider_level=False,
            )
        if not isinstance(result.get("content"), str) or (not result["content"] and not tool_calls):
            raise _RetryableAttemptError(
                "OpenAI-compatible worker returned empty content",
                outcome="invalid_response",
                provider_level=False,
            )
        if not isinstance(result.get("usage"), Mapping):
            raise _RetryableAttemptError(
                "OpenAI-compatible worker returned invalid usage",
                outcome="invalid_response",
                provider_level=False,
            )
        if not isinstance(result.get("finish_reason"), str):
            raise _RetryableAttemptError(
                "OpenAI-compatible worker returned invalid finish reason",
                outcome="invalid_response",
                provider_level=False,
            )
    elif result.get("status") == "ERROR":
        if (
            not isinstance(result.get("outcome"), str)
            or not result["outcome"]
            or type(result.get("provider_level")) is not bool
            or type(result.get("retryable")) is not bool
        ):
            raise _RetryableAttemptError(
                "OpenAI-compatible worker returned invalid error evidence",
                outcome="invalid_response",
                provider_level=False,
            )
    else:
        raise _RetryableAttemptError(
            "OpenAI-compatible worker returned invalid status",
            outcome="invalid_response",
            provider_level=False,
        )
    return result
