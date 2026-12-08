"""Raw Ollama forward helpers for the local proxy: request timeout and usage counts (SUB-04/05/08).

Pure functions without I/O; the proxy handler owns the actual HTTP forward.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .client_types import CompletionResponse, _RetryableAttemptError
from .errors import (
    QUALITY_VALIDATOR_ERROR_CODE,
    CompletionError,
    InvalidResponseContractError,
)
from .quality import ResponseValidator, validate_response

UPSTREAM_FORWARD_TIMEOUT_DEFAULT = 120.0
UPSTREAM_FORWARD_TIMEOUT_BOUNDS = (1.0, 900.0)
FORWARD_USAGE_PATHS = frozenset({"/api/chat", "/api/generate", "/api/embed", "/v1/chat/completions",
                                 "/v1/completions", "/v1/embeddings"})
CONTRACT_INFERENCE_PATHS = frozenset({"/v1/chat/completions", "/api/chat", "/api/generate"})
_TRAILING_DOCUMENT_LIMIT = 4
_CLIENT_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
MAX_FORWARD_JSON_BYTES = 1_048_576
MAX_UPSTREAM_RESPONSE_BYTES = 10_000_000
MAX_UPSTREAM_ERROR_BYTES = 262_144
_READ_CHUNK_BYTES = 65_536
_INCOMPLETE_FINISH_REASONS = frozenset({"length", "max_tokens", "max_output_tokens", "content_filter"})


class ForwardResponseError(ValueError):
    """Typed HTTP error for oversized, malformed, or contract-failing upstream replies."""

    def __init__(self, code: str, message: str, *, status: int = 502):
        super().__init__(message)
        self.code = code
        self.status = status


class ForwardJSONError(ValueError):
    """Typed HTTP 400 error for invalid forward/inference JSON payloads without leaking input."""

    def __init__(self, code: str, message: str, *, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ForwardJSONError("INVALID_JSON_OBJECT", f"duplicate JSON property: {key}")
        result[key] = value
    return result


def parse_strict_json_object(raw: bytes | str, *, max_bytes: int = MAX_FORWARD_JSON_BYTES) -> dict[str, Any]:
    """Validate byte size, UTF-8, duplicate keys, finiteness and top-level dict without leaking input."""
    if isinstance(raw, str):
        raw_bytes = raw.encode("utf-8", errors="surrogatepass")
    elif isinstance(raw, (bytes, bytearray)):
        raw_bytes = bytes(raw)
    else:
        raise ForwardJSONError("INVALID_JSON_OBJECT", "request body must be bytes or text")
    if len(raw_bytes) > max_bytes:
        raise ForwardJSONError("REQUEST_TOO_LARGE", "request body exceeds maximum byte budget", status=413)
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ForwardJSONError("INVALID_JSON_OBJECT", "request body must be valid UTF-8") from exc
    if not text.strip():
        raise ForwardJSONError("INVALID_JSON_OBJECT", "request body must contain a JSON object")
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_unique_json_pairs,
            parse_constant=lambda c: (_ for _ in ()).throw(
                ForwardJSONError("INVALID_JSON_OBJECT", f"nonfinite JSON constant is forbidden: {c}")
            ),
        )
    except ForwardJSONError:
        raise
    except (ValueError, TypeError, RecursionError) as exc:
        raise ForwardJSONError("INVALID_JSON_OBJECT", "request body is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ForwardJSONError("INVALID_JSON_OBJECT", "JSON request root must be an object")
    return parsed


def validate_client_request_id(raw_value: Any) -> str | None:
    """Validate optional ``X-Request-ID`` without returning unsafe header characters."""
    if raw_value is None:
        return None
    if not isinstance(raw_value, str):
        raise ForwardJSONError("INVALID_REQUEST", "invalid client_request_id header")
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    if _CLIENT_REQUEST_ID_RE.fullmatch(cleaned) is None:
        raise ForwardJSONError("INVALID_REQUEST", "invalid client_request_id header")
    return cleaned


def resolve_proxy_auth_owner(headers: Any, *, environ: Mapping[str, str] | None = None) -> str:
    """Verified auth identity, strictly separate from caller-declared application/function."""
    env = os.environ if environ is None else environ
    expected = env.get("SUBLLM_PROXY_TOKEN", "")
    if expected and headers is not None:
        supplied = headers.get("Authorization") or ""
        if hmac.compare_digest(supplied.encode("utf-8"), f"Bearer {expected}".encode()):
            digest = hashlib.sha256(expected.encode("utf-8")).hexdigest()[:12]
            return f"bearer:{digest}"
    return "local-loopback"


def forward_correlation_headers(
    *,
    client_request_id: str | None,
    proxy_request_id: str,
    attempt_id: str,
    application: str | None = None,
    function: str | None = None,
) -> dict[str, str]:
    """Build outbound upstream headers preserving correlation without leaking credentials."""
    headers = {
        "Content-Type": "application/json",
        "X-Request-ID": client_request_id or proxy_request_id,
        "X-Subactor-Proxy-Request-ID": proxy_request_id,
        "X-Subactor-Attempt-ID": attempt_id,
    }
    if client_request_id:
        headers["X-Subactor-Client-Request-ID"] = client_request_id
    if application:
        headers["X-Subactor-Application"] = application
    if function:
        headers["X-Subactor-Function"] = function
    return headers


def response_correlation_headers(
    *,
    client_request_id: str | None,
    proxy_request_id: str | None,
    attempt_id: str | None = None,
    auth_owner: str | None = None,
) -> dict[str, str]:
    """Emit separated correlation and auth-owner headers on proxy HTTP responses."""
    headers: dict[str, str] = {}
    if client_request_id:
        headers["X-Subactor-Client-Request-ID"] = client_request_id
    if proxy_request_id:
        headers["X-Subactor-Proxy-Request-ID"] = proxy_request_id
    if attempt_id:
        headers["X-Subactor-Attempt-ID"] = attempt_id
    if auth_owner:
        headers["X-Subactor-Auth-Owner"] = auth_owner
    return headers


def correlate_forward_telemetry(
    path: str,
    body: bytes,
    *,
    client_request_id: str | None,
    proxy_request_id: str,
    attempt_id: str,
    auth_owner: str | None = None,
    application: str | None = None,
    function: str | None = None,
    seen_attempts: set[str] | None = None,
) -> dict[str, Any] | None:
    """Build correlated, content-free forward telemetry with attempt_id dedup and unknown-vs-zero usage."""
    if client_request_id is not None and (
        not isinstance(client_request_id, str) or _CLIENT_REQUEST_ID_RE.fullmatch(client_request_id) is None
    ):
        raise ForwardJSONError("INVALID_REQUEST", "invalid client_request_id header")
    if seen_attempts is not None:
        if attempt_id in seen_attempts:
            return None
        seen_attempts.add(attempt_id)
    counts = forward_usage_counts(path, body)
    prompt_tokens = counts.get("prompt_tokens")
    completion_tokens = counts.get("completion_tokens")
    return {
        "client_request_id": client_request_id,
        "proxy_request_id": proxy_request_id,
        "attempt_id": attempt_id,
        "path": path,
        "auth_owner": auth_owner,
        "application": application,
        "function": function,
        "usage_known": bool(counts),
        "input_tokens": prompt_tokens,
        "output_tokens": completion_tokens,
    }


def upstream_forward_timeout(payload: Any) -> float:
    """Raw Ollama forward timeout from the request ``timeout`` field, clamped to 1-900 s (SUB-05)."""
    value = payload.get("timeout") if isinstance(payload, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return UPSTREAM_FORWARD_TIMEOUT_DEFAULT
    low, high = UPSTREAM_FORWARD_TIMEOUT_BOUNDS
    return float(min(max(value, low), high))


def parse_requested_timeout(payload: Any, default: float) -> tuple[float, bool]:
    """Return ``(timeout_seconds, explicit)`` for generative requests, validating finite > 0."""
    requested = payload.get("timeout") if isinstance(payload, Mapping) else None
    if requested is None:
        return float(default), False
    try:
        timeout = float(requested)
    except (TypeError, ValueError):
        timeout = math.nan
    if isinstance(requested, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and greater than zero")
    return timeout, True


def remaining_deadline_budget(
    total: float | None,
    deadline: float,
    *,
    now: float | None = None,
) -> float:
    """Remaining budget against ``deadline``, absorbing sub-5ms (<1%) dispatch overhead."""
    current = time.monotonic() if now is None else now
    remaining = deadline - current
    if remaining <= 0 or total is None or total <= 0:
        return remaining
    elapsed = total - remaining
    if 0 < elapsed < min(0.005, total * 0.01):
        return float(total)
    return remaining


def compute_forward_attempt_timeout(
    payload: Any,
    *,
    deadline: float | None = None,
    total_budget: float | None = None,
    explicit_timeout: bool = False,
    now: float | None = None,
) -> tuple[float, float, bool]:
    """Compute ``(timeout_seconds, attempt_deadline, deadline_governed)`` for an upstream forward."""
    raw_bound = upstream_forward_timeout(payload)
    current = time.monotonic() if now is None else now
    if deadline is None:
        return raw_bound, current + raw_bound, False
    remaining = remaining_deadline_budget(total_budget, deadline, now=current)
    if remaining <= 0:
        raise ForwardResponseError(
            "UPSTREAM_TIMEOUT",
            "request deadline exceeded before upstream dispatch",
            status=504,
        )
    cap = float(UPSTREAM_FORWARD_TIMEOUT_BOUNDS[1]) if explicit_timeout else raw_bound
    if remaining <= cap:
        return float(remaining), float(deadline), True
    return cap, float(current + cap), False


def forward_usage_counts(path: str, body: bytes) -> dict[str, int]:
    """Token counts from a raw Ollama forward response; never returns or keeps content (SUB-04).

    Ollama native responses carry ``prompt_eval_count``/``eval_count`` in the JSON body or in the
    final ``done`` line of an NDJSON stream; OpenAI-compatible ones carry ``usage`` in the JSON body
    or in an SSE ``data:`` chunk.
    """
    try:
        text = body.decode("utf-8")
    except (UnicodeDecodeError, AttributeError):
        return {}
    for document in _trailing_json_documents(text):
        counts = _usage_from_document(path, document)
        if counts is not None:
            return counts
    return {}


def _trailing_json_documents(text: str) -> list[Any]:
    """The last few JSON documents of a body, NDJSON stream or SSE stream, newest first."""
    documents: list[Any] = []
    for line in reversed(text.splitlines() or [text]):
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line or line == "[DONE]":
            continue
        try:
            documents.append(json.loads(line))
        except ValueError:
            continue
        if len(documents) >= _TRAILING_DOCUMENT_LIMIT:
            break
    return documents


def _usage_from_document(path: str, document: Any) -> dict[str, int] | None:
    if not isinstance(document, dict):
        return None
    if path.startswith("/api/") and ("prompt_eval_count" in document or "eval_count" in document):
        return _non_negative_counts((("prompt_tokens", document.get("prompt_eval_count")),
                                     ("completion_tokens", document.get("eval_count"))))
    usage = document.get("usage")
    if isinstance(usage, dict):
        return _non_negative_counts((key, usage.get(key)) for key in ("prompt_tokens", "completion_tokens"))
    return None


def _non_negative_counts(pairs: Iterable[tuple[str, Any]]) -> dict[str, int]:
    return {key: value for key, value in pairs if type(value) is int and value >= 0}


def _reject_nonfinite(_token: str) -> None:
    raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "nonfinite JSON constant in upstream response")


def _unique_response_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "duplicate JSON property in upstream response")
        result[key] = value
    return result


def _strict_response_json(raw: bytes | str) -> Any:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    return json.loads(
        text,
        object_pairs_hook=_unique_response_pairs,
        parse_constant=_reject_nonfinite,
    )


def freeze_forward_contract(
    payload: Mapping[str, Any],
    *,
    gate_fn: Callable[[Mapping[str, Any] | None, ResponseValidator | None], ResponseValidator | None],
) -> tuple[Mapping[str, Any] | None, ResponseValidator | None]:
    """Normalize and freeze OpenAI ``response_format`` and Ollama ``format`` before dispatch."""
    response_format = payload.get("response_format")
    validator = gate_fn(response_format, None)
    native_format = payload.get("format")
    if native_format is None:
        return response_format, validator
    if native_format == "json":
        native_contract: dict[str, Any] = {"type": "json_object"}
    elif isinstance(native_format, Mapping):
        native_contract = {"type": "json_schema", "json_schema": {"schema": native_format}}
    else:
        raise InvalidResponseContractError(
            "format must be 'json' or a JSON Schema object",
            diagnostic_code=QUALITY_VALIDATOR_ERROR_CODE,
        )
    if response_format is not None and response_format.get("type") == "text":
        raise InvalidResponseContractError(
            "conflicting response_format and format",
            diagnostic_code=QUALITY_VALIDATOR_ERROR_CODE,
        )
    validator = gate_fn(native_contract, validator)
    return (native_contract if response_format is None else response_format), validator


def _tighten_stream_socket_timeout(stream: Any, remaining: float) -> None:
    sock = getattr(getattr(getattr(stream, "fp", None), "raw", None), "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        with contextlib.suppress(OSError):
            sock.settimeout(max(0.001, remaining))


def read_bounded_body(
    stream: Any,
    max_bytes: int,
    *,
    kind: str = "response",
    deadline: float | None = None,
) -> bytes:
    """Read upstream HTTP body incrementally up to ``max_bytes`` without full over-allocation."""
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    headers = getattr(stream, "headers", None)
    raw_length = headers.get("Content-Length") if hasattr(headers, "get") else None
    if raw_length is not None:
        try:
            declared = int(raw_length)
        except (TypeError, ValueError):
            declared = -1
        if declared > max_bytes:
            raise ForwardResponseError(
                "UPSTREAM_RESPONSE_TOO_LARGE",
                f"upstream {kind} exceeds maximum byte limit",
            )
    chunks: list[bytes] = []
    total = 0
    while True:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ForwardResponseError(
                    "UPSTREAM_TIMEOUT",
                    f"upstream {kind} read exceeded request deadline",
                    status=504,
                )
            _tighten_stream_socket_timeout(stream, remaining)
        step = min(_READ_CHUNK_BYTES, max_bytes - total + 1)
        try:
            piece = stream.read(step)
            zero_arg = False
        except TypeError:
            piece = stream.read()
            zero_arg = True
        if not piece and not zero_arg:
            break
        if deadline is not None and time.monotonic() >= deadline:
            raise ForwardResponseError(
                "UPSTREAM_TIMEOUT",
                f"upstream {kind} read exceeded request deadline",
                status=504,
            )
        if not isinstance(piece, (bytes, bytearray)):
            raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", f"upstream {kind} is not bytes")
        if zero_arg:
            if len(piece) > max_bytes:
                raise ForwardResponseError(
                    "UPSTREAM_RESPONSE_TOO_LARGE",
                    f"upstream {kind} exceeds maximum byte limit",
                )
            return bytes(piece)
        total += len(piece)
        if total > max_bytes:
            raise ForwardResponseError(
                "UPSTREAM_RESPONSE_TOO_LARGE",
                f"upstream {kind} exceeds maximum byte limit",
            )
        chunks.append(bytes(piece))
    return b"".join(chunks)


def _extract_nonstream_completion(path: str, doc: dict[str, Any]) -> CompletionResponse:
    model = str(doc.get("model") or "")
    if path == "/v1/chat/completions":
        choices = doc.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream response lacks choices")
        choice = choices[0]
        finish_reason = choice.get("finish_reason")
        if finish_reason in _INCOMPLETE_FINISH_REASONS:
            raise ForwardResponseError("RESPONSE_INCOMPLETE", "upstream inference response did not complete")
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream choice lacks string content")
        return CompletionResponse(
            content=content, provider="ollama", model=model,
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        )
    if doc.get("done") is False:
        raise ForwardResponseError("RESPONSE_INCOMPLETE", "upstream inference response did not finish")
    done_reason = doc.get("done_reason")
    if done_reason in _INCOMPLETE_FINISH_REASONS:
        raise ForwardResponseError("RESPONSE_INCOMPLETE", "upstream inference response did not complete")
    if path == "/api/chat":
        message = doc.get("message")
        content = message.get("content") if isinstance(message, dict) else None
    else:
        content = doc.get("response")
    if not isinstance(content, str):
        raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream response lacks string content")
    return CompletionResponse(
        content=content, provider="ollama", model=model,
        finish_reason=done_reason if isinstance(done_reason, str) else None,
    )


def _extract_stream_completion(path: str, body: bytes) -> CompletionResponse:
    text = body.decode("utf-8")
    parts: list[str] = []
    model = ""
    finish_reason: str | None = None
    completed = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(":"):
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
            if not line:
                continue
            if line == "[DONE]":
                completed = True
                break
        frame = _strict_response_json(line)
        if not isinstance(frame, dict):
            raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream stream frame must be an object")
        if isinstance(frame.get("model"), str) and frame["model"]:
            model = frame["model"]
        if path == "/v1/chat/completions":
            choices = frame.get("choices")
            if isinstance(choices, list) and choices:
                if not isinstance(choices[0], dict):
                    raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream stream choice is invalid")
                choice = choices[0]
                fr = choice.get("finish_reason")
                if fr is not None:
                    if fr in _INCOMPLETE_FINISH_REASONS:
                        raise ForwardResponseError("RESPONSE_INCOMPLETE", "upstream stream response truncated")
                    if isinstance(fr, str):
                        finish_reason = fr
                        completed = True
                for key in ("delta", "message"):
                    msg = choice.get(key)
                    if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                        parts.append(msg["content"])
        else:
            if path == "/api/chat":
                msg = frame.get("message")
                if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                    parts.append(msg["content"])
            elif isinstance(frame.get("response"), str):
                parts.append(frame["response"])
            dr = frame.get("done_reason")
            if dr in _INCOMPLETE_FINISH_REASONS:
                raise ForwardResponseError("RESPONSE_INCOMPLETE", "upstream stream response truncated")
            if isinstance(dr, str):
                finish_reason = dr
            if frame.get("done") is True:
                completed = True
    if not completed:
        raise ForwardResponseError("RESPONSE_INCOMPLETE", "upstream inference stream ended incomplete")
    return CompletionResponse(content="".join(parts), provider="ollama", model=model, finish_reason=finish_reason)


def validate_forward_response(
    path: str,
    body: bytes,
    *,
    response_format: Mapping[str, Any] | None,
    validator: ResponseValidator | None,
    streaming: bool = False,
) -> None:
    """Validate buffered upstream inference response against frozen contract; never leak content."""
    if path not in CONTRACT_INFERENCE_PATHS or (response_format is None and validator is None):
        return
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream response is not valid UTF-8") from exc
    stripped = text.strip()
    if not stripped:
        raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream response is empty")
    try:
        if not streaming and not stripped.startswith("data:"):
            try:
                doc = _strict_response_json(stripped)
            except ForwardResponseError as exc:
                if "valid JSON" not in str(exc):
                    raise
                doc = None
            except (ValueError, TypeError, RecursionError):
                doc = None
            if doc is not None:
                if not isinstance(doc, dict):
                    raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream response must be a JSON object")
                completion = _extract_nonstream_completion(path, doc)
            else:
                completion = _extract_stream_completion(path, body)
        else:
            completion = _extract_stream_completion(path, body)
        fmt_type = (response_format or {}).get("type")
        if fmt_type in {"json_object", "json_schema"}:
            _strict_response_json(completion.content)
        validate_response(completion, response_format, validator)
    except ForwardResponseError:
        raise
    except _RetryableAttemptError as exc:
        raise ForwardResponseError("RESPONSE_QUALITY_REJECTED", str(exc)) from None
    except CompletionError:
        raise
    except (ValueError, TypeError, RecursionError):
        raise ForwardResponseError("INVALID_UPSTREAM_RESPONSE", "upstream response is not valid JSON") from None


class LocalModelUnavailableError(CompletionError):
    """Requested local model or route cannot execute under local_only or offline policy."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "local_model_unavailable",
        diagnostic_code: str = "SUBLLM-LOCAL-MODEL-UNAVAILABLE",
        execution_mode: str = "local_only",
    ) -> None:
        super().__init__(message, diagnostic_code=diagnostic_code)
        self.reason = reason
        self.execution_mode = execution_mode


def resolve_execution_mode(payload: Any, policy_mode: str) -> tuple[str, bool]:
    """Return ``(effective_execution_mode, offline_requested)``, rejecting non-boolean ``offline``."""
    if isinstance(payload, Mapping) and "offline" in payload and type(payload["offline"]) is not bool:
        raise ValueError("offline must be a boolean")
    offline = bool(payload.get("offline", False)) if isinstance(payload, Mapping) else False
    effective = "local_only" if (offline or policy_mode == "local_only") else "standard"
    return effective, offline


def local_only_environ(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return an environment mapping pinned to ``SUBLLM_EXECUTION_MODE=local_only``."""
    base = os.environ if environ is None else environ
    return {**base, "SUBLLM_EXECUTION_MODE": "local_only"}
