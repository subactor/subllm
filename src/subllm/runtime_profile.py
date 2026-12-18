"""Request-scoped AI configuration shared by gateway consumers.

Applications store one private profile and send inference to OQLLM. Provider
credentials and native model adapters belong behind the gateway. A profile is
read once for each request; saving another revision never mutates that copy.
"""

from __future__ import annotations

import contextlib
import copy
import json
import math
import os
import re
import stat
import tempfile
import threading
from contextvars import ContextVar
from dataclasses import replace
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

SCHEMA = "subllm.ai-runtime/v1"
SCHEMA_V1 = SCHEMA
SCHEMA_V2 = "subllm.ai-runtime/v2"
SUPPORTED_SCHEMAS = (SCHEMA_V1, SCHEMA_V2)
PROFILE_FILENAME = "ai-runtime.json"
ROLES = ("llm", "stt", "tts", "decision")
AUTONOMY_ROLES = ("planner", "selector", "generator")
SLOT_MODALITIES = ("llm", "decision", "stt", "tts")
UNKNOWN_TOKENIZER_POLICIES = ("fail_closed", "byte_bound")
MAX_SLOTS = 32
_SLOT_NAME_RE = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
ENDPOINTS = {
    "llm": "/v1/chat/completions",
    "stt": "/v1/speech/transcribe",
    "tts": "/v1/speech/synthesize",
    "decision": "/v1/decide",
}
MAX_PROFILE_BYTES = 65536
MAX_EXCHANGE_BYTES = 12 * 1024 * 1024
_RESERVED_PARAMETERS = frozenset(
    {
        "model",
        "messages",
        "state",
        "questions",
        "offline",
        "api_key",
        "headers",
        "authorization",
        "endpoint",
        "base_url",
        "url",
        "application",
        "function",
        "audio_base64",
        "text",
        "input",
        "stream",
    }
)
_LOCK = threading.RLock()
_REQUEST_PARAMETERS = ContextVar("subllm_request_model_parameters", default=None)

# Values are transport/model parameters, never application execution authority.
PARAMETERS = {
    "llm": {
        "protocol": ["openai", "ollama"],
        "temperature": [0, 2],
        "top_p": [0, 1],
        "top_k": [-1, 2048],
        "max_tokens": [1, 262144],
        "seed": [0, 4294967295],
        "presence_penalty": [-2, 2],
        "frequency_penalty": [-2, 2],
        "repeat_penalty": [0, 4],
        "context_size": [128, 1048576],
        "stop": "string-list",
        "keep_alive": [0, 300],
        "timeout": [0.1, 600],
    },
    "stt": {
        "engine": ["faster-whisper", "vosk", "openai", "remote"],
        "language": "string",
        "device": ["auto", "cpu", "cuda"],
        "compute_type": "string",
        "beam_size": [1, 20],
        "best_of": [1, 20],
        "temperature": [0, 1],
        "vad_filter": "boolean",
        "initial_prompt": "string",
        "condition_on_previous_text": "boolean",
        "cpu_threads": [1, 256],
        "backend_options": "object",
        "timeout": [0.1, 600],
    },
    "tts": {
        "engine": ["piper", "openai", "remote"],
        "language": "string",
        "voice": "string",
        "speaker": [0, 4096],
        "speed": [0.25, 4],
        "length_scale": [0.25, 4],
        "noise_scale": [0, 2],
        "noise_w": [0, 2],
        "sentence_silence": [0, 5],
        "format": ["wav"],
        "timeout": [0.1, 600],
    },
    "decision": {"timeout": [0.1, 300], "keep_alive": [0, 300]},
}
PARAMETERS["planner"] = copy.deepcopy(PARAMETERS["llm"])
PARAMETERS["generator"] = copy.deepcopy(PARAMETERS["llm"])
PARAMETERS["selector"] = {
    **copy.deepcopy(PARAMETERS["llm"]),
    "protocol": ["openai", "ollama", "decision"],
    "keep_alive": [0, 300],
}
_INTEGER_PARAMETERS = frozenset(
    {"top_k", "max_tokens", "seed", "context_size", "beam_size", "best_of", "cpu_threads", "speaker", "keep_alive"}
)


class ProfileError(ValueError):
    """Invalid or conflicting local operator configuration."""


class ContextBudgetError(ProfileError):
    """Context window or tokenizer admission failure carrying structured evidence."""

    def __init__(self, message, *, admission=None, reason=None):
        super().__init__(message)
        self.admission = copy.deepcopy(admission) if admission is not None else None
        self.reason = reason


class GatewayError(RuntimeError):
    """An unconfirmed gateway request; no provider fallback was attempted."""

    def __init__(self, message, *, status=None, receipt_id=None):
        super().__init__(message)
        self.status = status
        self.receipt_id = receipt_id


def default_profile():
    return {
        "schema": SCHEMA,
        "revision": 0,
        "enabled": False,
        "gateway": {"url": os.environ.get("OQLLM_URL", "http://127.0.0.1:11437"), "api_key": ""},
        "roles": {
            "llm": {"model": "szeptnik-one/voice-programming", "parameters": {}},
            "stt": {
                "model": os.environ.get("HEYASA_FASTER_WHISPER_MODEL")
                or os.environ.get("WILLMUX_WHISPER_MODEL")
                or "small",
                "parameters": {"engine": "faster-whisper", "compute_type": "int8"},
            },
            "tts": {
                "model": os.environ.get("HEYASA_PIPER_MODEL")
                or os.environ.get("WILLMUX_PIPER_MODEL")
                or "piper:default",
                "parameters": {"engine": "piper", "format": "wav"},
            },
            "decision": {"model": "d1:2b", "parameters": {}},
        },
    }


def profile_path(state_dir=None):
    explicit = os.environ.get("HEYASA_AI_CONFIG")
    if explicit:
        return Path(explicit).expanduser().absolute()
    state = state_dir or os.environ.get("HEYASA_STATE_DIR") or Path.home() / ".local/share/heyasa"
    return Path(state).expanduser().absolute() / PROFILE_FILENAME


def gateway_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() for c in value):
        raise ProfileError("Invalid OQLLM gateway URL")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.port == 0
            or parsed.path not in {"", "/", "/v1", "/v1/"}
        ):
            raise ValueError
    except ValueError:
        raise ProfileError("Gateway must be an HTTP(S) origin without credentials") from None
    return value.rstrip("/").removesuffix("/v1")


def validate_parameters(role, values):
    if not isinstance(values, dict) or len(values) > 64:
        raise ProfileError("Model parameters must be a JSON object")
    if role not in PARAMETERS or set(values) & _RESERVED_PARAMETERS:
        raise ProfileError("Model parameters cannot redefine request or routing fields")
    for name, value in values.items():
        if name not in PARAMETERS[role]:
            raise ProfileError(f"Unsupported {role} parameter: {name}")
        rule = PARAMETERS[role][name]
        if isinstance(rule, list) and rule and type(rule[0]) in (int, float):
            valid = type(value) in (int, float) and math.isfinite(value) and rule[0] <= value <= rule[1]
            if name in _INTEGER_PARAMETERS:
                valid = valid and type(value) is int
        elif isinstance(rule, list):
            valid = isinstance(value, str) and value in rule
        elif rule == "boolean":
            valid = type(value) is bool
        elif rule == "string-list":
            valid = (
                isinstance(value, list)
                and len(value) <= 16
                and all(isinstance(v, str) and 0 < len(v) <= 1024 for v in value)
            )
        elif rule == "object":
            valid = (
                isinstance(value, dict) and len(value) <= 32 and not (set(value) & (_RESERVED_PARAMETERS | {"audio"}))
            )
            try:
                valid = valid and len(json.dumps(value, allow_nan=False).encode()) <= 16384
            except (TypeError, ValueError):
                valid = False
        else:
            valid = isinstance(value, str) and len(value) <= 8192 and "\x00" not in value
        if not valid:
            raise ProfileError(f"Invalid {role} parameter: {name}")
    return copy.deepcopy(values)


def _clean_text(value, *, max_len=64, message="Invalid text value"):
    if not isinstance(value, str) or not value.strip() or len(value) > max_len or any(ord(c) < 32 for c in value):
        raise ProfileError(message)
    return value.strip()


def _validate_slot_budget(slot_name, budget):
    if budget is None:
        return {
            "tokenizer": "unknown",
            "tokenizer_revision": "unknown",
            "template_revision": "unknown",
            "unknown_tokenizer_policy": "fail_closed",
        }
    if not isinstance(budget, dict):
        raise ProfileError(f"Invalid {slot_name} budget configuration")
    allowed = {
        "context_size",
        "reserved_output_tokens",
        "tokenizer",
        "tokenizer_revision",
        "template_revision",
        "unknown_tokenizer_policy",
    }
    if set(budget) - allowed:
        raise ProfileError(f"Unsupported {slot_name} budget fields")
    result = {}
    if "context_size" in budget and budget["context_size"] is not None:
        ctx = budget["context_size"]
        if type(ctx) is not int or not 128 <= ctx <= 1048576:
            raise ProfileError(f"Invalid {slot_name} budget context_size")
        result["context_size"] = ctx
    if "reserved_output_tokens" in budget and budget["reserved_output_tokens"] is not None:
        res = budget["reserved_output_tokens"]
        if type(res) is not int or not 0 <= res <= 262144:
            raise ProfileError(f"Invalid {slot_name} budget reserved_output_tokens")
        result["reserved_output_tokens"] = res
    tokenizer = _clean_text(
        budget.get("tokenizer", "unknown"), max_len=128, message=f"Invalid {slot_name} budget tokenizer"
    )
    result["tokenizer"] = tokenizer
    tok_rev = budget.get("tokenizer_revision")
    if tok_rev is None:
        tok_rev = "unknown" if tokenizer == "unknown" else "unspecified"
    else:
        tok_rev = _clean_text(tok_rev, max_len=128, message=f"Invalid {slot_name} budget tokenizer_revision")
    result["tokenizer_revision"] = tok_rev
    result["template_revision"] = _clean_text(
        budget.get("template_revision", "unknown"),
        max_len=128,
        message=f"Invalid {slot_name} budget template_revision",
    )
    policy = budget.get("unknown_tokenizer_policy", "fail_closed")
    if policy not in UNKNOWN_TOKENIZER_POLICIES:
        raise ProfileError(f"Invalid {slot_name} unknown_tokenizer_policy")
    result["unknown_tokenizer_policy"] = policy
    return result


def _validate_slot(slot_name, config):
    if not isinstance(slot_name, str) or not _SLOT_NAME_RE.fullmatch(slot_name):
        raise ProfileError(f"Invalid AI slot name: {slot_name!r}")
    if not isinstance(config, dict):
        raise ProfileError(f"Invalid {slot_name} slot configuration")
    required = {"route", "modality", "model", "parameters"}
    if not required.issubset(config) or set(config) - (required | {"budget"}):
        raise ProfileError(f"Invalid {slot_name} slot fields")
    route = config["route"]
    if not isinstance(route, dict) or set(route) != {"application", "function"}:
        raise ProfileError(f"Invalid {slot_name} slot route")
    modality = config["modality"]
    if modality not in SLOT_MODALITIES:
        raise ProfileError(f"Invalid {slot_name} slot modality")
    model = _clean_text(config["model"], max_len=2048, message=f"Invalid {slot_name} slot model")
    params = validate_parameters(modality, config["parameters"])
    return {
        "route": {
            "application": _clean_text(route["application"], max_len=64, message=f"Invalid {slot_name} application"),
            "function": _clean_text(route["function"], max_len=64, message=f"Invalid {slot_name} function"),
        },
        "modality": modality,
        "model": model,
        "parameters": params,
        "budget": _validate_slot_budget(slot_name, config.get("budget")),
    }


def validate_profile(value):
    if not isinstance(value, dict):
        raise ProfileError("Invalid AI runtime profile fields")
    schema = value.get("schema")
    if schema == SCHEMA_V1:
        expected_keys = {"schema", "revision", "enabled", "gateway", "roles"}
    elif schema == SCHEMA_V2:
        expected_keys = {"schema", "policy_version", "revision", "enabled", "gateway", "roles", "slots"}
    else:
        raise ProfileError("Invalid AI runtime profile identity")
    if set(value) != expected_keys:
        raise ProfileError("Invalid AI runtime profile fields")
    if type(value["revision"]) is not int or value["revision"] < 0 or type(value["enabled"]) is not bool:
        raise ProfileError("Invalid AI runtime profile identity")
    gateway = value["gateway"]
    if not isinstance(gateway, dict) or set(gateway) != {"url", "api_key"}:
        raise ProfileError("Invalid gateway configuration")
    key = gateway["api_key"]
    if not isinstance(key, str) or len(key) > 4096 or any(ord(c) < 32 for c in key):
        raise ProfileError("Invalid gateway credential")
    if (
        not isinstance(value["roles"], dict)
        or not set(ROLES).issubset(value["roles"])
        or set(value["roles"]) - (set(ROLES) | set(AUTONOMY_ROLES))
    ):
        raise ProfileError("All four AI roles must be configured")
    result = copy.deepcopy(value)
    result["gateway"]["url"] = gateway_url(gateway["url"])
    for role, config in result["roles"].items():
        if not isinstance(config, dict) or set(config) != {"model", "parameters"}:
            raise ProfileError(f"Invalid {role} configuration")
        config["model"] = _clean_text(config["model"], max_len=2048, message=f"Invalid {role} model")
        config["parameters"] = validate_parameters(role, config["parameters"])
    if schema == SCHEMA_V2:
        result["policy_version"] = _clean_text(
            value["policy_version"], max_len=64, message="Invalid AI profile policy_version"
        )
        slots = value["slots"]
        if not isinstance(slots, dict) or not 1 <= len(slots) <= MAX_SLOTS:
            raise ProfileError("AI runtime v2 profile must configure at least one slot")
        result["slots"] = {slot_name: _validate_slot(slot_name, cfg) for slot_name, cfg in slots.items()}
    if len(json.dumps(result).encode()) > MAX_PROFILE_BYTES:
        raise ProfileError("AI profile exceeds the size limit")
    return result


def migrate_profile_v1_to_v2(
    profile,
    *,
    policy_version: str = "v2-migrated",
    application: str = "heyasa",
    unknown_tokenizer_policy: str = "byte_bound",
):
    """Migrate a validated v1 runtime profile into v2 named slots without losing routes or credentials."""
    if unknown_tokenizer_policy not in UNKNOWN_TOKENIZER_POLICIES:
        raise ProfileError(f"Unsupported unknown_tokenizer_policy: {unknown_tokenizer_policy}")
    validated = validate_profile(profile)
    if validated["schema"] == SCHEMA_V2:
        return copy.deepcopy(validated)
    slots = {}
    for slot_name in AUTONOMY_ROLES:
        if slot_name in validated["roles"]:
            source = validated["roles"][slot_name]
            raw_params = copy.deepcopy(source["parameters"])
            if slot_name == "selector" and raw_params.get("protocol") == "decision":
                modality = "decision"
                params = {k: v for k, v in raw_params.items() if k in PARAMETERS["decision"]}
                ctx = raw_params.get("context_size")
            else:
                modality = "llm"
                params = raw_params
                ctx = raw_params.get("context_size")
            model = source["model"]
        elif slot_name == "selector":
            source = validated["roles"]["decision"]
            modality = "decision"
            params = copy.deepcopy(source["parameters"])
            model = source["model"]
            ctx = None
        else:
            source = validated["roles"]["llm"]
            modality = "llm"
            params = copy.deepcopy(source["parameters"])
            model = source["model"]
            ctx = params.get("context_size")
        budget = {
            "tokenizer": "unknown",
            "tokenizer_revision": "unknown",
            "template_revision": "unknown",
            "unknown_tokenizer_policy": unknown_tokenizer_policy,
            "reserved_output_tokens": params.get("max_tokens", 0) if modality == "llm" else 0,
        }
        if ctx is not None:
            budget["context_size"] = ctx
        slots[slot_name] = {
            "route": {"application": application, "function": slot_name},
            "modality": modality,
            "model": model,
            "parameters": params,
            "budget": budget,
        }
    return validate_profile(
        {
            "schema": SCHEMA_V2,
            "policy_version": policy_version,
            "revision": validated["revision"],
            "enabled": validated["enabled"],
            "gateway": copy.deepcopy(validated["gateway"]),
            "roles": copy.deepcopy(validated["roles"]),
            "slots": slots,
        }
    )


def slot_residency_summary(profile) -> dict[str, object]:
    """Summarize named goal slots alongside distinct backing models for weight sharing verification."""
    validated = validate_profile(profile)
    slots_info = {}
    if validated["schema"] == SCHEMA_V2:
        for name, cfg in validated["slots"].items():
            slots_info[name] = {
                "model": cfg["model"],
                "modality": cfg["modality"],
                "route": copy.deepcopy(cfg["route"]),
            }
    else:
        for name in AUTONOMY_ROLES:
            if name in validated["roles"]:
                cfg = validated["roles"][name]
                proto = cfg["parameters"].get("protocol")
                modality = "decision" if name == "selector" and proto == "decision" else "llm"
                slots_info[name] = {
                    "model": cfg["model"],
                    "modality": modality,
                    "route": {"application": "default", "function": name},
                }
    distinct_models = sorted({entry["model"] for entry in slots_info.values()})
    return {
        "schema": validated["schema"],
        "policy_version": validated.get("policy_version", "v1"),
        "slots": slots_info,
        "distinct_models": distinct_models,
        "resident_model_count": len(distinct_models),
        "slot_count": len(slots_info),
    }


def public_profile(value):
    result = copy.deepcopy(value)
    key = result["gateway"].pop("api_key", "")
    result["gateway"]["keySet"] = bool(key)
    return result


def _safe_path(path):
    path = Path(path).absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ProfileError("AI profile paths cannot contain symlinks")
    return path


class ProfileStore:
    def __init__(self, path=None):
        self.path = _safe_path(path or profile_path())

    def load(self):
        _safe_path(self.path)
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return validate_profile(default_profile())
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or (os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077))
            ):
                raise ProfileError("AI profile must be a private file owned by the application user")
            raw = stream.read(MAX_PROFILE_BYTES + 1)
        if len(raw) > MAX_PROFILE_BYTES:
            raise ProfileError("AI profile exceeds the size limit")
        try:
            value = json.loads(raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (ValueError, UnicodeDecodeError):
            raise ProfileError("AI profile is not valid JSON") from None
        return validate_profile(value)

    @contextlib.contextmanager
    def _writer_lock(self):
        with _LOCK:
            _safe_path(self.path.parent).mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_path = _safe_path(self.path.with_suffix(".lock"))
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or (os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077))
                ):
                    raise ProfileError("Invalid AI profile writer lock")
                if os.name == "nt":
                    import msvcrt

                    os.write(fd, b"0")
                    os.lseek(fd, 0, 0)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def save(self, value, *, expected_revision):
        if type(expected_revision) is not int or expected_revision < 0:
            raise ProfileError("Expected profile revision is required")
        with self._writer_lock():
            current = self.load()
            if current["revision"] != expected_revision:
                raise ProfileError("AI profile revision conflict; reload settings")
            candidate = self._candidate(value, current, current["revision"] + 1)
            fd, temp_name = tempfile.mkstemp(prefix=".ai-runtime-", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(candidate, stream, ensure_ascii=False, allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, self.path)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
            return public_profile(candidate)

    @staticmethod
    def _candidate(value, current, revision):
        candidate = copy.deepcopy(value)
        if not isinstance(candidate, dict) or not isinstance(candidate.get("gateway"), dict):
            raise ProfileError("Invalid AI profile")
        gateway = candidate["gateway"]
        gateway.pop("keySet", None)
        if "api_key" not in gateway:
            same_gateway = gateway_url(gateway.get("url")) == current["gateway"]["url"]
            gateway["api_key"] = current["gateway"]["api_key"] if same_gateway else ""
        candidate["revision"] = revision
        return validate_profile(candidate)

    def preview(self, value):
        """Validate an unsaved candidate without exposing or migrating a key."""
        current = self.load()
        return self._candidate(value, current, current["revision"])


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise GatewayError("OQLLM redirects are forbidden")


def _render_prompt_for_tokenization(payload) -> str:
    """Deterministically serialize messages, tools, response_format schemas, and decision state without truncation."""
    parts: list[str] = []
    messages = payload.get("messages")
    if messages is not None:
        if not isinstance(messages, list):
            raise ProfileError("Request messages must be a JSON array")
        for msg in messages:
            if not isinstance(msg, dict):
                raise ProfileError("Each message must be a JSON object")
            role = msg.get("role", "user")
            name = msg.get("name")
            header = f"{role}:{name}" if isinstance(name, str) and name else str(role)
            content = msg.get("content", "")
            content_str = (
                content
                if isinstance(content, str)
                else json.dumps(content, ensure_ascii=False, allow_nan=False, sort_keys=True)
            )
            extra_fields = {k: v for k, v in msg.items() if k not in {"role", "name", "content"}}
            extra = (
                "\n" + json.dumps(extra_fields, ensure_ascii=False, allow_nan=False, sort_keys=True)
                if extra_fields
                else ""
            )
            parts.append(f"<|im_start|>{header}\n{content_str}{extra}<|im_end|>")
    for section, tag in (("tools", "tools"), ("response_format", "response_format")):
        value = payload.get(section)
        if value is not None:
            parts.append(f"<|{tag}|>\n{json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)}<|end|>")
    for section in ("state", "questions"):
        value = payload.get(section)
        if value is not None:
            serialized = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)
            parts.append(f"<|{section}|>\n{serialized}<|end|>")
    return "\n".join(parts)


def _resolve_tokenizer(tokenizers, *, model: str | None, tokenizer_id: str | None):
    if tokenizers is None:
        return None
    if hasattr(tokenizers, "encode") or callable(tokenizers):
        return tokenizers
    if isinstance(tokenizers, dict):
        if tokenizer_id and tokenizer_id != "unknown" and tokenizer_id in tokenizers:
            return tokenizers[tokenizer_id]
        if model and model in tokenizers:
            return tokenizers[model]
        if "*" in tokenizers:
            return tokenizers["*"]
    return None


def _count_with_tokenizer(
    spec,
    rendered_text: str,
    *,
    tokenizer_id: str,
    tokenizer_revision: str,
    template_revision: str,
):
    if hasattr(spec, "encode"):
        encoded = spec.encode(rendered_text)
        return (
            len(encoded),
            getattr(spec, "tokenizer_id", getattr(spec, "name", tokenizer_id)),
            getattr(spec, "revision", getattr(spec, "tokenizer_revision", tokenizer_revision)),
            getattr(spec, "template_revision", template_revision),
            "encoder",
        )
    if callable(spec):
        out = spec(rendered_text)
        if isinstance(out, dict):
            count = out.get("prompt_tokens")
            if type(count) is not int or count < 0:
                raise ContextBudgetError("Tokenizer returned invalid prompt_tokens", reason="unknown_tokenizer")
            return (
                count,
                out.get("tokenizer_id", tokenizer_id),
                out.get("tokenizer_revision", tokenizer_revision),
                out.get("template_revision", template_revision),
                "callable",
            )
        if type(out) is int and out >= 0:
            return (
                out,
                getattr(spec, "tokenizer_id", tokenizer_id),
                getattr(spec, "revision", getattr(spec, "tokenizer_revision", tokenizer_revision)),
                getattr(spec, "template_revision", template_revision),
                "callable",
            )
    raise ContextBudgetError("Registered tokenizer could not encode prompt", reason="unknown_tokenizer")


def evaluate_context_budget(
    payload,
    *,
    context_size: int | None,
    reserved_output_tokens: int = 0,
    model: str | None = None,
    model_context: int | None = None,
    tokenizer=None,
    tokenizer_id: str | None = None,
    tokenizer_revision: str | None = None,
    template_revision: str | None = None,
    unknown_tokenizer_policy: str = "byte_bound",
    policy_version: str | None = None,
) -> dict[str, object]:
    """Compute a deterministic context budget admission receipt without silently truncating input sections."""
    if unknown_tokenizer_policy not in UNKNOWN_TOKENIZER_POLICIES:
        raise ProfileError(f"Unsupported unknown_tokenizer_policy: {unknown_tokenizer_policy}")
    if context_size is not None and (type(context_size) is not int or context_size < 1):
        raise ProfileError("Invalid context_size budget")
    if model_context is not None and (type(model_context) is not int or model_context < 1):
        raise ProfileError("Invalid model_context budget")
    if type(reserved_output_tokens) is not int or reserved_output_tokens < 0:
        raise ProfileError("Invalid reserved output token budget")
    contexts = [c for c in (context_size, model_context) if c is not None]
    effective_context = min(contexts) if contexts else None
    if effective_context is None:
        raise ProfileError("Invalid context_size budget")

    resolved_tok_id = tokenizer_id or "unknown"
    resolved_tok_rev = tokenizer_revision or ("unknown" if resolved_tok_id == "unknown" else "unspecified")
    resolved_tpl_rev = template_revision or "unknown"
    rendered = _render_prompt_for_tokenization(payload)

    base_receipt = {
        "effective_model": model,
        "policy_version": policy_version or "v1",
        "tokenizer_id": resolved_tok_id,
        "tokenizer_revision": resolved_tok_rev,
        "template_revision": resolved_tpl_rev,
        "tokenizer_exact": False,
        "tokenizer_method": "unknown",
        "unknown_tokenizer_policy": unknown_tokenizer_policy,
        "context_size": effective_context,
        "effective_context": effective_context,
        "reserved_output_tokens": reserved_output_tokens,
    }

    if tokenizer is not None and tokenizer != "unknown":
        prompt_tokens, tok_id, tok_rev, tpl_rev, method = _count_with_tokenizer(
            tokenizer,
            rendered,
            tokenizer_id=resolved_tok_id,
            tokenizer_revision=resolved_tok_rev,
            template_revision=resolved_tpl_rev,
        )
        exact = True
    elif unknown_tokenizer_policy == "fail_closed":
        return {
            **base_receipt,
            "prompt_tokens": None,
            "estimated_input_tokens": None,
            "total_tokens": None,
            "remaining_tokens": None,
            "admitted": False,
            "refusal_reason": (
                f"unknown_tokenizer: no verified tokenizer for model {model or '<unspecified>'} "
                "(policy=fail_closed)"
            ),
        }
    else:
        prompt_tokens = len(rendered.encode("utf-8")) if rendered else 0
        tok_id, tok_rev, tpl_rev = resolved_tok_id, resolved_tok_rev, resolved_tpl_rev
        method, exact = "byte_bound", False

    total_tokens = prompt_tokens + reserved_output_tokens
    remaining = effective_context - total_tokens
    admitted = total_tokens <= effective_context
    refusal_reason = (
        None
        if admitted
        else (
            f"context_budget_exceeded: prompt_tokens ({prompt_tokens}) + reserved_output_tokens "
            f"({reserved_output_tokens}) = {total_tokens} > effective_context ({effective_context})"
        )
    )
    return {
        **base_receipt,
        "tokenizer_id": tok_id,
        "tokenizer_revision": tok_rev,
        "template_revision": tpl_rev,
        "tokenizer_exact": exact,
        "tokenizer_method": method,
        "prompt_tokens": prompt_tokens,
        "estimated_input_tokens": prompt_tokens,
        "total_tokens": total_tokens,
        "remaining_tokens": remaining,
        "admitted": admitted,
        "refusal_reason": refusal_reason,
    }


def _raise_context_budget_error(receipt: dict[str, object]) -> None:
    reason = "unknown_tokenizer" if receipt["prompt_tokens"] is None else "context_budget_exceeded"
    if reason == "unknown_tokenizer":
        model = receipt["effective_model"] or "<unspecified>"
        raise ContextBudgetError(
            f"Unknown tokenizer refused dispatch for model {model}",
            admission=receipt,
            reason=reason,
        )
    raise ContextBudgetError(
        "Request exceeds configured context_size budget "
        f"({receipt['total_tokens']} > {receipt['effective_context']})",
        admission=receipt,
        reason=reason,
    )


def admit_context_budget(
    payload,
    *,
    context_size: int | None,
    reserved_output_tokens: int = 0,
    model: str | None = None,
    model_context: int | None = None,
    tokenizer=None,
    tokenizer_id: str | None = None,
    tokenizer_revision: str | None = None,
    template_revision: str | None = None,
    unknown_tokenizer_policy: str = "byte_bound",
    policy_version: str | None = None,
) -> dict[str, object]:
    """Admit prompt + reserved output tokens against effective context or raise ContextBudgetError."""
    receipt = evaluate_context_budget(
        payload,
        context_size=context_size,
        reserved_output_tokens=reserved_output_tokens,
        model=model,
        model_context=model_context,
        tokenizer=tokenizer,
        tokenizer_id=tokenizer_id,
        tokenizer_revision=tokenizer_revision,
        template_revision=template_revision,
        unknown_tokenizer_policy=unknown_tokenizer_policy,
        policy_version=policy_version,
    )
    if not receipt["admitted"]:
        _raise_context_budget_error(receipt)
    return receipt


class GatewayClient:
    def __init__(self, profile, *, application="heyasa", tokenizers=None, model_contexts=None):
        self.profile = validate_profile(profile)
        if not self.profile["enabled"]:
            raise ProfileError("AI gateway profile is disabled")
        self.application = application
        self.tokenizers = tokenizers
        self.model_contexts = dict(model_contexts) if model_contexts is not None else {}
        self.last_admission = None

    def _request(self, path, *, payload=None, timeout=30, role="configuration", request_id=None, application=None):
        gateway = self.profile["gateway"]
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode() if payload is not None else None
        if body is not None and len(body) > MAX_EXCHANGE_BYTES:
            raise ProfileError("AI request exceeds the size limit")
        headers = {
            "Content-Type": "application/json",
            "X-Subactor-Application": application or self.application,
            "X-Subactor-Function": role,
        }
        if request_id is not None:
            headers["X-Request-Id"] = request_id
        if gateway["api_key"]:
            headers["Authorization"] = "Bearer " + gateway["api_key"]
        request = Request(
            gateway["url"] + path, data=body, headers=headers, method="POST" if body is not None else "GET"
        )
        evidence = {}

        def observe(response):
            if request_id is not None:
                evidence["status"] = response.getcode()
                values = response.headers.get_all("X-OQLLM-Receipt-Id", [])
                if len(values) == 1 and re.fullmatch(r"[0-9a-f]{32}", values[0]):
                    evidence["receipt_id"] = values[0]

        try:
            with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout) as response:
                observe(response)
                raw = response.read(MAX_EXCHANGE_BYTES + 1)
        except HTTPError as error:
            with error:
                observe(error)
            raise GatewayError(
                "OQLLM inference was rejected", status=error.code, receipt_id=evidence.get("receipt_id")
            ) from None
        except (URLError, OSError, HTTPException):
            raise GatewayError("OQLLM inference could not be confirmed", **evidence) from None
        if len(raw) > MAX_EXCHANGE_BYTES:
            raise GatewayError("OQLLM response exceeds the size limit", **evidence)
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise GatewayError("OQLLM returned invalid JSON", **evidence) from None
        if not isinstance(result, dict) or result.get("error"):
            raise GatewayError("OQLLM returned an inference error", **evidence)
        return (result, evidence) if request_id is not None else result

    @contextlib.contextmanager
    def _generation_reservation(self, budget, reserved_output: int):
        if budget is None:
            yield reserved_output, {}
            return
        from .generation import GenerationBudget, output_count

        if not isinstance(budget, GenerationBudget):
            raise ProfileError("Invalid generation_budget instance")
        with budget._lock:
            if budget._unknown:
                raise ProfileError("Generation budget usage is unknown; refusing dispatch")
            available = max(0, budget._limit - budget._spent - budget._reserved)
            if available == 0:
                raise ProfileError("Generation budget exhausted")
            reserve = min(reserved_output, available) if reserved_output > 0 else available
            budget._reserved += reserve
        settlement: dict[str, object] = {"usage": None, "dispatched": False}
        try:
            yield reserve, settlement
        finally:
            count = output_count(settlement["usage"]) if settlement["dispatched"] else 0
            with budget._lock:
                budget._reserved -= reserve
                budget._unknown |= count is None
                if count is not None:
                    budget._spent += count

    def _resolve_target(self, target):
        slots = self.profile.get("slots", {})
        if isinstance(slots, dict) and target in slots:
            slot = slots[target]
            return {
                "target": target,
                "is_slot": True,
                "application": slot["route"]["application"],
                "function": slot["route"]["function"],
                "modality": slot["modality"],
                "model": slot["model"],
                "parameters": dict(slot["parameters"]),
                "budget": copy.deepcopy(slot["budget"]),
            }
        if target in (*ROLES, *AUTONOMY_ROLES):
            if target not in self.profile["roles"]:
                raise ProfileError(f"AI runtime profile does not configure role: {target}")
            cfg = self.profile["roles"][target]
            params = dict(cfg["parameters"])
            protocol = params.get("protocol", "openai") if target in {"llm", *AUTONOMY_ROLES} else None
            modality = (
                "decision"
                if (target == "decision" or (target == "selector" and protocol == "decision"))
                else (target if target in {"stt", "tts"} else "llm")
            )
            return {
                "target": target,
                "is_slot": False,
                "application": self.application,
                "function": target,
                "modality": modality,
                "model": cfg["model"],
                "parameters": params,
                "budget": None,
            }
        raise ProfileError("Invalid AI inference role or request")

    def _prepare_execution(self, target, payload, *, tokenizers=None):
        if not isinstance(payload, dict):
            raise ProfileError("Invalid AI inference role or request")
        resolved = self._resolve_target(target)
        parameters = resolved["parameters"]
        timeout = parameters.pop("timeout", 120)
        if "timeout" in payload:
            deadline = payload["timeout"]
            if type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= 0:
                raise ProfileError("Invalid caller inference deadline")
            timeout = min(timeout, deadline)
        modality = resolved["modality"]
        protocol = parameters.pop("protocol", "openai") if modality == "llm" else None
        is_decision = modality == "decision"
        is_llm = modality == "llm"
        if is_llm and "max_tokens" in payload:
            caller_cap = validate_parameters("llm", {"max_tokens": payload["max_tokens"]})["max_tokens"]
            parameters["max_tokens"] = min(caller_cap, parameters.get("max_tokens", caller_cap))

        budget_cfg = resolved["budget"]
        effective_model = resolved["model"]
        model_ctx = self.model_contexts.get(effective_model)
        if budget_cfg is not None:
            ctx_size = budget_cfg.get("context_size", parameters.get("context_size"))
            reserved_out = budget_cfg.get("reserved_output_tokens")
            if reserved_out is None:
                reserved_out = parameters.get("max_tokens", 0) if is_llm else 0
            elif is_llm and "max_tokens" in parameters:
                reserved_out = min(reserved_out, parameters["max_tokens"])
            tok_id = budget_cfg.get("tokenizer", "unknown")
            tok_rev = budget_cfg.get("tokenizer_revision", "unknown")
            tpl_rev = budget_cfg.get("template_revision", "unknown")
            unknown_policy = budget_cfg.get("unknown_tokenizer_policy", "fail_closed")
        else:
            ctx_size = parameters.get("context_size")
            reserved_out = parameters.get("max_tokens", 0) if is_llm else 0
            tok_id, tok_rev, tpl_rev = "unknown", "unknown", "unknown"
            unknown_policy = "byte_bound"

        tok_spec = _resolve_tokenizer(
            tokenizers if tokenizers is not None else self.tokenizers,
            model=effective_model,
            tokenizer_id=tok_id,
        )
        admission = None
        if (is_llm or is_decision) and (ctx_size is not None or model_ctx is not None):
            admission = evaluate_context_budget(
                payload,
                context_size=ctx_size,
                reserved_output_tokens=reserved_out,
                model=effective_model,
                model_context=model_ctx,
                tokenizer=tok_spec,
                tokenizer_id=tok_id,
                tokenizer_revision=tok_rev,
                template_revision=tpl_rev,
                unknown_tokenizer_policy=unknown_policy,
                policy_version=self.profile.get("policy_version", "v1"),
            )
            admission = {
                **admission,
                "target": resolved["target"],
                "application": resolved["application"],
                "function": resolved["function"],
                "modality": modality,
            }
        return resolved, parameters, timeout, protocol, admission, reserved_out

    def admit(self, target, payload, *, tokenizer=None):
        """Evaluate slot/role routing and context budget admission without dispatching."""
        _resolved, _params, _timeout, _proto, admission, _reserved = self._prepare_execution(
            target, payload, tokenizers=tokenizer
        )
        return admission

    def infer_decision_with_receipt(self, payload, *, request_id):
        """Return the decision body and transport evidence observed on this HTTP response."""
        if not isinstance(request_id, str) or not re.fullmatch(r"(?:[0-9a-f]{16}|[0-9a-f]{32})", request_id):
            raise ProfileError("Invalid decision request ID")
        return self._infer("decision", payload, request_id=request_id)

    def infer_slot(self, slot_name, payload, *, request_id=None, generation_budget=None):
        """Dispatch through a configured slot or role and return `(result, receipt)` with admission evidence."""
        if request_id is not None and (
            not isinstance(request_id, str) or not re.fullmatch(r"(?:[0-9a-f]{16}|[0-9a-f]{32})", request_id)
        ):
            raise ProfileError("Invalid inference request ID")
        result, transport, admission = self._infer_with_evidence(
            slot_name, payload, request_id=request_id, generation_budget=generation_budget
        )
        receipt = {**transport, "admission": admission}
        if generation_budget is not None:
            receipt["generation_remaining_tokens"] = generation_budget.remaining_tokens
        return result, receipt

    def infer(self, role, payload, *, generation_budget=None):
        result, _transport, _admission = self._infer_with_evidence(role, payload, generation_budget=generation_budget)
        return result

    def _infer(self, role, payload, *, request_id=None, generation_budget=None):
        result, transport, _admission = self._infer_with_evidence(
            role, payload, request_id=request_id, generation_budget=generation_budget
        )
        return (result, transport) if request_id is not None else result

    def _infer_with_evidence(self, target, payload, *, request_id=None, generation_budget=None):
        resolved, parameters, timeout, protocol, admission, reserved_out = self._prepare_execution(target, payload)
        if admission is not None:
            self.last_admission = copy.deepcopy(admission)
            if not admission["admitted"]:
                _raise_context_budget_error(admission)
        modality = resolved["modality"]
        app, fn, model = resolved["application"], resolved["function"], resolved["model"]
        is_decision = modality == "decision"
        is_llm = modality == "llm"

        with self._generation_reservation(generation_budget, reserved_out) as (budget_cap, settlement):
            if generation_budget is not None and is_llm:
                parameters["max_tokens"] = budget_cap
            if is_llm and protocol == "ollama":
                keep_alive = (
                    validate_parameters("decision", {"keep_alive": payload["keep_alive"]})["keep_alive"]
                    if "keep_alive" in payload
                    else parameters.pop("keep_alive", None)
                )
                names = {"max_tokens": "num_predict", "context_size": "num_ctx"}
                options = {names.get(name, name): value for name, value in parameters.items()}
                request = {
                    "model": model,
                    "messages": payload.get("messages", []),
                    "stream": False,
                    "options": options,
                    "timeout": timeout,
                }
                if keep_alive is not None:
                    request["keep_alive"] = keep_alive
                response_format = payload.get("response_format")
                if isinstance(response_format, dict):
                    kind = response_format.get("type")
                    if kind == "json_object":
                        request["format"] = "json"
                    elif kind == "json_schema":
                        request["format"] = response_format.get("json_schema", {}).get("schema")
                settlement["dispatched"] = True
                raw_resp = self._request(
                    "/api/chat", payload=request, timeout=timeout, role=fn, request_id=request_id, application=app
                )
                raw_body, transport = raw_resp if request_id is not None else (raw_resp, {})
                if not isinstance(raw_body.get("message"), dict):
                    raise GatewayError("OQLLM returned an invalid Ollama chat response")
                usage = {
                    "prompt_tokens": raw_body.get("prompt_eval_count"),
                    "completion_tokens": raw_body.get("eval_count"),
                }
                settlement["usage"] = usage
                return (
                    {
                        "model": raw_body.get("model", model),
                        "choices": [{"message": raw_body["message"]}],
                        "usage": usage,
                    },
                    transport,
                    admission,
                )
            if is_llm and ("keep_alive" in parameters or "keep_alive" in payload):
                raise ProfileError("Use the Ollama protocol for keep_alive residency control")
            if is_llm and set(parameters) & {"top_k", "context_size", "repeat_penalty"}:
                raise ProfileError("Use the Ollama protocol for native context/top-k/repetition controls")
            if is_decision:
                keep_alive = (
                    validate_parameters("decision", {"keep_alive": payload["keep_alive"]})["keep_alive"]
                    if "keep_alive" in payload
                    else parameters.get("keep_alive")
                )
                request = {**payload, "model": model, "offline": True, "timeout": timeout}
                if keep_alive is not None:
                    request["keep_alive"] = keep_alive
                settlement["dispatched"] = True
                raw_resp = self._request(
                    ENDPOINTS["decision"],
                    payload=request,
                    timeout=timeout,
                    role=fn,
                    request_id=request_id,
                    application=app,
                )
                body, transport = raw_resp if request_id is not None else (raw_resp, {})
                settlement["usage"] = body.get("usage") if isinstance(body, dict) else None
                return body, transport, admission
            request = {**payload, **parameters, "model": model}
            if is_llm:
                request["stream"] = False
            request["timeout"] = timeout
            endpoint = ENDPOINTS["llm"] if is_llm else ENDPOINTS[modality]
            settlement["dispatched"] = True
            raw_resp = self._request(
                endpoint, payload=request, timeout=timeout, role=fn, request_id=request_id, application=app
            )
            body, transport = raw_resp if request_id is not None else (raw_resp, {})
            settlement["usage"] = body.get("usage") if isinstance(body, dict) else None
            return body, transport, admission

    def capabilities(self):
        return self._request("/v1/ai/capabilities")


def capabilities():
    from .policy_config import load_policy_config

    return {
        "schema": "subllm.ai-capabilities/v1",
        "execution_mode": load_policy_config().execution.execution_mode,
        "profile_schema": SCHEMA,
        "supported_profile_schemas": list(SUPPORTED_SCHEMAS),
        "roles": {role: {"endpoint": ENDPOINTS[role], "parameters": copy.deepcopy(PARAMETERS[role])} for role in ROLES},
        "autonomy_roles": {
            role: {
                "endpoint": ENDPOINTS["decision"] if role == "selector" else ENDPOINTS["llm"],
                "parameters": copy.deepcopy(PARAMETERS[role]),
            }
            for role in AUTONOMY_ROLES
        },
        "named_slots": True,
        "unknown_tokenizer_policies": list(UNKNOWN_TOKENIZER_POLICIES),
        "switching": "new-request-snapshot",
        "stream_migration": False,
    }


@contextlib.contextmanager
def _bind_request_parameters(values):
    token = _REQUEST_PARAMETERS.set(values)
    try:
        yield
    finally:
        _REQUEST_PARAMETERS.reset(token)


@contextlib.contextmanager
def request_parameter_scope(payload):
    """Bind validated HTTP sampling controls to canonical SDK invocations."""
    values = {
        name: payload[name] for name in PARAMETERS["llm"] if name in payload and name not in {"timeout", "protocol"}
    }
    values = validate_parameters("llm", values)
    if set(values) & {"top_k", "context_size", "repeat_penalty"}:
        raise ProfileError("Native context/top-k/repetition controls require the Ollama API")
    if "reasoning_effort" in payload:
        effort = payload["reasoning_effort"]
        if not isinstance(effort, str) or effort not in ("none", "minimal", "low", "medium", "high", "xhigh"):
            raise ProfileError("Unsupported reasoning_effort")
        values["reasoning_effort"] = effort
    with _bind_request_parameters(values):
        yield


def request_parameters_active():
    return bool(_REQUEST_PARAMETERS.get())


@contextlib.contextmanager
def ollama_parameter_scope(options, *, allow_native_controls: bool = False):
    if not isinstance(options, dict):
        raise ProfileError("Ollama options must be a JSON object")
    aliases = {"num_predict": "max_tokens", "num_ctx": "context_size"}
    values = {aliases.get(name, name): value for name, value in options.items()}
    if set(values) - (set(PARAMETERS["llm"]) - {"protocol", "timeout"}):
        raise ProfileError("Unsupported options for a policy-routed model; use a native Ollama model")
    from .policy_config import load_policy_config

    if allow_native_controls or load_policy_config().execution.execution_mode == "local_only":
        validated = validate_parameters("llm", values)
        with _bind_request_parameters(validated):
            yield
        return
    with request_parameter_scope(values):
        yield


_OPENAI_SAMPLING_PARAMETERS = frozenset(
    {"temperature", "top_p", "max_tokens", "seed", "presence_penalty", "frequency_penalty", "stop"}
)
_OLLAMA_NATIVE_PARAMETERS = frozenset({"context_size", "top_k", "repeat_penalty"})
_OLLAMA_NATIVE_PROVIDERS = frozenset({"ollama", "minis"})


def applied_request_parameters():
    """Return a copy of the currently active request parameter overrides."""
    return dict(_REQUEST_PARAMETERS.get() or {})


def _supported_parameters_for_route(route):
    from .cli_common import CLI_EXECUTABLES

    if route.transport in CLI_EXECUTABLES:
        return _OPENAI_SAMPLING_PARAMETERS
    if route.provider in _OLLAMA_NATIVE_PROVIDERS and route.transport in {"ollama", "openai-compatible"}:
        return _OPENAI_SAMPLING_PARAMETERS | _OLLAMA_NATIVE_PARAMETERS
    if route.transport == "openai-compatible":
        if route.provider == "openrouter":
            return _OPENAI_SAMPLING_PARAMETERS | {"reasoning_effort"}
        return _OPENAI_SAMPLING_PARAMETERS
    if route.transport in {"anthropic", "gemini-sdk"}:
        return {"temperature", "top_p", "max_tokens"}
    return set()


def apply_request_parameters(route):
    values = _REQUEST_PARAMETERS.get()
    if not values:
        return route
    from .cli_common import CLI_EXECUTABLES

    supported = _supported_parameters_for_route(route)
    unsupported = sorted(set(values) - supported)
    if unsupported:
        from .errors import CompletionError

        names = ", ".join(unsupported)
        raise CompletionError(
            f"Provider {route.provider!r} transport {route.transport!r} does not support parameters: {names}",
            diagnostic_code="SUBLLM-PARAMETERS-UNSUPPORTED",
        )
    if route.transport in CLI_EXECUTABLES:
        return route
    parameters = {**route.model_parameters, **values}
    ceiling = route.model_parameters.get("max_tokens")
    if ceiling is not None and "max_tokens" in values:
        from .generation import token_limit

        parameters["max_tokens"] = min(token_limit(ceiling, legacy_string=True), values["max_tokens"])
    return replace(route, model_parameters=parameters)
