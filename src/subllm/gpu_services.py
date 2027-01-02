"""Persistent GPU service registry and bounded admission controller (PW-SEC-12).

Composes ``LocalBackendAdmission`` from ``subllm.residency`` and
``local_base_url`` from ``subllm.local_runtime`` with explicit VRAM budgeting,
a strict lifecycle state machine, fail-closed admission, and idle TTL eviction.
Performs zero network I/O when ``probe_ps=False`` and never grants execution
authority.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from .local_runtime import local_base_url
from .residency import AdmissionTicket, LocalBackendAdmission

GPU_SERVICE_SCHEMA = "subllm.persistent-gpu-service/v1"
GPU_SERVICE_SNAPSHOT_SCHEMA = "subllm.persistent-gpu-services-snapshot/v1"
GPU_SERVICE_LEASE_SCHEMA = "subllm.persistent-gpu-service-lease/v1"
AUTHORITY = "observation_and_local_admission_only"

VALID_ENGINES = frozenset(
    {"llama_server", "ollama", "vllm", "faster_whisper", "piper", "custom_local"}
)
VALID_STATES = frozenset(
    {"registered", "warming", "ready", "degraded", "draining", "stopped"}
)
_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "registered": frozenset({"warming", "stopped"}),
    "warming": frozenset({"ready", "degraded", "stopped"}),
    "ready": frozenset({"degraded", "draining", "stopped"}),
    "degraded": frozenset({"warming", "ready", "draining", "stopped"}),
    "draining": frozenset({"stopped"}),
    "stopped": frozenset({"warming"}),
}

_SERVICE_ID_RE = re.compile(r"^[a-z][a-z0-9._-]{1,63}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_DEVICE_RE = re.compile(r"^(?:cuda(?::\d+)?|rocm(?::\d+)?|mps|cpu)$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class GpuServiceError(ValueError):
    """Closed validation or lifecycle error with stable ``code``."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _fail(code: str, detail: str = "") -> Any:
    raise GpuServiceError(code, detail)


def _strict_int(value: Any, field: str, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("invalid_integer", field)
    if value < minimum or (maximum is not None and value > maximum):
        _fail("integer_out_of_range", field)
    return value


def _validate_device(value: Any) -> str:
    if not isinstance(value, str) or _DEVICE_RE.fullmatch(value) is None:
        _fail("invalid_device", str(value))
    return value


def _canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@dataclass(frozen=True, slots=True)
class GpuServiceSpec:
    """Validated specification of one persistent or TTL-managed local GPU service."""

    service_id: str
    model: str
    engine: str
    endpoint: str
    vram_mb: int
    max_concurrency: int = 1
    keep_alive_seconds: int = 300
    idle_ttl_seconds: int | None = None
    device: str = "cuda:0"
    pinned_digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.service_id, str) or _SERVICE_ID_RE.fullmatch(self.service_id) is None:
            _fail("invalid_service_id", str(self.service_id))
        if (
            not isinstance(self.model, str)
            or _MODEL_RE.fullmatch(self.model) is None
            or self.model.endswith(("-cloud", ":cloud"))
        ):
            _fail("invalid_model", str(self.model))
        if not isinstance(self.engine, str) or self.engine not in VALID_ENGINES:
            _fail("invalid_engine", str(self.engine))
        if not isinstance(self.endpoint, str):
            _fail("invalid_endpoint", "endpoint must be a string")
        try:
            normalized = local_base_url(self.endpoint)
        except ValueError as exc:
            raise GpuServiceError("invalid_endpoint", str(exc)) from exc
        object.__setattr__(self, "endpoint", normalized)

        _strict_int(self.vram_mb, "vram_mb", minimum=1, maximum=1_048_576)
        _strict_int(self.max_concurrency, "max_concurrency", minimum=1, maximum=64)
        _strict_int(self.keep_alive_seconds, "keep_alive_seconds", minimum=0, maximum=86_400)
        if self.idle_ttl_seconds is not None:
            _strict_int(self.idle_ttl_seconds, "idle_ttl_seconds", minimum=1)
        _validate_device(self.device)
        if self.pinned_digest is not None and (
            not isinstance(self.pinned_digest, str)
            or _DIGEST_RE.fullmatch(self.pinned_digest) is None
        ):
            _fail("invalid_pinned_digest", str(self.pinned_digest))

    def to_dict(self) -> dict[str, Any]:
        return {
            "service_id": self.service_id,
            "model": self.model,
            "engine": self.engine,
            "endpoint": self.endpoint,
            "vram_mb": self.vram_mb,
            "max_concurrency": self.max_concurrency,
            "keep_alive_seconds": self.keep_alive_seconds,
            "idle_ttl_seconds": self.idle_ttl_seconds,
            "device": self.device,
            "pinned_digest": self.pinned_digest,
        }

    def spec_digest(self) -> str:
        return "sha256:" + hashlib.sha256(_canonical_json(self.to_dict()).encode("utf-8")).hexdigest()


@dataclass(slots=True)
class GpuServiceLease:
    """Active bounded admission lease for one invocation against a ready GPU service."""

    lease_id: str
    service_id: str
    model: str
    endpoint: str
    device: str
    vram_mb: int
    spec_digest: str
    acquired_at_monotonic: float
    wait_seconds: float
    _admission_ticket: AdmissionTicket
    _released: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": GPU_SERVICE_LEASE_SCHEMA,
            "lease_id": self.lease_id,
            "service_id": self.service_id,
            "model": self.model,
            "endpoint": self.endpoint,
            "device": self.device,
            "vram_mb": self.vram_mb,
            "spec_digest": self.spec_digest,
            "acquired_at_monotonic": self.acquired_at_monotonic,
            "wait_seconds": self.wait_seconds,
            "released": self._released,
            "authority": AUTHORITY,
            "grants_execution_authority": False,
        }


@dataclass(slots=True)
class _ServiceRecord:
    spec: GpuServiceSpec
    spec_digest: str
    state: str
    active_requests: int = 0
    total_requests: int = 0
    last_used_at: float | None = None
    observed_vram_mb: int | None = None
    last_reason: str | None = None
    last_health_ok: bool | None = None
    last_health_detail: str | None = None
    last_transition_at: float = 0.0


class PersistentGpuServiceRegistry:
    """Thread-safe registry, VRAM budgeter, lifecycle FSM, and admission gate."""

    def __init__(
        self,
        *,
        total_vram_mb: int | None = None,
        device_vram_mb: Mapping[str, int] | None = None,
        admission: LocalBackendAdmission | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if total_vram_mb is not None:
            _strict_int(total_vram_mb, "total_vram_mb", minimum=1)
        validated_devices: dict[str, int] = {}
        if device_vram_mb is not None:
            if not isinstance(device_vram_mb, Mapping):
                _fail("invalid_device_vram_mb", "must be a mapping")
            for dev, budget in device_vram_mb.items():
                clean_dev = _validate_device(dev)
                validated_devices[clean_dev] = _strict_int(
                    budget, f"device_vram_mb[{clean_dev}]", minimum=1
                )
        self._total_vram_mb = total_vram_mb
        self._device_vram_mb = validated_devices
        self._admission = LocalBackendAdmission() if admission is None else admission
        self._clock = time.monotonic if clock is None else clock
        self._lock = threading.RLock()
        self._services: dict[str, _ServiceRecord] = {}
        self._next_lease = 1

    def _reserved_vram(
        self, *, device: str | None = None, exclude_service_id: str | None = None
    ) -> int:
        total = 0
        for rec in self._services.values():
            if rec.state == "stopped":
                continue
            if exclude_service_id is not None and rec.spec.service_id == exclude_service_id:
                continue
            if device is not None and rec.spec.device != device:
                continue
            total += rec.spec.vram_mb
        return total

    def _check_vram_budget(
        self, spec: GpuServiceSpec, *, exclude_service_id: str | None = None
    ) -> None:
        device_cap = self._device_vram_mb.get(spec.device)
        if device_cap is not None:
            used_dev = self._reserved_vram(
                device=spec.device, exclude_service_id=exclude_service_id
            )
            if used_dev + spec.vram_mb > device_cap:
                _fail(
                    "vram_budget_exceeded",
                    f"{spec.device}: {used_dev + spec.vram_mb}MB > {device_cap}MB",
                )
        if self._total_vram_mb is not None:
            used_all = self._reserved_vram(exclude_service_id=exclude_service_id)
            if used_all + spec.vram_mb > self._total_vram_mb:
                _fail(
                    "vram_budget_exceeded",
                    f"total: {used_all + spec.vram_mb}MB > {self._total_vram_mb}MB",
                )

    def _get(self, service_id: str) -> _ServiceRecord:
        rec = self._services.get(service_id)
        if rec is None:
            _fail("service_not_found", service_id)
        return rec

    def _record_view(self, rec: _ServiceRecord) -> dict[str, Any]:
        return {
            "schema": GPU_SERVICE_SCHEMA,
            "service_id": rec.spec.service_id,
            "spec": rec.spec.to_dict(),
            "spec_digest": rec.spec_digest,
            "state": rec.state,
            "persistent": rec.spec.idle_ttl_seconds is None,
            "active_requests": rec.active_requests,
            "total_requests": rec.total_requests,
            "last_used_at": rec.last_used_at,
            "observed_vram_mb": rec.observed_vram_mb,
            "last_reason": rec.last_reason,
            "last_health_ok": rec.last_health_ok,
            "last_health_detail": rec.last_health_detail,
            "last_transition_at": rec.last_transition_at,
            "authority": AUTHORITY,
            "grants_execution_authority": False,
        }

    def register(self, spec: GpuServiceSpec) -> dict[str, Any]:
        """Register a validated local GPU service within VRAM budgets."""
        if not isinstance(spec, GpuServiceSpec):
            _fail("invalid_spec", "expected GpuServiceSpec")
        with self._lock:
            if spec.service_id in self._services:
                _fail("duplicate_service", spec.service_id)
            self._check_vram_budget(spec)
            now = self._clock()
            rec = _ServiceRecord(
                spec=spec,
                spec_digest=spec.spec_digest(),
                state="registered",
                last_transition_at=now,
            )
            self._services[spec.service_id] = rec
            return self._record_view(rec)

    def unregister(self, service_id: str, *, force: bool = False) -> dict[str, Any]:
        """Remove a stopped (or forced) service from the registry."""
        with self._lock:
            rec = self._get(service_id)
            if not force:
                if rec.active_requests > 0:
                    _fail("service_has_active_requests", service_id)
                if rec.state != "stopped":
                    _fail("service_not_stopped", f"{service_id} is {rec.state}")
            view = self._record_view(rec)
            del self._services[service_id]
            return view

    def transition(
        self,
        service_id: str,
        new_state: str,
        *,
        reason: str | None = None,
        observed_vram_mb: int | None = None,
    ) -> dict[str, Any]:
        """Move a service along the allowed lifecycle FSM with budget/busy guards."""
        if not isinstance(new_state, str) or new_state not in VALID_STATES:
            _fail("invalid_state", str(new_state))
        if observed_vram_mb is not None:
            _strict_int(observed_vram_mb, "observed_vram_mb", minimum=0)
        with self._lock:
            rec = self._get(service_id)
            if new_state not in _ALLOWED_TRANSITIONS[rec.state]:
                _fail("invalid_transition", f"{rec.state} -> {new_state}")
            if rec.state == "stopped" and new_state == "warming":
                self._check_vram_budget(rec.spec, exclude_service_id=service_id)
            if new_state == "stopped" and rec.active_requests > 0:
                _fail("service_has_active_requests", service_id)
            now = self._clock()
            rec.state = new_state
            rec.last_reason = reason
            rec.last_transition_at = now
            if observed_vram_mb is not None:
                rec.observed_vram_mb = observed_vram_mb
            if new_state == "ready":
                rec.last_used_at = now
            return self._record_view(rec)

    def record_health(
        self,
        service_id: str,
        *,
        healthy: bool,
        observed_vram_mb: int | None = None,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Update service health honestly without elevating registered/draining/stopped."""
        if not isinstance(healthy, bool):
            _fail("invalid_healthy", "expected bool")
        if observed_vram_mb is not None:
            _strict_int(observed_vram_mb, "observed_vram_mb", minimum=0)
        with self._lock:
            rec = self._get(service_id)
            now = self._clock()
            rec.last_health_ok = healthy
            rec.last_health_detail = detail
            if observed_vram_mb is not None:
                rec.observed_vram_mb = observed_vram_mb
            if healthy:
                if rec.state in {"warming", "degraded"}:
                    rec.state = "ready"
                    rec.last_reason = detail or "health_ok"
                    rec.last_transition_at = now
                    rec.last_used_at = now
                elif rec.state == "ready":
                    rec.last_reason = detail or rec.last_reason
            elif rec.state in {"warming", "ready"}:
                rec.state = "degraded"
                rec.last_reason = detail or "health_failed"
                rec.last_transition_at = now
            return self._record_view(rec)

    def acquire(self, service_id: str, *, deadline: float | None = None) -> GpuServiceLease:
        """Fail-closed FIFO bounded admission lease for one ready GPU service."""
        with self._lock:
            rec = self._get(service_id)
            if rec.state == "draining":
                _fail("service_draining", service_id)
            if rec.state != "ready":
                _fail("service_not_ready", f"{service_id} is {rec.state}")
            endpoint = rec.spec.endpoint
            model = rec.spec.model
            keep_alive = rec.spec.keep_alive_seconds
            max_active = rec.spec.max_concurrency

        try:
            ticket = self._admission.acquire(
                endpoint,
                model,
                keep_alive=keep_alive,
                deadline=deadline,
                max_active=max_active,
            )
        except TimeoutError as exc:
            raise GpuServiceError("admission_timeout", str(exc)) from exc

        with self._lock:
            rec = self._services.get(service_id)
            if rec is None or rec.state != "ready":
                self._admission.release(ticket, failed=True)
                if rec is None:
                    _fail("service_not_found", service_id)
                if rec.state == "draining":
                    _fail("service_draining", service_id)
                _fail("service_not_ready", f"{service_id} is {rec.state}")
            now = self._clock()
            rec.active_requests += 1
            rec.total_requests += 1
            rec.last_used_at = now
            lease_id = f"gpu-lease-{self._next_lease}"
            self._next_lease += 1
            return GpuServiceLease(
                lease_id=lease_id,
                service_id=service_id,
                model=rec.spec.model,
                endpoint=rec.spec.endpoint,
                device=rec.spec.device,
                vram_mb=rec.spec.vram_mb,
                spec_digest=rec.spec_digest,
                acquired_at_monotonic=now,
                wait_seconds=ticket.wait_seconds,
                _admission_ticket=ticket,
            )

    def release(self, lease: GpuServiceLease, *, failed: bool = False) -> str:
        """Idempotently release an active GPU service lease and admission slot."""
        with self._lock:
            if lease._released:
                return "unknown"
            lease._released = True
            rec = self._services.get(lease.service_id)
            if rec is not None:
                rec.active_requests = max(0, rec.active_requests - 1)
                rec.last_used_at = self._clock()
            return self._admission.release(lease._admission_ticket, failed=failed)

    @contextmanager
    def slot(self, service_id: str, *, deadline: float | None = None):
        """Context manager acquiring and releasing one ready GPU service lease."""
        lease = self.acquire(service_id, deadline=deadline)
        failed = False
        try:
            yield lease
        except Exception:
            failed = True
            raise
        finally:
            self.release(lease, failed=failed)

    def evict_idle(self, now: float | None = None) -> list[str]:
        """Drain and stop idle ready services whose explicit ``idle_ttl_seconds`` expired."""
        with self._lock:
            current = self._clock() if now is None else now
            if isinstance(current, bool) or not isinstance(current, (int, float)):
                _fail("invalid_now", "expected numeric timestamp")
            evicted: list[str] = []
            for service_id in sorted(self._services):
                rec = self._services[service_id]
                ttl = rec.spec.idle_ttl_seconds
                if rec.state != "ready" or ttl is None or rec.active_requests > 0:
                    continue
                if rec.last_used_at is None or (current - rec.last_used_at) < ttl:
                    continue
                rec.state = "draining"
                rec.last_reason = "idle_ttl_expired"
                rec.last_transition_at = current
                rec.state = "stopped"
                rec.last_reason = "idle_ttl_expired"
                rec.last_transition_at = current
                evicted.append(service_id)
            return evicted

    def select_ready_service(
        self,
        *,
        model: str | None = None,
        engine: str | None = None,
        device: str | None = None,
    ) -> dict[str, Any] | None:
        """Select the least-loaded ready service matching the supplied filters."""
        with self._lock:
            candidates = [
                rec
                for rec in self._services.values()
                if rec.state == "ready"
                and (model is None or rec.spec.model == model)
                and (engine is None or rec.spec.engine == engine)
                and (device is None or rec.spec.device == device)
            ]
            if not candidates:
                return None
            chosen = min(candidates, key=lambda rec: (rec.active_requests, rec.spec.service_id))
            return self._record_view(chosen)

    def snapshot(self, *, probe_ps: bool = False) -> dict[str, Any]:
        """Return a read-only VRAM, lifecycle, and residency snapshot."""
        with self._lock:
            ordered = [self._services[sid] for sid in sorted(self._services)]
            device_reserved: dict[str, int] = dict.fromkeys(sorted(self._device_vram_mb), 0)
            for rec in ordered:
                device_reserved.setdefault(rec.spec.device, 0)
                if rec.state != "stopped":
                    device_reserved[rec.spec.device] += rec.spec.vram_mb
            total_reserved = sum(device_reserved.values())
            services: list[dict[str, Any]] = []
            for rec in ordered:
                view = self._record_view(rec)
                view["residency"] = self._admission.snapshot(
                    rec.spec.endpoint,
                    upstream_alive=probe_ps,
                    probe_ps=probe_ps,
                    max_active=rec.spec.max_concurrency,
                )
                services.append(view)
            return {
                "schema": GPU_SERVICE_SNAPSHOT_SCHEMA,
                "total_vram_mb": self._total_vram_mb,
                "reserved_vram_mb": total_reserved,
                "device_vram_mb": dict(sorted(self._device_vram_mb.items())),
                "device_reserved_vram_mb": dict(sorted(device_reserved.items())),
                "services": services,
                "authority": AUTHORITY,
                "grants_execution_authority": False,
                "production_gate": "HOLD",
            }
