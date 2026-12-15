"""Dataclasses, constants, default catalogs, and environment overrides for SubLLM policy config."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from .errors import InvalidPolicyError
from .policy import APPLICATIONS, CATALOG_PROVIDER_DEFAULTS

SUBLLM_POLICY_FILE = "SUBLLM_POLICY_FILE"
SUBLLM_ATTEMPT_TIMEOUT_SECONDS = "SUBLLM_ATTEMPT_TIMEOUT_SECONDS"
SUBLLM_SLOW_RESPONSE_SECONDS = "SUBLLM_SLOW_RESPONSE_SECONDS"
SUBLLM_FAILURE_THRESHOLD = "SUBLLM_FAILURE_THRESHOLD"
SUBLLM_UNCREDITED_COOLDOWN_SECONDS = "SUBLLM_UNCREDITED_COOLDOWN_SECONDS"
SUBLLM_EXECUTION_MODE = "SUBLLM_EXECUTION_MODE"
EXECUTION_MODES = frozenset({"standard", "local_only"})
_REMOTE_BUILTIN_PROVIDERS = frozenset({"openrouter", "zai", "codex", "claude", "agy", "cursor"})
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CUSTOM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_\.-]{0,63}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class ProviderPolicyConfig:
    enabled: bool
    priority: int
    default_model: str


@dataclass(frozen=True)
class CustomProviderConfig:
    id: str
    api_base: str
    api_key_env: str = ""
    default_model: str = ""
    models: tuple[str, ...] = ()
    priority: int = 50
    enabled: bool = True
    routes: tuple[str, ...] = ("all",)
    model_parameters: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ApplicationPolicyConfig:
    name: str
    url: str


@dataclass(frozen=True)
class ExecutionPolicyConfig:
    failover_enabled: bool
    attempt_timeout_seconds: float
    slow_response_seconds: float
    cooldown_seconds: float
    failure_threshold: int
    max_attempts: int
    uncredited_cooldown_seconds: float = 3600.0
    max_output_tokens: int | None = None
    max_total_output_tokens: int | None = None
    execution_mode: str = "standard"


@dataclass(frozen=True)
class RuntimePolicyConfig:
    providers: Mapping[str, ProviderPolicyConfig]
    applications: Mapping[str, ApplicationPolicyConfig]
    execution: ExecutionPolicyConfig
    custom_providers: Mapping[str, CustomProviderConfig] = field(default_factory=lambda: MappingProxyType({}))
    source: Path | None = None
    source_role: str = "packaged-defaults"
    source_sha256: str | None = None


_DEFAULTS = MappingProxyType(
    {
        "zai": ProviderPolicyConfig(enabled=True, priority=0, default_model="glm-5.4"),
        "agy": ProviderPolicyConfig(enabled=True, priority=10, default_model="gemini-3.8-flash"),
        "codex-cli": ProviderPolicyConfig(enabled=True, priority=16, default_model="gpt-5.6-sol"),
        # CLI-authenticated executors spend a subscription, so they stay off until the operator opts in.
        "cursor-cli": ProviderPolicyConfig(enabled=False, priority=21, default_model="cursor-auto"),
        "agy-cli": ProviderPolicyConfig(enabled=False, priority=12, default_model="gemini-4-hydrogen-medium"),
        "claude-cli": ProviderPolicyConfig(enabled=False, priority=17, default_model="claude-sonnet-5"),
        "codex": ProviderPolicyConfig(enabled=True, priority=15, default_model="gpt-5.6-sol"),
        "claude": ProviderPolicyConfig(enabled=True, priority=18, default_model="claude-opus-5"),
        "cursor": ProviderPolicyConfig(enabled=True, priority=20, default_model="gpt-5.6-sol"),
        "ollama": ProviderPolicyConfig(enabled=True, priority=25, default_model="qwen3-coder:30b"),
        "openrouter": ProviderPolicyConfig(enabled=True, priority=30, default_model="glm-5.3-flash"),
    }
)

if CATALOG_PROVIDER_DEFAULTS is not None:
    _DEFAULTS = MappingProxyType(
        {name: ProviderPolicyConfig(**dict(value)) for name, value in CATALOG_PROVIDER_DEFAULTS.items()}
    )


_APPLICATION_DEFAULTS = MappingProxyType(
    {
        name: ApplicationPolicyConfig(name=application.title, url=application.url)
        for name, application in APPLICATIONS.items()
    }
)

_EXECUTION_DEFAULTS = ExecutionPolicyConfig(
    failover_enabled=True,
    attempt_timeout_seconds=12.0,
    slow_response_seconds=10.0,
    cooldown_seconds=60.0,
    failure_threshold=1,
    max_attempts=6,
    uncredited_cooldown_seconds=3600.0,
)


def normalize_execution_mode(raw: object, *, source: object) -> str:
    """Validate execution_mode policy values ('standard' or 'local_only')."""
    if not isinstance(raw, str):
        raise InvalidPolicyError(f"execution_mode must be 'standard' or 'local_only' in {source}")
    normalized = raw.strip().lower().replace("-", "_")
    if normalized not in EXECUTION_MODES:
        raise InvalidPolicyError(f"execution_mode must be 'standard' or 'local_only' in {source}")
    return normalized


def _environment_number(environment: Mapping[str, str], name: str, default: float) -> float:
    raw = environment.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidPolicyError(f"runtime {name} must be a number") from exc
    if not 0.1 <= value <= 3600.0:
        raise InvalidPolicyError(f"runtime {name} must be from 0.1 to 3600")
    return value


def normalize_timeout_key_part(value: str) -> str:
    """Normalize model or provider name for environment variable lookup."""
    return re.sub(r"[^A-Za-z0-9]+", "_", value.strip()).strip("_").upper()


def _policy_environment(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    """Read non-secret policy settings without triggering remote Lockerless key leases."""
    from .credential_env import merged_environment

    environment = os.environ if environ is None else environ
    if environment.get("SUBLLM_CREDENTIAL_SOURCE", "process").strip() == "lockerless":
        return environment
    return merged_environment(environ=environ)


def resolve_attempt_timeout(
    provider: str, model: str, *, environ: Mapping[str, str] | None = None, default: float = 30.0, input_chars: int = 0
) -> float:
    """Resolve attempt timeout for a specific provider and model."""
    env = _policy_environment(environ)
    norm_provider, norm_model = normalize_timeout_key_part(provider), normalize_timeout_key_part(model)
    candidates: list[str] = []
    if norm_provider and norm_model:
        candidates.append(f"SUBLLM_TIMEOUT_{norm_provider}_{norm_model}")
    if norm_model:
        candidates.extend((f"SUBLLM_TIMEOUT_MODEL_{norm_model}", f"SUBLLM_TIMEOUT_{norm_model}"))
    if norm_provider:
        candidates.extend((f"SUBLLM_TIMEOUT_PROVIDER_{norm_provider}", f"SUBLLM_TIMEOUT_{norm_provider}"))
    candidates.extend((SUBLLM_ATTEMPT_TIMEOUT_SECONDS, "SUBLLM_TIMEOUT_SECONDS", "SUBLLM_TIMEOUT_DEFAULT"))
    for key in candidates:
        if key in env:
            return _environment_number(env, key, default)
    return _environment_number({"policy_timeout": str(default)}, "policy_timeout", default)


def _env_int_override(environment: Mapping[str, str], name: str, default: int) -> int:
    if name not in environment:
        return default
    try:
        value = int(environment[name])
    except (ValueError, TypeError) as exc:
        raise InvalidPolicyError(f"runtime {name} must be an integer") from exc
    if not 1 <= value <= 100:
        raise InvalidPolicyError(f"runtime {name} must be from 1 to 100")
    return value


def _env_uncredited_cooldown(environment: Mapping[str, str], default: float) -> float:
    if SUBLLM_UNCREDITED_COOLDOWN_SECONDS not in environment:
        return default
    try:
        value = float(environment[SUBLLM_UNCREDITED_COOLDOWN_SECONDS])
    except (ValueError, TypeError) as exc:
        raise InvalidPolicyError(f"runtime {SUBLLM_UNCREDITED_COOLDOWN_SECONDS} must be a number") from exc
    if not 0.0 <= value <= 604_800.0:
        raise InvalidPolicyError(f"runtime {SUBLLM_UNCREDITED_COOLDOWN_SECONDS} must be from 0 to 604800")
    return value


def _execution_with_environment(
    execution: ExecutionPolicyConfig, environ: Mapping[str, str] | None
) -> ExecutionPolicyConfig:
    environment = _policy_environment(environ)
    attempt_timeout = execution.attempt_timeout_seconds
    for key in (SUBLLM_ATTEMPT_TIMEOUT_SECONDS, "SUBLLM_TIMEOUT_SECONDS", "SUBLLM_TIMEOUT_DEFAULT"):
        if key in environment:
            attempt_timeout = _environment_number(environment, key, attempt_timeout)
            break
    if SUBLLM_SLOW_RESPONSE_SECONDS in environment:
        slow_response = _environment_number(environment, SUBLLM_SLOW_RESPONSE_SECONDS, execution.slow_response_seconds)
        if slow_response > attempt_timeout:
            raise InvalidPolicyError(
                f"runtime {SUBLLM_SLOW_RESPONSE_SECONDS} must not exceed {SUBLLM_ATTEMPT_TIMEOUT_SECONDS}"
            )
    else:
        slow_response = min(execution.slow_response_seconds, attempt_timeout)
    execution_mode = execution.execution_mode
    if SUBLLM_EXECUTION_MODE in environment:
        execution_mode = normalize_execution_mode(environment[SUBLLM_EXECUTION_MODE], source=SUBLLM_EXECUTION_MODE)
    return ExecutionPolicyConfig(
        failover_enabled=execution.failover_enabled,
        attempt_timeout_seconds=attempt_timeout,
        slow_response_seconds=slow_response,
        cooldown_seconds=execution.cooldown_seconds,
        failure_threshold=_env_int_override(environment, SUBLLM_FAILURE_THRESHOLD, execution.failure_threshold),
        max_attempts=execution.max_attempts,
        uncredited_cooldown_seconds=_env_uncredited_cooldown(environment, execution.uncredited_cooldown_seconds),
        max_output_tokens=execution.max_output_tokens,
        max_total_output_tokens=execution.max_total_output_tokens,
        execution_mode=execution_mode,
    )


def is_local_only_route(route: object) -> bool:
    """Return True when a resolved/configured route targets only local loopback HTTP inference."""
    provider = getattr(route, "provider", None)
    transport = getattr(route, "transport", None)
    api_base = getattr(route, "api_base", "")
    if provider in _REMOTE_BUILTIN_PROVIDERS or transport != "openai-compatible" or not isinstance(api_base, str):
        return False
    try:
        parsed = urlsplit(api_base)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and parsed.hostname in _LOCAL_HOSTS
