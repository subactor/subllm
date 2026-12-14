"""Validation helpers for SubLLM runtime policy configuration."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from .errors import CompletionError, InvalidPolicyError
from .generation import token_limit
from .policy import MODELS
from .policy_config_types import (
    _CUSTOM_ID_RE,
    _DEFAULTS,
    _ENV_NAME_RE,
    _LOCAL_HOSTS,
    EXECUTION_MODES,
    ApplicationPolicyConfig,
    CustomProviderConfig,
    ExecutionPolicyConfig,
    ProviderPolicyConfig,
)

_EXECUTION_REQUIRED_KEYS = frozenset({
    "failover_enabled", "attempt_timeout_seconds", "slow_response_seconds",
    "cooldown_seconds", "failure_threshold", "max_attempts",
})
_EXECUTION_ALLOWED_KEYS = _EXECUTION_REQUIRED_KEYS | frozenset({
    "uncredited_cooldown_seconds", "max_output_tokens", "max_total_output_tokens", "execution_mode",
})
_CUSTOM_ALLOWED_FIELDS = frozenset({
    "api_base", "api_key_env", "default_model", "models", "priority", "enabled", "routes", "model_parameters",
})


def _normalize_execution_mode(raw: object, *, source: object) -> str:
    """Validate execution_mode policy values ('standard' or 'local_only')."""
    if not isinstance(raw, str):
        raise InvalidPolicyError(f"execution_mode must be 'standard' or 'local_only' in {source}")
    normalized = raw.strip().lower().replace("-", "_")
    if normalized not in EXECUTION_MODES:
        raise InvalidPolicyError(f"execution_mode must be 'standard' or 'local_only' in {source}")
    return normalized


def _bounded_number(raw: object, *, name: str, minimum: float, maximum: float, source: Path) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise InvalidPolicyError(f"execution {name} must be a number in {source}")
    value = float(raw)
    if not minimum <= value <= maximum:
        raise InvalidPolicyError(f"execution {name} must be from {minimum:g} to {maximum:g} in {source}")
    return value


def _generation_limit(value, *, name, source):
    if value is None:
        return None
    try:
        return token_limit(value)
    except CompletionError:
        raise InvalidPolicyError(f"{name} must be a positive bounded integer in {source}") from None


def _validate_bounded_int(raw: object, *, minimum: int, maximum: int, message: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not minimum <= raw <= maximum:
        raise InvalidPolicyError(message)
    return raw


def _validate_provider(name: str, raw: object, *, source: Path) -> ProviderPolicyConfig:
    if not isinstance(raw, dict) or set(raw) != {"enabled", "priority", "default_model"}:
        raise InvalidPolicyError(f"invalid provider settings for {name} in {source}")
    enabled = raw["enabled"]
    if not isinstance(enabled, bool):
        raise InvalidPolicyError(f"provider {name} enabled must be boolean in {source}")
    priority = _validate_bounded_int(
        raw["priority"], minimum=0, maximum=10_000,
        message=f"provider {name} priority must be an integer from 0 to 10000 in {source}",
    )
    default_model = raw["default_model"]
    if not isinstance(default_model, str) or default_model not in MODELS:
        raise InvalidPolicyError(f"unknown default model for provider {name} in {source}")
    model = MODELS[default_model]
    if model.forbidden:
        raise InvalidPolicyError(f"forbidden default model for provider {name}: {default_model}")
    if name not in model.providers:
        raise InvalidPolicyError(f"model {default_model} is unavailable through provider {name}")
    return ProviderPolicyConfig(enabled=enabled, priority=priority, default_model=default_model)


def _validate_application_url(name: str, url: object, *, source: Path) -> str:
    if not isinstance(url, str):
        raise InvalidPolicyError(f"application {name} URL must be HTTPS in {source}")
    parsed = urlsplit(url)
    has_disallowed_parts = parsed.username or parsed.password or parsed.query or parsed.fragment
    if parsed.scheme != "https" or not parsed.netloc or has_disallowed_parts:
        raise InvalidPolicyError(
            f"application {name} URL must be a public HTTPS URL without credentials or query in {source}"
        )
    return url


def _validate_application(name: str, raw: object, *, source: Path) -> ApplicationPolicyConfig:
    if not 6 <= len(name) <= 128:
        raise InvalidPolicyError(f"application ID {name} must contain 6 to 128 characters")
    if not isinstance(raw, dict) or set(raw) != {"name", "url"}:
        raise InvalidPolicyError(f"invalid application settings for {name} in {source}")
    display_name = raw["name"]
    if not isinstance(display_name, str) or not display_name or display_name != display_name.strip():
        raise InvalidPolicyError(f"application {name} name must be a non-empty trimmed string in {source}")
    if len(display_name) > 100:
        raise InvalidPolicyError(f"application {name} name must not exceed 100 characters in {source}")
    url = _validate_application_url(name, raw["url"], source=source)
    return ApplicationPolicyConfig(name=display_name, url=url)


def _validate_execution(raw: object, *, source: Path) -> ExecutionPolicyConfig:
    if not isinstance(raw, dict) or not (_EXECUTION_REQUIRED_KEYS <= set(raw) <= _EXECUTION_ALLOWED_KEYS):
        raise InvalidPolicyError(f"invalid execution settings in {source}")
    enabled = raw["failover_enabled"]
    if not isinstance(enabled, bool):
        raise InvalidPolicyError(f"execution failover_enabled must be boolean in {source}")
    failure_threshold = _validate_bounded_int(
        raw["failure_threshold"], minimum=1, maximum=10,
        message=f"execution failure_threshold must be an integer from 1 to 10 in {source}",
    )
    max_attempts = _validate_bounded_int(
        raw["max_attempts"], minimum=1, maximum=10,
        message=f"execution max_attempts must be an integer from 1 to 10 in {source}",
    )
    attempt_timeout = _bounded_number(
        raw["attempt_timeout_seconds"], name="attempt_timeout_seconds", minimum=0.1, maximum=3600.0, source=source
    )
    slow_response = _bounded_number(
        raw["slow_response_seconds"], name="slow_response_seconds", minimum=0.1, maximum=3600.0, source=source
    )
    if slow_response > attempt_timeout:
        raise InvalidPolicyError(
            f"execution slow_response_seconds must not exceed attempt_timeout_seconds in {source}"
        )
    uncredited_cooldown = 3600.0
    if "uncredited_cooldown_seconds" in raw:
        uncredited_cooldown = _bounded_number(
            raw["uncredited_cooldown_seconds"],
            name="uncredited_cooldown_seconds",
            minimum=0.0,
            maximum=604_800.0,
            source=source,
        )
    return ExecutionPolicyConfig(
        failover_enabled=enabled,
        attempt_timeout_seconds=attempt_timeout,
        slow_response_seconds=slow_response,
        cooldown_seconds=_bounded_number(
            raw["cooldown_seconds"], name="cooldown_seconds", minimum=0.0, maximum=86_400.0, source=source
        ),
        failure_threshold=failure_threshold,
        max_attempts=max_attempts,
        uncredited_cooldown_seconds=uncredited_cooldown,
        max_output_tokens=_generation_limit(raw.get("max_output_tokens"), name="max_output_tokens", source=source),
        max_total_output_tokens=_generation_limit(
            raw.get("max_total_output_tokens"), name="max_total_output_tokens", source=source
        ),
        execution_mode=(
            _normalize_execution_mode(raw["execution_mode"], source=source) if "execution_mode" in raw else "standard"
        ),
    )


def _is_localhost_url(parsed) -> bool:
    host_part = parsed.netloc.split(":")[0] if parsed.netloc else ""
    return parsed.hostname in _LOCAL_HOSTS or host_part in _LOCAL_HOSTS


def _validate_custom_api_base(name: str, raw: dict[str, object], *, source: Path) -> str:
    if "api_base" not in raw:
        raise InvalidPolicyError(f"custom provider '{name}' missing required field 'api_base' in {source}")
    api_base = raw["api_base"]
    if not isinstance(api_base, str) or not api_base.strip():
        raise InvalidPolicyError(f"custom provider '{name}' api_base must be a non-empty string in {source}")
    clean = api_base.strip()
    parsed = urlsplit(clean)
    if _is_localhost_url(parsed):
        if parsed.scheme not in {"http", "https"}:
            raise InvalidPolicyError(f"custom provider '{name}' localhost api_base must use http or https in {source}")
    elif parsed.scheme != "https":
        raise InvalidPolicyError(f"custom provider '{name}' remote api_base must use https in {source}")
    has_extras = parsed.username or parsed.password or parsed.query or parsed.fragment
    if has_extras or not parsed.netloc:
        raise InvalidPolicyError(
            f"custom provider '{name}' api_base must not contain credentials, query or fragment in {source}"
        )
    return clean.rstrip("/")


def _validate_custom_api_key_env(name: str, raw: dict[str, object], *, source: Path) -> str:
    api_key_env = raw.get("api_key_env", "")
    if not isinstance(api_key_env, str):
        raise InvalidPolicyError(f"custom provider '{name}' api_key_env must be string in {source}")
    api_key_env = api_key_env.strip()
    if api_key_env and not _ENV_NAME_RE.match(api_key_env):
        raise InvalidPolicyError(
            f"custom provider '{name}' api_key_env '{api_key_env}' is not a valid environment variable name in {source}"
        )
    return api_key_env


def _validate_custom_models(name: str, raw: dict[str, object], *, source: Path) -> tuple[str, tuple[str, ...]]:
    raw_models = raw.get("models")
    models: tuple[str, ...] = ()
    if raw_models is not None:
        if not isinstance(raw_models, (list, tuple)) or not raw_models:
            raise InvalidPolicyError(f"custom provider '{name}' models must be a non-empty list in {source}")
        models = tuple(str(m).strip() for m in raw_models)
        if any(not m for m in models):
            raise InvalidPolicyError(f"custom provider '{name}' model names cannot be empty in {source}")
    default_model = raw.get("default_model", "")
    if not isinstance(default_model, str):
        raise InvalidPolicyError(f"custom provider '{name}' default_model must be string in {source}")
    default_model = default_model.strip() or (models[0] if models else name)
    if default_model not in models:
        models = (default_model, *models)
    return default_model, models


def _validate_custom_routes(name: str, raw: dict[str, object], *, source: Path) -> tuple[str, ...]:
    raw_routes = raw.get("routes")
    if raw_routes is None:
        return ("all",)
    if not isinstance(raw_routes, (list, tuple)):
        raise InvalidPolicyError(f"custom provider '{name}' routes must be a list in {source}")
    return tuple(str(r).strip() for r in raw_routes)


def _validate_custom_model_parameters(
    name: str, raw: dict[str, object], *, source: Path
) -> tuple[tuple[str, str], ...]:
    raw_parameters = raw.get("model_parameters", {})
    if not isinstance(raw_parameters, dict) or set(raw_parameters) - {"reasoning_effort", "max_tokens"}:
        raise InvalidPolicyError(
            f"custom provider '{name}' model_parameters must contain only reasoning_effort and max_tokens in {source}"
        )
    model_parameters: dict[str, str] = {}
    if "max_tokens" in raw_parameters:
        model_parameters["max_tokens"] = str(
            _generation_limit(raw_parameters["max_tokens"], name="model_parameters.max_tokens", source=source)
        )
    if "reasoning_effort" in raw_parameters:
        effort = raw_parameters["reasoning_effort"]
        if not isinstance(effort, str) or effort not in {"low", "medium", "high", "none"}:
            raise InvalidPolicyError(
                f"custom provider '{name}' reasoning_effort must be low, medium, high or none in {source}"
            )
        model_parameters["reasoning_effort"] = effort
    return tuple(sorted(model_parameters.items()))


def _validate_custom_provider(
    name: str, raw: object, *, source: Path, defaults: Mapping[str, ProviderPolicyConfig] = _DEFAULTS
) -> CustomProviderConfig:
    if not isinstance(name, str) or not _CUSTOM_ID_RE.match(name):
        raise InvalidPolicyError(f"invalid custom provider name '{name}' in {source}")
    if name in defaults:
        raise InvalidPolicyError(f"custom provider '{name}' conflicts with built-in provider in {source}")
    if not isinstance(raw, dict):
        raise InvalidPolicyError(f"custom provider '{name}' must be a table in {source}")
    unknown = set(raw) - _CUSTOM_ALLOWED_FIELDS
    if unknown:
        raise InvalidPolicyError(f"unknown fields {unknown} for custom provider '{name}' in {source}")
    api_base = _validate_custom_api_base(name, raw, source=source)
    api_key_env = _validate_custom_api_key_env(name, raw, source=source)
    default_model, models = _validate_custom_models(name, raw, source=source)
    priority = _validate_bounded_int(
        raw.get("priority", 50), minimum=0, maximum=10_000,
        message=f"custom provider '{name}' priority must be an integer from 0 to 10000 in {source}",
    )
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise InvalidPolicyError(f"custom provider '{name}' enabled must be boolean in {source}")
    routes = _validate_custom_routes(name, raw, source=source)
    model_parameters = _validate_custom_model_parameters(name, raw, source=source)
    return CustomProviderConfig(
        id=name, api_base=api_base, api_key_env=api_key_env, default_model=default_model,
        models=models, priority=priority, enabled=enabled, routes=routes, model_parameters=model_parameters,
    )
