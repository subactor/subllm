from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from .errors import CompletionError, InvalidPolicyError
from .generation import token_limit
from .policy import (
    APPLICATIONS,
    CATALOG_PROVIDER_DEFAULTS,
    LEGACY_APPLICATION_IDS,
    MODELS,
    ProviderSpec,
    clear_custom_providers,
    register_custom_provider,
)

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
    _DEFAULTS = MappingProxyType({name: ProviderPolicyConfig(**dict(value))
                                 for name, value in CATALOG_PROVIDER_DEFAULTS.items()})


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


def _environment_number(
    environment: Mapping[str, str],
    name: str,
    default: float,
) -> float:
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


def resolve_attempt_timeout(
    provider: str,
    model: str,
    *,
    environ: Mapping[str, str] | None = None,
    default: float = 30.0,
    input_chars: int = 0,
) -> float:
    """Resolve attempt timeout for a specific provider and model.

    Precedence order:
    1. SUBLLM_TIMEOUT_{PROVIDER}_{MODEL} (e.g. SUBLLM_TIMEOUT_AGY_GEMINI_3_8_FLASH)
    2. SUBLLM_TIMEOUT_MODEL_{MODEL} (e.g. SUBLLM_TIMEOUT_MODEL_GEMINI_3_8_FLASH)
    3. SUBLLM_TIMEOUT_{MODEL} (e.g. SUBLLM_TIMEOUT_GEMINI_3_8_FLASH)
    4. SUBLLM_TIMEOUT_PROVIDER_{PROVIDER} (e.g. SUBLLM_TIMEOUT_PROVIDER_AGY)
    5. SUBLLM_TIMEOUT_{PROVIDER} (e.g. SUBLLM_TIMEOUT_AGY)
    6. SUBLLM_ATTEMPT_TIMEOUT_SECONDS
    7. SUBLLM_TIMEOUT_SECONDS
    8. SUBLLM_TIMEOUT_DEFAULT
    9. Default fallback (policy attempt_timeout_seconds)

    Input size never increases an explicitly configured limit.
    """
    from .credential_env import merged_environment

    env = merged_environment(environ=environ)
    norm_provider = normalize_timeout_key_part(provider)
    norm_model = normalize_timeout_key_part(model)

    candidates: list[str] = []
    if norm_provider and norm_model:
        candidates.append(f"SUBLLM_TIMEOUT_{norm_provider}_{norm_model}")
    if norm_model:
        candidates.append(f"SUBLLM_TIMEOUT_MODEL_{norm_model}")
        candidates.append(f"SUBLLM_TIMEOUT_{norm_model}")
    if norm_provider:
        candidates.append(f"SUBLLM_TIMEOUT_PROVIDER_{norm_provider}")
        candidates.append(f"SUBLLM_TIMEOUT_{norm_provider}")
    candidates.extend([
        SUBLLM_ATTEMPT_TIMEOUT_SECONDS,
        "SUBLLM_TIMEOUT_SECONDS",
        "SUBLLM_TIMEOUT_DEFAULT",
    ])

    for key in candidates:
        if key in env:
            return _environment_number(env, key, default)
    return _environment_number({'policy_timeout': str(default)}, 'policy_timeout', default)


def _execution_with_environment(
    execution: ExecutionPolicyConfig,
    environ: Mapping[str, str] | None,
) -> ExecutionPolicyConfig:
    from .credential_env import merged_environment

    environment = merged_environment(environ=environ)
    attempt_timeout = execution.attempt_timeout_seconds
    for key in (
        SUBLLM_ATTEMPT_TIMEOUT_SECONDS,
        "SUBLLM_TIMEOUT_SECONDS",
        "SUBLLM_TIMEOUT_DEFAULT",
    ):
        if key in environment:
            attempt_timeout = _environment_number(
                environment,
                key,
                attempt_timeout,
            )
            break

    if SUBLLM_SLOW_RESPONSE_SECONDS in environment:
        slow_response = _environment_number(
            environment,
            SUBLLM_SLOW_RESPONSE_SECONDS,
            execution.slow_response_seconds,
        )
        if slow_response > attempt_timeout:
            raise InvalidPolicyError(
                f"runtime {SUBLLM_SLOW_RESPONSE_SECONDS} must not exceed "
                f"{SUBLLM_ATTEMPT_TIMEOUT_SECONDS}"
            )
    else:
        slow_response = min(execution.slow_response_seconds, attempt_timeout)

    failure_threshold = execution.failure_threshold
    if SUBLLM_FAILURE_THRESHOLD in environment:
        try:
            failure_threshold = int(environment[SUBLLM_FAILURE_THRESHOLD])
        except (ValueError, TypeError) as exc:
            raise InvalidPolicyError('runtime SUBLLM_FAILURE_THRESHOLD must be an integer') from exc
        if not 1 <= failure_threshold <= 100:
            raise InvalidPolicyError('runtime SUBLLM_FAILURE_THRESHOLD must be from 1 to 100')

    uncredited_cooldown = execution.uncredited_cooldown_seconds
    if SUBLLM_UNCREDITED_COOLDOWN_SECONDS in environment:
        raw_uncredited = environment[SUBLLM_UNCREDITED_COOLDOWN_SECONDS]
        try:
            uncredited_cooldown = float(raw_uncredited)
        except (ValueError, TypeError) as exc:
            raise InvalidPolicyError(f"runtime {SUBLLM_UNCREDITED_COOLDOWN_SECONDS} must be a number") from exc
        if not 0.0 <= uncredited_cooldown <= 604_800.0:
            raise InvalidPolicyError(f"runtime {SUBLLM_UNCREDITED_COOLDOWN_SECONDS} must be from 0 to 604800")

    execution_mode = execution.execution_mode
    if SUBLLM_EXECUTION_MODE in environment:
        execution_mode = _normalize_execution_mode(environment[SUBLLM_EXECUTION_MODE], source=SUBLLM_EXECUTION_MODE)

    return ExecutionPolicyConfig(
        failover_enabled=execution.failover_enabled,
        attempt_timeout_seconds=attempt_timeout,
        slow_response_seconds=slow_response,
        cooldown_seconds=execution.cooldown_seconds,
        failure_threshold=failure_threshold,
        max_attempts=execution.max_attempts,
        uncredited_cooldown_seconds=uncredited_cooldown,
        max_output_tokens=execution.max_output_tokens,
        max_total_output_tokens=execution.max_total_output_tokens,
        execution_mode=execution_mode,
    )


def _normalize_execution_mode(raw: object, *, source: object) -> str:
    """Validate execution_mode policy values ('standard' or 'local_only')."""
    if not isinstance(raw, str):
        raise InvalidPolicyError(f"execution_mode must be 'standard' or 'local_only' in {source}")
    normalized = raw.strip().lower().replace("-", "_")
    if normalized not in EXECUTION_MODES:
        raise InvalidPolicyError(f"execution_mode must be 'standard' or 'local_only' in {source}")
    return normalized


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


def find_policy_file(
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    scope_root: Path | None = None,
    defaults_only: bool = False,
) -> Path | None:
    environment = os.environ if environ is None else environ
    if type(defaults_only) is not bool:
        raise InvalidPolicyError("defaults_only must be boolean")
    if defaults_only:
        return None
    working_directory = (cwd or Path.cwd()).absolute()
    _no_policy_symlinks(working_directory)
    if scope_root is not None:
        scope_root = Path(scope_root).absolute()
        _no_policy_symlinks(scope_root)
        if not working_directory.is_relative_to(scope_root):
            raise InvalidPolicyError("policy discovery scope must contain cwd")
    configured = environment.get(SUBLLM_POLICY_FILE, "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = working_directory / path
        _no_policy_symlinks(path, allow_parent=True)
        return Path(os.path.abspath(path))
    if scope_root is None:
        scope_root = next((p for p in (working_directory, *working_directory.parents)
                           if (p / ".git").exists() or (p / "pyproject.toml").is_file()
                           or (p / "package.json").is_file()), working_directory)
    for root in (working_directory, *working_directory.parents):
        candidate = root / "subllm.toml"
        if candidate.is_symlink() or candidate.is_file():
            _no_policy_symlinks(candidate)
            return candidate
        if root == scope_root:
            break
    return None


def _no_policy_symlinks(path: Path, *, allow_parent: bool = False) -> None:
    if (not allow_parent and ".." in path.parts) or any(p.is_symlink() for p in (path, *path.parents)):
        raise InvalidPolicyError("policy discovery rejects symlink redirection and parent escapes")


def _validate_provider(name: str, raw: object, *, source: Path) -> ProviderPolicyConfig:
    if not isinstance(raw, dict) or set(raw) != {"enabled", "priority", "default_model"}:
        raise InvalidPolicyError(f"invalid provider settings for {name} in {source}")
    enabled = raw["enabled"]
    priority = raw["priority"]
    default_model = raw["default_model"]
    if not isinstance(enabled, bool):
        raise InvalidPolicyError(f"provider {name} enabled must be boolean in {source}")
    if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 10_000:
        raise InvalidPolicyError(f"provider {name} priority must be an integer from 0 to 10000 in {source}")
    if not isinstance(default_model, str) or default_model not in MODELS:
        raise InvalidPolicyError(f"unknown default model for provider {name} in {source}")
    model = MODELS[default_model]
    if model.forbidden:
        raise InvalidPolicyError(f"forbidden default model for provider {name}: {default_model}")
    if name not in model.providers:
        raise InvalidPolicyError(f"model {default_model} is unavailable through provider {name}")
    return ProviderPolicyConfig(enabled=enabled, priority=priority, default_model=default_model)


def _validate_application(name: str, raw: object, *, source: Path) -> ApplicationPolicyConfig:
    if not 6 <= len(name) <= 128:
        raise InvalidPolicyError(f"application ID {name} must contain 6 to 128 characters")
    if not isinstance(raw, dict) or set(raw) != {"name", "url"}:
        raise InvalidPolicyError(f"invalid application settings for {name} in {source}")
    display_name = raw["name"]
    url = raw["url"]
    if not isinstance(display_name, str) or not display_name or display_name != display_name.strip():
        raise InvalidPolicyError(f"application {name} name must be a non-empty trimmed string in {source}")
    if len(display_name) > 100:
        raise InvalidPolicyError(f"application {name} name must not exceed 100 characters in {source}")
    if not isinstance(url, str):
        raise InvalidPolicyError(f"application {name} URL must be HTTPS in {source}")
    parsed = urlsplit(url)
    invalid_url = (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    )
    if invalid_url:
        raise InvalidPolicyError(
            f"application {name} URL must be a public HTTPS URL without credentials or query in {source}"
        )
    return ApplicationPolicyConfig(name=display_name, url=url)


def _bounded_number(
    raw: object,
    *,
    name: str,
    minimum: float,
    maximum: float,
    source: Path,
) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise InvalidPolicyError(f"execution {name} must be a number in {source}")
    value = float(raw)
    if not minimum <= value <= maximum:
        raise InvalidPolicyError(
            f"execution {name} must be from {minimum:g} to {maximum:g} in {source}"
        )
    return value


def _generation_limit(value, *, name, source):
    if value is None:
        return None
    try:
        return token_limit(value)
    except CompletionError:
        raise InvalidPolicyError(f"{name} must be a positive bounded integer in {source}") from None


def _validate_execution(raw: object, *, source: Path) -> ExecutionPolicyConfig:
    required = {
        "failover_enabled",
        "attempt_timeout_seconds",
        "slow_response_seconds",
        "cooldown_seconds",
        "failure_threshold",
        "max_attempts",
    }
    allowed = required | {
        "uncredited_cooldown_seconds", "max_output_tokens", "max_total_output_tokens", "execution_mode",
    }
    if not isinstance(raw, dict) or not (required <= set(raw) <= allowed):
        raise InvalidPolicyError(f"invalid execution settings in {source}")
    enabled = raw["failover_enabled"]
    if not isinstance(enabled, bool):
        raise InvalidPolicyError(f"execution failover_enabled must be boolean in {source}")
    failure_threshold = raw["failure_threshold"]
    max_attempts = raw["max_attempts"]
    if (
        isinstance(failure_threshold, bool)
        or not isinstance(failure_threshold, int)
        or not 1 <= failure_threshold <= 10
    ):
        raise InvalidPolicyError(f"execution failure_threshold must be an integer from 1 to 10 in {source}")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not 1 <= max_attempts <= 10:
        raise InvalidPolicyError(f"execution max_attempts must be an integer from 1 to 10 in {source}")
    attempt_timeout = _bounded_number(
        raw["attempt_timeout_seconds"],
        name="attempt_timeout_seconds",
        minimum=0.1,
        maximum=3600.0,
        source=source,
    )
    slow_response = _bounded_number(
        raw["slow_response_seconds"],
        name="slow_response_seconds",
        minimum=0.1,
        maximum=3600.0,
        source=source,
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
            raw["cooldown_seconds"],
            name="cooldown_seconds",
            minimum=0.0,
            maximum=86_400.0,
            source=source,
        ),
        failure_threshold=failure_threshold,
        max_attempts=max_attempts,
        uncredited_cooldown_seconds=uncredited_cooldown,
        max_output_tokens=_generation_limit(raw.get("max_output_tokens"), name="max_output_tokens", source=source),
        max_total_output_tokens=_generation_limit(
            raw.get("max_total_output_tokens"), name="max_total_output_tokens", source=source,
        ),
        execution_mode=(
            _normalize_execution_mode(raw["execution_mode"], source=source)
            if "execution_mode" in raw
            else "standard"
        ),
    )


def _validate_custom_provider(name: str, raw: object, *, source: Path) -> CustomProviderConfig:
    if not isinstance(name, str) or not _CUSTOM_ID_RE.match(name):
        raise InvalidPolicyError(f"invalid custom provider name '{name}' in {source}")
    if name in _DEFAULTS:
        raise InvalidPolicyError(f"custom provider '{name}' conflicts with built-in provider in {source}")
    if not isinstance(raw, dict):
        raise InvalidPolicyError(f"custom provider '{name}' must be a table in {source}")
    allowed_fields = {
        "api_base", "api_key_env", "default_model", "models", "priority", "enabled", "routes",
        "model_parameters",
    }
    unknown = set(raw) - allowed_fields
    if unknown:
        raise InvalidPolicyError(f"unknown fields {unknown} for custom provider '{name}' in {source}")
    if "api_base" not in raw:
        raise InvalidPolicyError(f"custom provider '{name}' missing required field 'api_base' in {source}")
    api_base = raw["api_base"]
    if not isinstance(api_base, str) or not api_base.strip():
        raise InvalidPolicyError(f"custom provider '{name}' api_base must be a non-empty string in {source}")
    api_base = api_base.strip()
    parsed = urlsplit(api_base)
    is_localhost = (
        parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        or (parsed.netloc and parsed.netloc.split(":")[0] in {"localhost", "127.0.0.1", "::1"})
    )
    if is_localhost:
        if parsed.scheme not in {"http", "https"}:
            raise InvalidPolicyError(f"custom provider '{name}' localhost api_base must use http or https in {source}")
    else:
        if parsed.scheme != "https":
            raise InvalidPolicyError(f"custom provider '{name}' remote api_base must use https in {source}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.netloc:
        raise InvalidPolicyError(
            f"custom provider '{name}' api_base must not contain credentials, query or fragment in {source}"
        )

    api_key_env = raw.get("api_key_env", "")
    if not isinstance(api_key_env, str):
        raise InvalidPolicyError(f"custom provider '{name}' api_key_env must be string in {source}")
    api_key_env = api_key_env.strip()
    if api_key_env and not _ENV_NAME_RE.match(api_key_env):
        raise InvalidPolicyError(
            f"custom provider '{name}' api_key_env '{api_key_env}' is not a valid environment variable name in {source}"
        )

    raw_models = raw.get("models")
    if raw_models is not None:
        if not isinstance(raw_models, (list, tuple)) or not raw_models:
            raise InvalidPolicyError(f"custom provider '{name}' models must be a non-empty list in {source}")
        models = tuple(str(m).strip() for m in raw_models)
        if any(not m for m in models):
            raise InvalidPolicyError(f"custom provider '{name}' model names cannot be empty in {source}")
    else:
        models = ()

    default_model = raw.get("default_model", "")
    if not isinstance(default_model, str):
        raise InvalidPolicyError(f"custom provider '{name}' default_model must be string in {source}")
    default_model = default_model.strip()
    if not default_model:
        default_model = models[0] if models else name
    if default_model not in models:
        models = (default_model, *models)

    priority = raw.get("priority", 50)
    if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 10_000:
        raise InvalidPolicyError(f"custom provider '{name}' priority must be an integer from 0 to 10000 in {source}")

    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise InvalidPolicyError(f"custom provider '{name}' enabled must be boolean in {source}")

    raw_routes = raw.get("routes")
    if raw_routes is not None:
        if not isinstance(raw_routes, (list, tuple)):
            raise InvalidPolicyError(f"custom provider '{name}' routes must be a list in {source}")
        routes = tuple(str(r).strip() for r in raw_routes)
    else:
        routes = ("all",)

    raw_parameters = raw.get("model_parameters", {})
    if not isinstance(raw_parameters, dict) or set(raw_parameters) - {"reasoning_effort", "max_tokens"}:
        raise InvalidPolicyError(
            f"custom provider '{name}' model_parameters must contain only reasoning_effort and max_tokens in {source}"
        )
    model_parameters: dict[str, str] = {}
    if "max_tokens" in raw_parameters:
        model_parameters["max_tokens"] = str(_generation_limit(
            raw_parameters["max_tokens"], name="model_parameters.max_tokens", source=source,
        ))
    if "reasoning_effort" in raw_parameters:
        reasoning_effort = raw_parameters["reasoning_effort"]
        if not isinstance(reasoning_effort, str) or reasoning_effort not in {"low", "medium", "high", "none"}:
            raise InvalidPolicyError(
                f"custom provider '{name}' reasoning_effort must be low, medium, high or none in {source}"
            )
        model_parameters["reasoning_effort"] = reasoning_effort

    return CustomProviderConfig(
        id=name,
        api_base=api_base.rstrip("/"),
        api_key_env=api_key_env,
        default_model=default_model,
        models=models,
        priority=priority,
        enabled=enabled,
        routes=routes,
        model_parameters=tuple(sorted(model_parameters.items())),
    )


def load_policy_config(
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    scope_root: Path | None = None,
    defaults_only: bool = False,
) -> RuntimePolicyConfig:
    from .request_scope import policy_override
    pinned = policy_override(environ)
    if pinned is not None:
        return pinned
    source = find_policy_file(environ=environ, cwd=cwd, scope_root=scope_root, defaults_only=defaults_only)
    if source is None:
        clear_custom_providers()
        return RuntimePolicyConfig(
            providers=_DEFAULTS,
            applications=_APPLICATION_DEFAULTS,
            execution=_execution_with_environment(_EXECUTION_DEFAULTS, environ),
            custom_providers=MappingProxyType({}),
            source_sha256=hashlib.sha256(json.dumps({
                "providers": {k: asdict(v) for k, v in _DEFAULTS.items()},
                "applications": {k: asdict(v) for k, v in _APPLICATION_DEFAULTS.items()},
                "execution": asdict(_EXECUTION_DEFAULTS),
            }, sort_keys=True).encode()).hexdigest(),
        )
    try:
        source_bytes = source.read_bytes()
        raw = tomllib.loads(source_bytes.decode("utf-8"))
    except FileNotFoundError as exc:
        raise InvalidPolicyError(f"SubLLM policy file does not exist: {source}") from exc
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise InvalidPolicyError(f"cannot read SubLLM policy file: {source}") from exc
    schema_version = raw.get("schema_version")
    expected_keys = {"schema_version", "providers", "applications"}
    if schema_version == 3:
        expected_keys.add("execution")
    allowed_keys = expected_keys | {"custom_providers"}
    if not (expected_keys <= set(raw) <= allowed_keys) or schema_version not in {2, 3}:
        raise InvalidPolicyError(f"invalid SubLLM policy schema in {source}")
    provider_rows = raw.get("providers")
    # Older operator policies remain valid and do not enable a new local executor.
    for executor in ("codex-cli", "claude-cli", "agy-cli", "cursor-cli"):
        if isinstance(provider_rows, dict) and executor not in provider_rows:
            provider_rows = {**provider_rows, executor: {**asdict(_DEFAULTS[executor]), "enabled": False}}
    if not isinstance(provider_rows, dict) or set(provider_rows) != set(_DEFAULTS):
        raise InvalidPolicyError(f"SubLLM policy must configure exactly: {', '.join(_DEFAULTS)}")
    providers = {
        name: _validate_provider(name, provider_rows[name], source=source)
        for name in _DEFAULTS
    }
    application_rows = raw.get("applications")
    if CATALOG_PROVIDER_DEFAULTS is not None and isinstance(application_rows, dict):
        # New catalog applications inherit declared metadata without rewriting
        # every existing operator TOML file during the compatibility release.
        application_rows = {**{name: asdict(value) for name, value in _APPLICATION_DEFAULTS.items()
                               if name not in LEGACY_APPLICATION_IDS}, **application_rows}
    if isinstance(application_rows, dict):
        for app_name in (
            "organism-guard",
            "subactor-proxy",
            "premesh",
            "autogrammar-gillm",
            "wellman",
            "heyasa",
            "autonom",
        ):
            if app_name not in application_rows and app_name in _APPLICATION_DEFAULTS:
                application_rows = {**application_rows, app_name: asdict(_APPLICATION_DEFAULTS[app_name])}
    if not isinstance(application_rows, dict) or set(application_rows) != set(APPLICATIONS):
        raise InvalidPolicyError(f"SubLLM policy must configure exactly these applications: {', '.join(APPLICATIONS)}")
    applications = {
        name: _validate_application(name, application_rows[name], source=source)
        for name in APPLICATIONS
    }
    custom_rows = raw.get("custom_providers", {})
    if not isinstance(custom_rows, dict):
        raise InvalidPolicyError(f"custom_providers must be a table in {source}")
    custom_providers = {
        name: _validate_custom_provider(name, custom_rows[name], source=source)
        for name in custom_rows
    }
    enabled_priorities = [settings.priority for settings in providers.values() if settings.enabled]
    enabled_priorities += [custom.priority for custom in custom_providers.values() if custom.enabled]
    if len(enabled_priorities) != len(set(enabled_priorities)):
        raise InvalidPolicyError(f"enabled providers must have unique priorities in {source}")
    execution = (
        _validate_execution(raw["execution"], source=source)
        if schema_version == 3
        else _EXECUTION_DEFAULTS
    )
    clear_custom_providers()
    for custom in custom_providers.values():
        spec = ProviderSpec(
            id=custom.id,
            api_base=custom.api_base,
            api_key_env=custom.api_key_env,
            transport="openai-compatible",
        )
        register_custom_provider(spec, custom.models)

    return RuntimePolicyConfig(
        providers=MappingProxyType(providers),
        applications=MappingProxyType(applications),
        execution=_execution_with_environment(execution, environ),
        custom_providers=MappingProxyType(custom_providers),
        source=source,
        source_role=(
            "explicit-operator"
            if (os.environ if environ is None else environ).get(SUBLLM_POLICY_FILE, "").strip()
            else "declared-shared-scope" if scope_root is not None else "project"
        ),
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
    )
