"""Offline tests for persistent GPU service registry and admission controller (PW-SEC-12)."""

from __future__ import annotations

import threading
import time

import pytest

from subllm.gpu_services import (
    AUTHORITY,
    GPU_SERVICE_LEASE_SCHEMA,
    GPU_SERVICE_SCHEMA,
    GPU_SERVICE_SNAPSHOT_SCHEMA,
    GpuServiceError,
    GpuServiceSpec,
    PersistentGpuServiceRegistry,
)


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _code(action) -> str:
    with pytest.raises(GpuServiceError) as exc_info:
        action()
    return exc_info.value.code


def _spec(service_id: str = "gpu-main", **overrides) -> GpuServiceSpec:
    kwargs = {
        "service_id": service_id,
        "model": "qwen3:8b",
        "engine": "ollama",
        "endpoint": "http://127.0.0.1:11434",
        "vram_mb": 6000,
        "max_concurrency": 2,
        "keep_alive_seconds": 300,
        "idle_ttl_seconds": None,
        "device": "cuda:0",
        "pinned_digest": "sha256:" + "a" * 64,
    }
    kwargs.update(overrides)
    return GpuServiceSpec(**kwargs)


def _make_ready(registry: PersistentGpuServiceRegistry, spec: GpuServiceSpec) -> None:
    registry.register(spec)
    registry.transition(spec.service_id, "warming", reason="boot")
    registry.record_health(spec.service_id, healthy=True, observed_vram_mb=spec.vram_mb)


def test_spec_validation_and_deterministic_digest() -> None:
    s1 = _spec(endpoint="http://127.0.0.1:11434/")
    s2 = _spec(endpoint="http://127.0.0.1:11434/v1")
    assert s1.endpoint == "http://127.0.0.1:11434/v1"
    assert s1.spec_digest() == s2.spec_digest()
    assert s1.spec_digest().startswith("sha256:")

    lan_https = _spec(endpoint="https://192.168.1.20:8443")
    assert lan_https.endpoint == "https://192.168.1.20:8443/v1"

    assert _code(lambda: _spec(service_id="Bad ID")) == "invalid_service_id"
    assert _code(lambda: _spec(model="gemma4:cloud")) == "invalid_model"
    assert _code(lambda: _spec(model="gemma4-cloud")) == "invalid_model"
    assert _code(lambda: _spec(engine="remote_api")) == "invalid_engine"
    assert _code(lambda: _spec(endpoint="http://192.168.1.20:11434")) == "invalid_endpoint"
    assert _code(lambda: _spec(endpoint="https://8.8.8.8:443")) == "invalid_endpoint"
    assert _code(lambda: _spec(endpoint="http://user:pw@127.0.0.1:11434")) == "invalid_endpoint"
    assert _code(lambda: _spec(vram_mb=True)) == "invalid_integer"
    assert _code(lambda: _spec(max_concurrency=False)) == "invalid_integer"
    assert _code(lambda: _spec(vram_mb=0)) == "integer_out_of_range"
    assert _code(lambda: _spec(keep_alive_seconds=-1)) == "integer_out_of_range"
    assert _code(lambda: _spec(idle_ttl_seconds=0)) == "integer_out_of_range"
    assert _code(lambda: _spec(device="tpu:0")) == "invalid_device"
    assert _code(lambda: _spec(pinned_digest="md5:1234")) == "invalid_pinned_digest"


def test_vram_budget_enforcement_and_stop_reclaim() -> None:
    registry = PersistentGpuServiceRegistry(
        total_vram_mb=12000,
        device_vram_mb={"cuda:0": 8000, "cuda:1": 8000},
    )
    a = _spec("svc-a", vram_mb=6000, device="cuda:0")
    b = _spec("svc-b", vram_mb=3000, device="cuda:0")
    c = _spec("svc-c", vram_mb=6000, device="cuda:1")
    d = _spec("svc-d", vram_mb=1000, device="cuda:1")

    registry.register(a)
    assert _code(lambda: registry.register(_spec("svc-a"))) == "duplicate_service"
    assert _code(lambda: registry.register(b)) == "vram_budget_exceeded"
    registry.register(c)
    assert _code(lambda: registry.register(d)) == "vram_budget_exceeded"

    registry.transition("svc-a", "stopped", reason="maintenance")
    registry.register(b)
    registry.register(d)
    assert _code(lambda: registry.transition("svc-a", "warming")) == "vram_budget_exceeded"


def test_strict_fsm_and_active_request_protection() -> None:
    registry = PersistentGpuServiceRegistry()
    spec = _spec("svc-fsm")
    registry.register(spec)

    assert _code(lambda: registry.transition("svc-fsm", "ready")) == "invalid_transition"
    assert _code(lambda: registry.unregister("svc-fsm")) == "service_not_stopped"

    registry.transition("svc-fsm", "warming")
    registry.transition("svc-fsm", "ready")
    lease = registry.acquire("svc-fsm")

    assert _code(lambda: registry.transition("svc-fsm", "stopped")) == "service_has_active_requests"
    assert _code(lambda: registry.unregister("svc-fsm")) == "service_has_active_requests"

    assert registry.release(lease) == "loaded"
    registry.transition("svc-fsm", "draining", reason="shutdown")
    registry.transition("svc-fsm", "stopped", reason="drained")
    removed = registry.unregister("svc-fsm")
    assert removed["state"] == "stopped"
    assert _code(lambda: registry.unregister("svc-fsm")) == "service_not_found"


def test_record_health_honest_promotion_and_non_elevation() -> None:
    registry = PersistentGpuServiceRegistry()
    registry.register(_spec("svc-reg"))
    rec = registry.record_health("svc-reg", healthy=True, detail="probe")
    assert rec["state"] == "registered"

    registry.transition("svc-reg", "warming")
    rec = registry.record_health("svc-reg", healthy=True, observed_vram_mb=5120)
    assert rec["state"] == "ready"
    assert rec["observed_vram_mb"] == 5120

    rec = registry.record_health("svc-reg", healthy=False, detail="oom")
    assert rec["state"] == "degraded"
    rec = registry.record_health("svc-reg", healthy=True, detail="recovered")
    assert rec["state"] == "ready"

    registry.transition("svc-reg", "draining")
    assert registry.record_health("svc-reg", healthy=True)["state"] == "draining"
    registry.transition("svc-reg", "stopped")
    assert registry.record_health("svc-reg", healthy=True)["state"] == "stopped"


def test_admission_fifo_timeout_draining_and_idempotent_release() -> None:
    registry = PersistentGpuServiceRegistry()
    spec = _spec("svc-cap", max_concurrency=1)
    registry.register(spec)
    assert _code(lambda: registry.acquire("svc-cap")) == "service_not_ready"

    registry.transition("svc-cap", "warming")
    registry.transition("svc-cap", "ready")

    lease = registry.acquire("svc-cap")
    lease_dict = lease.to_dict()
    assert lease_dict["schema"] == GPU_SERVICE_LEASE_SCHEMA
    assert lease_dict["authority"] == AUTHORITY
    assert lease_dict["grants_execution_authority"] is False

    assert _code(
        lambda: registry.acquire("svc-cap", deadline=time.monotonic() + 0.03)
    ) == "admission_timeout"

    waiter_errors: list[str] = []

    def _waiter() -> None:
        try:
            registry.acquire("svc-cap", deadline=time.monotonic() + 1.0)
        except GpuServiceError as exc:
            waiter_errors.append(exc.code)

    thread = threading.Thread(target=_waiter)
    thread.start()
    time.sleep(0.03)
    registry.transition("svc-cap", "draining", reason="rollout")
    assert registry.release(lease) == "loaded"
    assert registry.release(lease) == "unknown"
    thread.join(timeout=2.0)
    assert waiter_errors == ["service_draining"]

    registry.transition("svc-cap", "stopped")
    registry.transition("svc-cap", "warming")
    registry.transition("svc-cap", "ready")
    with pytest.raises(RuntimeError, match="boom"), registry.slot("svc-cap"):
        raise RuntimeError("boom")
    snap = registry.snapshot(probe_ps=False)
    assert snap["services"][0]["active_requests"] == 0
    assert snap["services"][0]["residency"]["models"]["qwen3:8b"]["state"] == "unknown"


def test_evict_idle_respects_ttl_persistence_and_active_requests() -> None:
    clock = _FakeClock(100.0)
    registry = PersistentGpuServiceRegistry(total_vram_mb=20000, clock=clock)
    _make_ready(registry, _spec("svc-persistent", idle_ttl_seconds=None, vram_mb=4000))
    _make_ready(registry, _spec("svc-ttl-idle", idle_ttl_seconds=60, vram_mb=4000))
    _make_ready(registry, _spec("svc-ttl-busy", idle_ttl_seconds=60, vram_mb=4000))

    busy_lease = registry.acquire("svc-ttl-busy")
    clock.advance(120.0)
    evicted = registry.evict_idle()
    assert evicted == ["svc-ttl-idle"]
    assert registry.snapshot(probe_ps=False)["reserved_vram_mb"] == 8000

    registry.release(busy_lease)
    assert registry.evict_idle() == []
    clock.advance(60.0)
    assert registry.evict_idle() == ["svc-ttl-busy"]
    snap = registry.snapshot(probe_ps=False)
    assert snap["reserved_vram_mb"] == 4000
    states = {item["service_id"]: item["state"] for item in snap["services"]}
    assert states == {
        "svc-persistent": "ready",
        "svc-ttl-busy": "stopped",
        "svc-ttl-idle": "stopped",
    }


def test_select_ready_service_and_snapshot() -> None:
    registry = PersistentGpuServiceRegistry(
        total_vram_mb=24000,
        device_vram_mb={"cuda:0": 16000, "cuda:1": 8000},
    )
    _make_ready(
        registry,
        _spec("svc-b", model="qwen3:8b", engine="ollama", device="cuda:0", vram_mb=4000),
    )
    _make_ready(
        registry,
        _spec("svc-a", model="qwen3:8b", engine="ollama", device="cuda:0", vram_mb=4000),
    )
    _make_ready(
        registry,
        _spec(
            "svc-c",
            model="whisper-large",
            engine="faster_whisper",
            device="cuda:1",
            vram_mb=2000,
            endpoint="http://127.0.0.1:11435",
        ),
    )
    registry.register(_spec("svc-down", model="qwen3:8b", device="cuda:0", vram_mb=4000))

    assert registry.select_ready_service(model="qwen3:8b")["service_id"] == "svc-a"
    lease_a = registry.acquire("svc-a")
    assert registry.select_ready_service(model="qwen3:8b")["service_id"] == "svc-b"
    assert registry.select_ready_service(engine="faster_whisper")["service_id"] == "svc-c"
    assert registry.select_ready_service(device="cuda:1", model="qwen3:8b") is None
    registry.release(lease_a)

    snap = registry.snapshot(probe_ps=False)
    assert snap["schema"] == GPU_SERVICE_SNAPSHOT_SCHEMA
    assert snap["authority"] == AUTHORITY
    assert snap["grants_execution_authority"] is False
    assert snap["production_gate"] == "HOLD"
    assert snap["reserved_vram_mb"] == 14000
    assert snap["device_reserved_vram_mb"] == {"cuda:0": 12000, "cuda:1": 2000}
    assert all(item["schema"] == GPU_SERVICE_SCHEMA for item in snap["services"])
    assert all(item["residency"]["backend_ps_available"] is False for item in snap["services"])
