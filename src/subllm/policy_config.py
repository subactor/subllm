"""Loader and file discovery for SubLLM runtime policy configuration."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from types import MappingProxyType

from .errors import InvalidPolicyError
from .policy import (
    APPLICATIONS,
    CATALOG_PROVIDER_DEFAULTS,
    LEGACY_APPLICATION_IDS,
    ProviderSpec,
    clear_custom_providers,
    register_custom_provider,
)
from .policy_config_types import (
    _APPLICATION_DEFAULTS,
    _CUSTOM_ID_RE,
    _DEFAULTS,
    _ENV_NAME_RE,
    _EXECUTION_DEFAULTS,
    _LOCAL_HOSTS,
    _REMOTE_BUILTIN_PROVIDERS,
    EXECUTION_MODES,
    SUBLLM_ATTEMPT_TIMEOUT_SECONDS,
    SUBLLM_EXECUTION_MODE,
    SUBLLM_FAILURE_THRESHOLD,
    SUBLLM_POLICY_FILE,
    SUBLLM_SLOW_RESPONSE_SECONDS,
    SUBLLM_UNCREDITED_COOLDOWN_SECONDS,
    ApplicationPolicyConfig,
    CustomProviderConfig,
    ExecutionPolicyConfig,
    ProviderPolicyConfig,
    RuntimePolicyConfig,
    _environment_number,
    _execution_with_environment,
    is_local_only_route,
    normalize_timeout_key_part,
    resolve_attempt_timeout,
)
from .policy_config_types import (
    normalize_execution_mode as _normalize_execution_mode,
)
from .policy_config_validators import (
    _bounded_number,
    _generation_limit,
    _validate_application,
    _validate_custom_provider,
    _validate_execution,
    _validate_provider,
)

__all__ = [
    "ApplicationPolicyConfig", "CustomProviderConfig", "EXECUTION_MODES", "ExecutionPolicyConfig",
    "ProviderPolicyConfig", "RuntimePolicyConfig", "SUBLLM_ATTEMPT_TIMEOUT_SECONDS",
    "SUBLLM_EXECUTION_MODE", "SUBLLM_FAILURE_THRESHOLD", "SUBLLM_POLICY_FILE",
    "SUBLLM_SLOW_RESPONSE_SECONDS", "SUBLLM_UNCREDITED_COOLDOWN_SECONDS",
    "_APPLICATION_DEFAULTS", "_CUSTOM_ID_RE", "_DEFAULTS", "_ENV_NAME_RE",
    "_EXECUTION_DEFAULTS", "_LOCAL_HOSTS", "_REMOTE_BUILTIN_PROVIDERS",
    "_bounded_number", "_environment_number", "_execution_with_environment",
    "_generation_limit", "_no_policy_symlinks", "_normalize_execution_mode",
    "_validate_application", "_validate_custom_provider", "_validate_execution", "_validate_provider",
    "find_policy_file", "is_local_only_route", "load_policy_config",
    "normalize_timeout_key_part", "resolve_attempt_timeout",
]

_COMPAT_APP_NAMES = (
    "organism-guard", "subactor-proxy", "premesh", "autogrammar-gillm", "wellman", "heyasa", "autonom",
)
_CLI_EXECUTORS = ("codex-cli", "claude-cli", "agy-cli", "cursor-cli")


def _no_policy_symlinks(path: Path, *, allow_parent: bool = False) -> None:
    if (not allow_parent and ".." in path.parts) or any(p.is_symlink() for p in (path, *path.parents)):
        raise InvalidPolicyError("policy discovery rejects symlink redirection and parent escapes")


def _infer_scope_root(working_directory: Path) -> Path:
    return next(
        (
            p for p in (working_directory, *working_directory.parents)
            if (p / ".git").exists() or (p / "pyproject.toml").is_file() or (p / "package.json").is_file()
        ),
        working_directory,
    )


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
    resolved_scope = scope_root if scope_root is not None else _infer_scope_root(working_directory)
    for root in (working_directory, *working_directory.parents):
        candidate = root / "subllm.toml"
        if candidate.is_symlink() or candidate.is_file():
            _no_policy_symlinks(candidate)
            return candidate
        if root == resolved_scope:
            break
    return None


def _default_runtime_policy(environ: Mapping[str, str] | None) -> RuntimePolicyConfig:
    clear_custom_providers()
    digest = hashlib.sha256(
        json.dumps(
            {
                "providers": {k: asdict(v) for k, v in _DEFAULTS.items()},
                "applications": {k: asdict(v) for k, v in _APPLICATION_DEFAULTS.items()},
                "execution": asdict(_EXECUTION_DEFAULTS),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return RuntimePolicyConfig(
        providers=_DEFAULTS,
        applications=_APPLICATION_DEFAULTS,
        execution=_execution_with_environment(_EXECUTION_DEFAULTS, environ),
        custom_providers=MappingProxyType({}),
        source_sha256=digest,
    )


def _read_policy_toml(source: Path) -> tuple[bytes, dict[str, object]]:
    try:
        source_bytes = source.read_bytes()
        return source_bytes, tomllib.loads(source_bytes.decode("utf-8"))
    except FileNotFoundError as exc:
        raise InvalidPolicyError(f"SubLLM policy file does not exist: {source}") from exc
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise InvalidPolicyError(f"cannot read SubLLM policy file: {source}") from exc


def _validate_policy_schema(raw: dict[str, object], source: Path) -> int:
    schema_version = raw.get("schema_version")
    expected_keys = {"schema_version", "providers", "applications"} | ({"execution"} if schema_version == 3 else set())
    if not (expected_keys <= set(raw) <= expected_keys | {"custom_providers"}) or schema_version not in {2, 3}:
        raise InvalidPolicyError(f"invalid SubLLM policy schema in {source}")
    return int(schema_version)


def _normalize_provider_rows(raw: dict[str, object], source: Path) -> dict[str, ProviderPolicyConfig]:
    provider_rows = raw.get("providers")
    # Older operator policies remain valid and do not enable a new local executor.
    for executor in _CLI_EXECUTORS:
        if isinstance(provider_rows, dict) and executor not in provider_rows:
            provider_rows = {**provider_rows, executor: {**asdict(_DEFAULTS[executor]), "enabled": False}}
    if not isinstance(provider_rows, dict) or set(provider_rows) != set(_DEFAULTS):
        raise InvalidPolicyError(f"SubLLM policy must configure exactly: {', '.join(_DEFAULTS)}")
    return {name: _validate_provider(name, provider_rows[name], source=source) for name in _DEFAULTS}


def _normalize_application_rows(raw: dict[str, object], source: Path) -> dict[str, ApplicationPolicyConfig]:
    application_rows = raw.get("applications")
    if CATALOG_PROVIDER_DEFAULTS is not None and isinstance(application_rows, dict):
        # New catalog applications inherit declared metadata without rewriting
        # every existing operator TOML file during the compatibility release.
        application_rows = {
            **{
                name: asdict(value)
                for name, value in _APPLICATION_DEFAULTS.items()
                if name not in LEGACY_APPLICATION_IDS
            },
            **application_rows,
        }
    if isinstance(application_rows, dict):
        for app_name in _COMPAT_APP_NAMES:
            if app_name not in application_rows and app_name in _APPLICATION_DEFAULTS:
                application_rows = {**application_rows, app_name: asdict(_APPLICATION_DEFAULTS[app_name])}
    if not isinstance(application_rows, dict) or set(application_rows) != set(APPLICATIONS):
        raise InvalidPolicyError(f"SubLLM policy must configure exactly these applications: {', '.join(APPLICATIONS)}")
    return {name: _validate_application(name, application_rows[name], source=source) for name in APPLICATIONS}


def _validate_custom_providers(raw: dict[str, object], source: Path) -> dict[str, CustomProviderConfig]:
    custom_rows = raw.get("custom_providers", {})
    if not isinstance(custom_rows, dict):
        raise InvalidPolicyError(f"custom_providers must be a table in {source}")
    return {
        name: _validate_custom_provider(name, custom_rows[name], source=source, defaults=_DEFAULTS)
        for name in custom_rows
    }


def _register_custom_providers(custom_providers: Mapping[str, CustomProviderConfig]) -> None:
    clear_custom_providers()
    for custom in custom_providers.values():
        spec = ProviderSpec(
            id=custom.id,
            api_base=custom.api_base,
            api_key_env=custom.api_key_env,
            transport="openai-compatible",
        )
        register_custom_provider(spec, custom.models)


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
        return _default_runtime_policy(environ)
    source_bytes, raw = _read_policy_toml(source)
    schema_version = _validate_policy_schema(raw, source)
    providers = _normalize_provider_rows(raw, source)
    applications = _normalize_application_rows(raw, source)
    custom_providers = _validate_custom_providers(raw, source)
    enabled_priorities = [s.priority for s in providers.values() if s.enabled] + [
        c.priority for c in custom_providers.values() if c.enabled
    ]
    if len(enabled_priorities) != len(set(enabled_priorities)):
        raise InvalidPolicyError(f"enabled providers must have unique priorities in {source}")
    execution = _validate_execution(raw["execution"], source=source) if schema_version == 3 else _EXECUTION_DEFAULTS
    _register_custom_providers(custom_providers)
    source_role = (
        "explicit-operator"
        if (os.environ if environ is None else environ).get(SUBLLM_POLICY_FILE, "").strip()
        else "declared-shared-scope" if scope_root is not None else "project"
    )
    return RuntimePolicyConfig(
        providers=MappingProxyType(providers),
        applications=MappingProxyType(applications),
        execution=_execution_with_environment(execution, environ),
        custom_providers=MappingProxyType(custom_providers),
        source=source,
        source_role=source_role,
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
    )
