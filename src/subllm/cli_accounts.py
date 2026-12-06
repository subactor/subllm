"""Multi-account rotation and cooldown for subscription-backed CLI transports.

Discovers or selects isolated account homes under ``SUBLLM_ACCOUNT_HUB_HOMES``
without ever reading credentials or weakening child environment allowlists.
"""
from __future__ import annotations

import math
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import CompletionError

HOMES_DIR_ENV = "SUBLLM_ACCOUNT_HUB_HOMES"
ACCOUNTS_ENV = "SUBLLM_ACCOUNT_HUB_ACCOUNTS"
COOLDOWN_SECONDS_ENV = "SUBLLM_ACCOUNT_COOLDOWN_SECONDS"
DEFAULT_QUOTA_COOLDOWN_SECONDS = 600.0
FAILED_COOLDOWN_CAP_SECONDS = 60.0
CONFIG_ERROR_CODE = "SUBLLM-ACCOUNT-HUB-CONFIG"
DEFAULT_SLOT_ID = "default"

_ACCOUNT_ID_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
_TRANSPORT_AUTH_SUBDIRS: dict[str, tuple[str, ...]] = {
    "agy-cli": (".gemini", ".config/antigravity"),
    "claude-cli": (".claude", ".claude2"),
    "codex-cli": (".codex",),
    "cursor-cli": (".cursor",),
}

_COOLDOWN_LOCK = threading.Lock()
_COOLDOWN_UNTIL: dict[tuple[str, str], float] = {}
_MODEL_FAILURE_UNTIL: dict[tuple[str, str, str], float] = {}


@dataclass(frozen=True)
class AccountSlot:
    """One resolved CLI execution slot and its isolated non-secret environment."""

    slot_id: str
    extra_env: dict[str, str]


def reset_account_cooldowns() -> None:
    """Clear in-memory per-account cooldown state (intended for tests)."""
    with _COOLDOWN_LOCK:
        _COOLDOWN_UNTIL.clear()
        _MODEL_FAILURE_UNTIL.clear()


def _source_env(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _has_auth_subdir(account_home: Path, transport: str) -> bool:
    return any((account_home / rel).is_dir() for rel in _TRANSPORT_AUTH_SUBDIRS[transport])


def _account_env(transport: str, account_home: Path) -> dict[str, str]:
    env = {
        "HOME": str(account_home),
        "XDG_CONFIG_HOME": str(account_home / ".config"),
        "XDG_DATA_HOME": str(account_home / ".local" / "share"),
        "XDG_CACHE_HOME": str(account_home / ".cache"),
    }
    if transport == "claude-cli":
        cfg = account_home / ".claude"
        env["CLAUDE_CONFIG_DIR"] = str(cfg if cfg.is_dir() else account_home / ".claude2")
    elif transport == "codex-cli":
        env["CODEX_HOME"] = str(account_home / ".codex")
    return env


def _validate_homes_root(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise CompletionError(
            f"{HOMES_DIR_ENV} must name an existing absolute directory",
            diagnostic_code=CONFIG_ERROR_CODE,
        )
    resolved = path.resolve()
    if not resolved.is_dir():
        raise CompletionError(
            f"{HOMES_DIR_ENV} must name an existing absolute directory",
            diagnostic_code=CONFIG_ERROR_CODE,
        )
    return resolved


def resolve_account_slots(
    transport: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[AccountSlot, ...]:
    """Return ordered CLI account slots for ``transport``, failing closed on bad config."""
    if transport not in _TRANSPORT_AUTH_SUBDIRS:
        raise CompletionError(
            f"unsupported CLI transport for account hub rotation: {transport}",
            diagnostic_code=CONFIG_ERROR_CODE,
        )
    env = _source_env(environ)
    raw_homes = env.get(HOMES_DIR_ENV, "").strip()
    if not raw_homes:
        return (AccountSlot(DEFAULT_SLOT_ID, {}),)

    hub_root = _validate_homes_root(raw_homes)
    raw_accounts = env.get(ACCOUNTS_ENV, "").strip()

    if not raw_accounts:
        slots = [AccountSlot(DEFAULT_SLOT_ID, {})]
        for entry in sorted(hub_root.iterdir(), key=lambda p: p.name):
            name = entry.name
            if name in {".", ".."} or not _ACCOUNT_ID_RE.fullmatch(name):
                continue
            cand = entry.resolve()
            if cand.parent != hub_root or not cand.is_dir():
                continue
            if _has_auth_subdir(cand, transport):
                slots.append(AccountSlot(name, _account_env(transport, cand)))
        return tuple(slots)

    seen: set[str] = set()
    slots = []
    for raw_token in raw_accounts.split(","):
        token = raw_token.strip()
        if not token:
            raise CompletionError(
                f"empty account identifier in {ACCOUNTS_ENV}",
                diagnostic_code=CONFIG_ERROR_CODE,
            )
        if token in seen:
            raise CompletionError(
                f"duplicate account identifier {token!r} in {ACCOUNTS_ENV}",
                diagnostic_code=CONFIG_ERROR_CODE,
            )
        seen.add(token)
        if token == DEFAULT_SLOT_ID:
            slots.append(AccountSlot(DEFAULT_SLOT_ID, {}))
            continue
        if token in {".", ".."} or not _ACCOUNT_ID_RE.fullmatch(token):
            raise CompletionError(
                f"invalid account identifier {token!r} in {ACCOUNTS_ENV}",
                diagnostic_code=CONFIG_ERROR_CODE,
            )
        cand = (hub_root / token).resolve()
        if cand.parent != hub_root or not cand.is_dir():
            raise CompletionError(
                f"account directory {token!r} does not exist under {HOMES_DIR_ENV}",
                diagnostic_code=CONFIG_ERROR_CODE,
            )
        if _has_auth_subdir(cand, transport):
            slots.append(AccountSlot(token, _account_env(transport, cand)))
    if not slots:
        raise CompletionError(
            f"no usable accounts resolved for {transport} from {ACCOUNTS_ENV}",
            diagnostic_code=CONFIG_ERROR_CODE,
        )
    return tuple(slots)


def cooldown_seconds(*, environ: Mapping[str, str] | None = None) -> float:
    """Parse ``SUBLLM_ACCOUNT_COOLDOWN_SECONDS`` cleanly, failing closed if invalid."""
    raw = _source_env(environ).get(COOLDOWN_SECONDS_ENV, "").strip()
    if not raw:
        return DEFAULT_QUOTA_COOLDOWN_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise CompletionError(
            f"{COOLDOWN_SECONDS_ENV} must be a positive number",
            diagnostic_code=CONFIG_ERROR_CODE,
        ) from exc
    if not math.isfinite(value) or value <= 0:
        raise CompletionError(
            f"{COOLDOWN_SECONDS_ENV} must be a positive finite number",
            diagnostic_code=CONFIG_ERROR_CODE,
        )
    return value


def _slot_cooldown_until(transport: str, slot_id: str, model: str | None) -> float:
    quota_until = _COOLDOWN_UNTIL.get((transport, slot_id), 0.0)
    model_until = _MODEL_FAILURE_UNTIL.get((transport, slot_id, model), 0.0) if model else 0.0
    return max(quota_until, model_until)


def _candidate_slots(
    transport: str,
    slots: tuple[AccountSlot, ...],
    now: float,
    *,
    model: str | None = None,
) -> list[AccountSlot]:
    with _COOLDOWN_LOCK:
        active = [slot for slot in slots if _slot_cooldown_until(transport, slot.slot_id, model) <= now]
        if active:
            return active
        # When every slot is cooled down, probe only the earliest-expiring one once.
        return [min(slots, key=lambda s: _slot_cooldown_until(transport, s.slot_id, model))]


def invoke_with_account_rotation(
    transport: str,
    call_slot: Callable[[float, Mapping[str, str] | None], tuple[str, dict[str, Any]]],
    *,
    timeout_seconds: float,
    model: str | None = None,
    environ: Mapping[str, str] | None = None,
    now_fn: Callable[[], float] = time.monotonic,
) -> tuple[str, dict[str, Any]]:
    """Invoke a CLI transport across configured account slots with bounded cooldowns."""
    slots = resolve_account_slots(transport, environ=environ)
    if len(slots) == 1 and slots[0].slot_id == DEFAULT_SLOT_ID and not slots[0].extra_env:
        return call_slot(timeout_seconds, None)

    quota_cd = cooldown_seconds(environ=environ)
    candidates = _candidate_slots(transport, slots, now_fn(), model=model)
    deadline = now_fn() + timeout_seconds
    last_exc: CompletionError | None = None

    for slot in candidates:
        remaining = deadline - now_fn()
        if last_exc is not None and remaining <= 0:
            break
        try:
            content, usage = call_slot(remaining, slot.extra_env or None)
        except CompletionError as exc:
            code = exc.diagnostic_code or ""
            if code.endswith("-HTTP-429"):
                with _COOLDOWN_LOCK:
                    _COOLDOWN_UNTIL[(transport, slot.slot_id)] = now_fn() + quota_cd
                last_exc = exc
                continue
            if code.endswith("-FAILED"):
                cd_until = now_fn() + min(FAILED_COOLDOWN_CAP_SECONDS, quota_cd)
                with _COOLDOWN_LOCK:
                    if model:
                        _MODEL_FAILURE_UNTIL[(transport, slot.slot_id, model)] = cd_until
                    else:
                        _COOLDOWN_UNTIL[(transport, slot.slot_id)] = cd_until
                last_exc = exc
                continue
            raise
        with _COOLDOWN_LOCK:
            _COOLDOWN_UNTIL.pop((transport, slot.slot_id), None)
            if model:
                _MODEL_FAILURE_UNTIL.pop((transport, slot.slot_id, model), None)
        return content, usage

    if last_exc is None:
        raise CompletionError(
            f"no account slot could be attempted for {transport}",
            diagnostic_code=CONFIG_ERROR_CODE,
        )
    raise last_exc


def account_hub_status(
    *,
    environ: Mapping[str, str] | None = None,
    now_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any] | None:
    """Return non-secret Account Hub slot/cooldown state for ``/health``, or ``None`` if unset."""
    env = _source_env(environ)
    if not env.get(HOMES_DIR_ENV, "").strip():
        return None
    try:
        now = now_fn()
        slots_map: dict[str, list[str]] = {}
        cooled_map: dict[str, list[str]] = {}
        model_cooled: dict[str, dict[str, list[str]]] = {}
        with _COOLDOWN_LOCK:
            for transport in sorted(_TRANSPORT_AUTH_SUBDIRS):
                slots = resolve_account_slots(transport, environ=env)
                slots_map[transport] = [slot.slot_id for slot in slots]
                cooled_map[transport] = [
                    slot.slot_id
                    for slot in slots
                    if _COOLDOWN_UNTIL.get((transport, slot.slot_id), 0.0) > now
                ]
                per_model: dict[str, list[str]] = {}
                for slot in slots:
                    for (t_key, s_key, m_key), until in sorted(_MODEL_FAILURE_UNTIL.items()):
                        if t_key == transport and s_key == slot.slot_id and until > now:
                            per_model.setdefault(m_key, []).append(slot.slot_id)
                if per_model:
                    model_cooled[transport] = per_model
        status: dict[str, Any] = {"configured": True, "slots": slots_map, "cooled_down": cooled_map}
        if model_cooled:
            status["model_cooled_down"] = model_cooled
        return status
    except CompletionError as exc:
        return {"configured": False, "error": exc.diagnostic_code or CONFIG_ERROR_CODE}
