"""Local backend GPU admission queue and model residency state contract (LLM-008)."""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.request import Request, urlopen

LOCAL_MAX_ACTIVE_ENV = "SUBLLM_LOCAL_MAX_ACTIVE"
VALID_RESIDENCY_STATES = frozenset({"requested", "loaded", "evicted", "unknown"})


def configured_local_max_active(environ: Mapping[str, str] | None = None) -> int | None:
    """Optional concurrency cap for one local backend (``None`` when unset)."""
    source = os.environ if environ is None else environ
    raw = source.get(LOCAL_MAX_ACTIVE_ENV)
    if raw is None or not str(raw).strip():
        return None
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"{LOCAL_MAX_ACTIVE_ENV} must be a positive integer") from exc
    if value < 1:
        raise ValueError(f"{LOCAL_MAX_ACTIVE_ENV} must be at least 1")
    return value


def get_upstream_ollama_ps(upstream_url: str, timeout: float = 0.5) -> list[dict[str, Any]] | None:
    """Query live Ollama ``/api/ps`` residency without ever substituting ``/api/tags``."""
    url = f"{upstream_url.rstrip('/')}/api/ps"
    try:
        with urlopen(Request(url, headers={"User-Agent": "subllm-proxy"}), timeout=timeout) as resp:
            if not 200 <= resp.status < 300:
                return None
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    models = data.get("models") if isinstance(data, Mapping) else None
    if not isinstance(models, list) or any(not isinstance(item, Mapping) for item in models):
        return None
    return [dict(item) for item in models]


@dataclass(slots=True)
class AdmissionTicket:
    """Active slot and residency tracking lease for one local backend invocation."""

    upstream_url: str
    model: str
    keep_alive: int | None
    limited: bool
    wait_seconds: float
    _released: bool = False


class _UpstreamState:
    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.active = 0
        self.active_models: list[str] = []
        self.queue: deque[int] = deque()
        self.next_token = 1
        self.models: dict[str, dict[str, Any]] = {}


class LocalBackendAdmission:
    """Shared per-upstream admission queue and residency state machine."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._upstreams: dict[str, _UpstreamState] = {}

    def _state(self, upstream_url: str) -> _UpstreamState:
        key = upstream_url.rstrip("/")
        with self._guard:
            bucket = self._upstreams.get(key)
            if bucket is None:
                bucket = _UpstreamState()
                self._upstreams[key] = bucket
            return bucket

    def acquire(
        self,
        upstream_url: str,
        model: str,
        *,
        keep_alive: int | None = None,
        deadline: float | None = None,
        max_active: int | None = None,
    ) -> AdmissionTicket:
        """Reserve an active local inference slot with FIFO ordering and bounded deadline wait."""
        bucket = self._state(upstream_url)
        cap = configured_local_max_active() if max_active is None else max_active
        started = time.monotonic()
        with bucket.cond:
            entry = bucket.models.setdefault(model, {"state": "unknown", "keep_alive": None, "source": "admission"})
            if entry["state"] != "loaded":
                entry["state"] = "requested"
                entry["keep_alive"] = keep_alive
                entry["source"] = "admission"
            if cap is None:
                bucket.active += 1
                bucket.active_models.append(model)
                entry["state"] = "loaded"
                entry["keep_alive"] = keep_alive
                return AdmissionTicket(
                    upstream_url=upstream_url.rstrip("/"),
                    model=model,
                    keep_alive=keep_alive,
                    limited=False,
                    wait_seconds=0.0,
                )
            token = bucket.next_token
            bucket.next_token += 1
            bucket.queue.append(token)
            try:
                while bucket.active >= cap or bucket.queue[0] != token:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("local backend admission wait exceeded request deadline")
                        bucket.cond.wait(timeout=remaining)
                    else:
                        bucket.cond.wait()
            except Exception:
                if token in bucket.queue:
                    bucket.queue.remove(token)
                if entry["state"] == "requested" and model not in bucket.active_models:
                    entry["state"] = "unknown"
                bucket.cond.notify_all()
                raise
            bucket.queue.popleft()
            bucket.active += 1
            bucket.active_models.append(model)
            # With single active capacity and zero keep_alive eviction tracking, prior resident models
            # not currently active revert to evicted/unknown when evicted on switch.
            if cap == 1:
                for other_name, other_info in bucket.models.items():
                    if other_name != model and other_info.get("state") == "loaded":
                        other_info["state"] = "evicted"
            entry["state"] = "loaded"
            entry["keep_alive"] = keep_alive
            bucket.cond.notify_all()
        return AdmissionTicket(
            upstream_url=upstream_url.rstrip("/"),
            model=model,
            keep_alive=keep_alive,
            limited=True,
            wait_seconds=max(0.0, time.monotonic() - started),
        )

    def release(self, ticket: AdmissionTicket, *, failed: bool = False) -> str:
        """Release an acquired slot and record terminal residency state (``loaded`` vs ``evicted``)."""
        if ticket._released:
            return "unknown"
        bucket = self._state(ticket.upstream_url)
        with bucket.cond:
            if ticket._released:
                return "unknown"
            ticket._released = True
            bucket.active = max(0, bucket.active - 1)
            if ticket.model in bucket.active_models:
                bucket.active_models.remove(ticket.model)
            if failed:
                terminal = "unknown"
            elif ticket.keep_alive == 0:
                terminal = "evicted"
            else:
                terminal = "loaded"
            bucket.models[ticket.model] = {
                "state": terminal,
                "keep_alive": ticket.keep_alive,
                "source": "admission",
            }
            bucket.cond.notify_all()
            return terminal

    @contextmanager
    def slot(
        self,
        upstream_url: str,
        model: str,
        *,
        keep_alive: int | None = None,
        deadline: float | None = None,
        max_active: int | None = None,
    ):
        ticket = self.acquire(
            upstream_url,
            model,
            keep_alive=keep_alive,
            deadline=deadline,
            max_active=max_active,
        )
        failed = False
        try:
            yield ticket
        except Exception:
            failed = True
            raise
        finally:
            self.release(ticket, failed=failed)

    def snapshot(
        self,
        upstream_url: str,
        *,
        upstream_alive: bool = False,
        probe_ps: bool = True,
        max_active: int | None = None,
    ) -> dict[str, Any]:
        """Return honest model residency snapshot (``requested``/``loaded``/``evicted``/``unknown``)."""
        key = upstream_url.rstrip("/")
        bucket = self._state(key)
        ps_models = get_upstream_ollama_ps(key) if (upstream_alive and probe_ps) else None
        cap = configured_local_max_active() if max_active is None else max_active
        with bucket.cond:
            models: dict[str, dict[str, Any]] = {
                name: dict(info) for name, info in bucket.models.items()
            }
            admission = {
                "max_active": cap,
                "active": bucket.active,
                "queued": len(bucket.queue),
                "active_models": list(bucket.active_models),
            }
        if ps_models is not None:
            resident_names: set[str] = set()
            for item in ps_models:
                name = str(item.get("name") or item.get("model") or "").strip()
                if not name:
                    continue
                resident_names.add(name)
                prev = models.get(name, {})
                models[name] = {
                    "state": "loaded",
                    "keep_alive": prev.get("keep_alive"),
                    "size_vram": item.get("size_vram"),
                    "expires_at": item.get("expires_at"),
                    "source": "upstream_ps",
                }
            for name, info in models.items():
                if name not in resident_names and info.get("source") == "upstream_ps":
                    info["state"] = "evicted"
        elif upstream_alive and probe_ps:
            for info in models.values():
                if info.get("source") == "upstream_ps":
                    info["state"] = "unknown"
        return {
            "schema": "subllm.residency/v1",
            "upstream": key,
            "backend_ps_available": ps_models is not None,
            "admission": admission,
            "models": models,
        }

    def reset(self) -> None:
        with self._guard:
            self._upstreams.clear()


LOCAL_ADMISSION = LocalBackendAdmission()
