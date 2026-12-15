from __future__ import annotations

import os
from collections.abc import Mapping
from types import MappingProxyType

from .credential_env import credential_is_valid, merged_environment
from .errors import InvalidPolicyError
from .policy import ORDERABLE_PROVIDER_IDS, PROVIDERS, SUBLLM_PROVIDER_ORDER

# Observed spellings of the same provider in fleet configuration. Aliases are
# resolved before validation, so a producer's preferred name cannot fail an
# otherwise valid order or become a second health identity.
PROVIDER_ALIASES = MappingProxyType({
    "z-ai": "zai",
    "z.ai": "zai",
    "z_ai": "zai",
    "antigravity": "agy",
    "antigravity-cli": "agy",
    "agy_cli": "agy-cli",
    "claude-code": "claude",
    "claude_code": "claude",
    "claude_cli": "claude-cli",
    "codex_cli": "codex-cli",
    "cursor_cli": "cursor-cli",
})


def _canonical_provider(name: str) -> str | None:
    folded = name.strip().casefold()
    if not folded:
        return None
    if alias := PROVIDER_ALIASES.get(folded):
        return alias
    for provider in ORDERABLE_PROVIDER_IDS:
        if provider.casefold() == folded:
            return provider
    return None


def parse_provider_order(raw: str) -> tuple[str, ...]:
    """Strict parser for operator-facing validation; rejects unknown or duplicate names."""
    parts = [item.strip() for item in raw.split(",")]
    if not parts or any(not part for part in parts):
        raise InvalidPolicyError(f"empty provider name in {SUBLLM_PROVIDER_ORDER}")
    seen: set[str] = set()
    ordered: list[str] = []
    for part in parts:
        canonical = _canonical_provider(part)
        if canonical is None:
            raise InvalidPolicyError(f"unknown provider in {SUBLLM_PROVIDER_ORDER}: {part}")
        if canonical in seen:
            raise InvalidPolicyError(f"duplicate provider in {SUBLLM_PROVIDER_ORDER}: {canonical}")
        seen.add(canonical)
        ordered.append(canonical)
    return tuple(ordered)


def tolerant_provider_order(raw: str) -> tuple[str, ...] | None:
    """Environment parser: canonicalize aliases, dedupe and ignore unregistered names.

    A stale or unknown name in ``SUBLLM_PROVIDER_ORDER`` must not disable routing
    (the ``oqllm`` incident). Unknown names are dropped; when no known name
    remains, return ``None`` so the caller uses the declared default priorities.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        canonical = _canonical_provider(part)
        if canonical is None or canonical in seen:
            continue
        seen.add(canonical)
        ordered.append(canonical)
    return tuple(ordered) or None


def default_provider_order(*, environ: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(
        name for name in ORDERABLE_PROVIDER_IDS
        if credential_is_valid(name, environ.get(PROVIDERS[name].api_key_env)) or name == "openrouter"
    )


def explicit_provider_order(*, environ: Mapping[str, str]) -> tuple[str, ...] | None:
    raw = environ.get(SUBLLM_PROVIDER_ORDER, "").strip()
    if not raw:
        return None
    return tolerant_provider_order(raw)


def provider_order(
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    raw_env = os.environ if environ is None else environ
    if raw_env.get("SUBLLM_CREDENTIAL_SOURCE", "process").strip() == "lockerless":
        explicit = explicit_provider_order(environ=raw_env)
        if explicit is not None:
            return explicit
    environment = merged_environment(environ=environ)
    explicit = explicit_provider_order(environ=environment)
    if explicit is not None:
        return explicit
    return default_provider_order(environ=environment)


def routing_provider_order(*, environ: Mapping[str, str]) -> tuple[str, ...] | None:
    """Return an explicit order for resolve(), or None to use subllm.toml priorities."""
    return explicit_provider_order(environ=environ)


def available_provider_order(
    *,
    environ: Mapping[str, str] | None = None,
    credentials: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    environment = merged_environment(environ=environ)
    explicit = credentials or {}
    available: list[str] = []
    for name in provider_order(environ=environment):
        value = explicit.get(name, environment.get(PROVIDERS[name].api_key_env, ""))
        if credential_is_valid(name, value):
            available.append(name)
    return tuple(available)
