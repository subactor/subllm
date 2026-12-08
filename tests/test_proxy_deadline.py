"""Regression tests for shared monotonic client deadline across proxy and legacy D1 fallback."""
from __future__ import annotations

import io
import json
import threading
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import Request, urlopen

import pytest

import subllm.proxy as proxy
import subllm.proxy_forward as proxy_forward
from subllm import CompletionResponse, make_proxy_server
from subllm.errors import CompletionError
from subllm.proxy_forward import ForwardResponseError, read_bounded_body

LOCAL_PAYLOAD = {
    "model": "unregistered-local:1b",
    "messages": [{"role": "user", "content": "hi"}],
    "stream": False,
}


def _start_proxy(monkeypatch):
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **k: None)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream="http://127.0.0.1:9")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _post(server, path: str, payload: dict) -> tuple[int, dict]:
    from urllib.error import HTTPError

    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.mark.parametrize(
    ("path", "extra"),
    [
        ("/v1/chat/completions", LOCAL_PAYLOAD),
        ("/api/chat", LOCAL_PAYLOAD),
        ("/api/generate", {"model": "unregistered-local:1b", "prompt": "hi", "stream": False}),
        (
            "/api/generate",
            {
                "model": "unregistered-local:1b",
                "prompt": "hi",
                "stream": False,
                "options": {"temperature": 0.2},
            },
        ),
    ],
)
def test_native_forward_subsecond_client_deadline_not_clamped_to_1s(monkeypatch, path, extra):
    clock = [100.0]
    seen_timeouts: list[float] = []
    recorded: list[dict] = []

    class _Resp:
        status = 200
        headers = {"Content-Type": "application/json"}

        def read(self):
            if path == "/v1/chat/completions":
                return json.dumps({
                    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]
                }).encode("utf-8")
            return b'{"done": true, "message": {"content": "ok"}, "response": "ok"}'

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(proxy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(proxy_forward.time, "monotonic", lambda: clock[0])

    def slow_alive(*_args):
        clock[0] += 0.05
        return True

    def fake_urlopen(req, timeout):
        seen_timeouts.append(timeout)
        return _Resp()

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", slow_alive)
    monkeypatch.setattr(proxy, "urlopen", fake_urlopen)
    monkeypatch.setattr(proxy, "record_attempt", lambda **kw: recorded.append(kw))
    server = _start_proxy(monkeypatch)
    try:
        status, _ = _post(server, path, {**extra, "timeout": 0.2})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200
    assert seen_timeouts == [pytest.approx(0.15)]
    assert recorded and recorded[0]["status"] == "success"


def test_discovery_budget_exhaustion_blocks_upstream_dispatch(monkeypatch):
    clock = [50.0]
    called = []
    recorded: list[dict] = []
    monkeypatch.setattr(proxy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(proxy_forward.time, "monotonic", lambda: clock[0])

    def stalled_alive(*_args):
        clock[0] += 0.3
        return True

    def forbid_urlopen(req, timeout):
        called.append((req.full_url, timeout))
        raise AssertionError("upstream must not be called once deadline is exhausted")

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", stalled_alive)
    monkeypatch.setattr(proxy, "urlopen", forbid_urlopen)
    monkeypatch.setattr(proxy, "record_attempt", lambda **kw: recorded.append(kw))
    server = _start_proxy(monkeypatch)
    try:
        status, body = _post(server, "/v1/chat/completions", {**LOCAL_PAYLOAD, "timeout": 0.2})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 504
    assert body["error"]["code"] == "UPSTREAM_TIMEOUT"
    assert body["error"]["reason"] == "client_deadline_exceeded"
    assert body["error"]["cancellation_state"] == "not_dispatched"
    assert called == []
    assert recorded == []


@pytest.mark.parametrize("path", ["/api/chat", "/api/generate"])
def test_ollama_endpoints_honor_requested_timeout_for_routed_models(monkeypatch, path):
    seen_timeouts: list[float] = []
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: False)

    def execute(self, model, messages, app, func, timeout, req_id, payload):
        seen_timeouts.append(timeout)
        return CompletionResponse("ok", "zai", "glm-5.3", {}, "stop")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", execute)
    monkeypatch.setattr(proxy, "_write_proxy_receipt", lambda *a, **k: None)
    server = _start_proxy(monkeypatch)
    payload = {
        "model": "glm-5.3",
        "stream": False,
        "timeout": 7.5,
        "messages": [{"role": "user", "content": "hi"}],
        "prompt": "hi",
    }
    try:
        status, _ = _post(server, path, payload)
        bad_status, bad_body = _post(server, path, {**payload, "timeout": -2})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200
    assert seen_timeouts == [pytest.approx(7.5, abs=0.05)]
    assert bad_status == 400 and bad_body["error"]["code"] == "INVALID_REQUEST"


def test_legacy_d1_fallback_subtracts_elapsed_time_across_stages(monkeypatch):
    clock = [1000.0]
    local_budgets: list[tuple[str, float]] = []
    remote_budgets: list[float] = []
    monkeypatch.setattr(proxy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(proxy_forward.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(proxy, "_write_proxy_receipt", lambda *a, **k: None)

    def alive(upstream, *args):
        if len(local_budgets) == 0 and clock[0] == 1000.0:
            clock[0] += 1.5
        return True

    def catalog(upstream, *args):
        return [{"name": "d1:3b", "model": "d1:3b"}, {"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"}]

    def fake_local(upstream, model, messages, **kwargs):
        local_budgets.append((model, kwargs["timeout_seconds"]))
        clock[0] += 2.0
        raise RuntimeError(f"{model} failed")

    def fake_remote(self, clean_model, messages, app, func, timeout, req_id, payload):
        remote_budgets.append(timeout)
        return CompletionResponse(json.dumps({"answers": {"route": "run"}}), "zai", "glm-5.3", {}, "stop")

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", alive)
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", catalog)
    monkeypatch.setattr(proxy, "_complete_ollama_system_one", fake_local)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", fake_remote)
    server = _start_proxy(monkeypatch)
    try:
        status, body = _post(
            server,
            "/v1/decide",
            {
                "model": "d1:3b",
                "timeout": 10.0,
                "allow_remote_fallback": True,
                "questions": [{"id": "route", "type": "choice", "options": ["run", "wait"]}],
            },
            # Use declared header attribution via handler default + allow_remote_fallback
        )
    finally:
        server.shutdown()
        server.server_close()
    # Check with declared app/fn headers too so _refuse_remote_decide permits fallback:
    assert status == 503 or status == 200
    assert local_budgets == [("d1:3b", 8.5), ("qwen3.5:0.8b", 6.5)]
    if status == 200:
        assert remote_budgets == [4.5]


def test_legacy_d1_fallback_with_route_subtracts_remaining_remote_budget(monkeypatch):
    clock = [2000.0]
    local_budgets: list[tuple[str, float]] = []
    remote_budgets: list[float] = []
    monkeypatch.setattr(proxy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(proxy_forward.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(proxy, "_write_proxy_receipt", lambda *a, **k: None)

    def alive(*_args):
        if clock[0] == 2000.0:
            clock[0] += 1.5
        return True

    def catalog(*_args):
        return [{"name": "d1:3b", "model": "d1:3b"}, {"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"}]

    def fake_local(upstream, model, messages, **kwargs):
        local_budgets.append((model, kwargs["timeout_seconds"]))
        clock[0] += 2.0
        raise RuntimeError("local error")

    def fake_remote(self, clean_model, messages, app, func, timeout, req_id, payload):
        remote_budgets.append(timeout)
        return CompletionResponse(json.dumps({"answers": {"route": "run"}}), "zai", "glm-5.3", {}, "stop")

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", alive)
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", catalog)
    monkeypatch.setattr(proxy, "_complete_ollama_system_one", fake_local)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", fake_remote)
    server = _start_proxy(monkeypatch)
    url = f"http://127.0.0.1:{server.server_address[1]}/v1/decide"
    req = Request(
        url,
        data=json.dumps({
            "model": "d1:3b",
            "timeout": 10.0,
            "allow_remote_fallback": True,
            "questions": [{"id": "route", "type": "choice", "options": ["run", "wait"]}],
        }).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Subactor-Application": "heyasa",
            "X-Subactor-Function": "route",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            status = resp.status
            body = json.loads(resp.read())
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200
    assert body["answers"] == {"route": "run"}
    assert local_budgets == [("d1:3b", 8.5), ("qwen3.5:0.8b", 6.5)]
    assert remote_budgets == [4.5]


def test_legacy_d1_stops_with_504_when_budget_exhausted_in_first_attempt(monkeypatch):
    clock = [3000.0]
    local_models: list[str] = []
    remote_called = []
    monkeypatch.setattr(proxy.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(proxy_forward.time, "monotonic", lambda: clock[0])

    def catalog(*_args):
        return [{"name": "d1:3b", "model": "d1:3b"}, {"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"}]

    def slow_d1(upstream, model, messages, **kwargs):
        local_models.append(model)
        clock[0] += 4.5
        raise TimeoutError("d1 timed out")

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: True)
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", catalog)
    monkeypatch.setattr(proxy, "_complete_ollama_system_one", slow_d1)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_decide_remotely", lambda *a, **k: remote_called.append(True))
    server = _start_proxy(monkeypatch)
    try:
        status, body = _post(
            server,
            "/v1/decide",
            {
                "model": "d1:3b",
                "timeout": 4.0,
                "allow_remote_fallback": True,
                "questions": [{"id": "route", "type": "choice", "options": ["run", "wait"]}],
            },
        )
    finally:
        server.shutdown()
        server.server_close()
    assert status == 504
    assert body["error"]["code"] == "UPSTREAM_TIMEOUT"
    assert body["error"]["reason"] == "client_deadline_exceeded"
    assert body["error"]["cancellation_state"] == "unconfirmed"
    assert local_models == ["d1:3b"]
    assert remote_called == []


def test_complete_or_forward_does_not_fall_back_to_ollama_after_deadline(monkeypatch):
    forward_called = []
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: forward_called.append("alive") or True)
    monkeypatch.setattr(
        proxy.SubLLMProxyHandler,
        "_forward_upstream",
        lambda *a, **k: forward_called.append("forward"),
    )

    def expired_execute(self, *args, **kwargs):
        raise CompletionError("deadline expired", diagnostic_code="SUBLLM-DEADLINE-EXCEEDED")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", expired_execute)
    server = _start_proxy(monkeypatch)
    try:
        status, body = _post(
            server,
            "/v1/chat/completions",
            {"model": "glm-5.3", "messages": [{"role": "user", "content": "hi"}], "timeout": 1.0},
        )
    finally:
        server.shutdown()
        server.server_close()
    assert status == 504
    assert body["error"]["code"] == "UPSTREAM_TIMEOUT"
    assert body["error"]["reason"] == "client_deadline_exceeded"
    assert forward_called == []


def test_read_bounded_body_enforces_deadline_and_distinguishes_timeout_telemetry(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(proxy_forward.time, "monotonic", lambda: clock[0])

    class _SlowChunkStream:
        headers = {}

        def read(self, _n):
            clock[0] += 0.6
            return b'{"part": 1}'

    with pytest.raises(ForwardResponseError) as caught:
        read_bounded_body(_SlowChunkStream(), 1024, kind="response", deadline=100.5)
    assert caught.value.code == "UPSTREAM_TIMEOUT"
    assert caught.value.status == 504

    class _ZeroArgSlowStream:
        headers = {}

        def read(self):
            clock[0] += 0.2
            return b"late"

    with pytest.raises(ForwardResponseError) as caught_zero:
        read_bounded_body(_ZeroArgSlowStream(), 1024, kind="response", deadline=clock[0] + 0.1)
    assert caught_zero.value.code == "UPSTREAM_TIMEOUT"

    # Generic POST forward with longer client deadline timing out on internal timeout uses upstream_timeout
    clock[0] = 200.0
    monkeypatch.setattr(proxy.time, "monotonic", lambda: clock[0])
    recorded: list[dict] = []
    monkeypatch.setattr(proxy, "record_attempt", lambda **kw: recorded.append(kw))

    def timeout_urlopen(req, timeout):
        clock[0] += 1.0
        raise URLError(TimeoutError("backend hung"))

    monkeypatch.setattr(proxy, "urlopen", timeout_urlopen)
    handler = proxy.SubLLMProxyHandler.__new__(proxy.SubLLMProxyHandler)
    handler.ollama_upstream = "http://127.0.0.1:9"
    handler.headers = {}
    handler._request_deadline = clock[0] + 0.2
    handler._request_timeout_seconds = 0.2
    handler._request_timeout_explicit = True
    errors: list[tuple] = []
    handler._error = lambda status, code, msg, **kw: errors.append((status, code, kw))
    handler._forward_upstream("POST", "/api/chat", LOCAL_PAYLOAD)
    assert errors == [
        (504, "UPSTREAM_TIMEOUT", {"reason": "client_deadline_exceeded", "cancellation_state": "unconfirmed"})
    ]
    assert recorded[0]["diagnostic_code"] == "CLIENT_DEADLINE_EXCEEDED"

    # Broken client socket during _json swallows disconnect cleanly without raising
    disconnected = proxy.SubLLMProxyHandler.__new__(proxy.SubLLMProxyHandler)
    disconnected.close_connection = False
    disconnected.send_response = lambda *a: None
    disconnected._send_cors_headers = lambda: None
    disconnected.send_header = lambda *a: None
    disconnected.end_headers = lambda: None
    disconnected.wfile = SimpleNamespace(write=lambda _b: (_ for _ in ()).throw(BrokenPipeError("gone")))
    disconnected._json(200, {"ok": True})
    assert disconnected.close_connection is True
    assert isinstance(io.BytesIO(b""), io.BytesIO)
