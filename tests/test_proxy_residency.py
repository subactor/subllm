"""Tests for local backend residency admission, keep_alive propagation, and non-object JSON guards."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

import subllm.proxy as proxy
from subllm import make_proxy_server
from subllm.proxy_forward import remaining_deadline_budget
from subllm.residency import LOCAL_ADMISSION
from subllm.runtime_profile import GatewayClient, ProfileError, ProfileStore


def _upstream_server(*, delay: float = 0.0, ps_models: list[dict] | None = None, tags_only: list[dict] | None = None):
    state = {
        "requests": [],
        "active": 0,
        "max_active": 0,
        "ps_models": ps_models,
        "tags": tags_only or [],
        "delay": delay,
        "gate": None,
        "entered": threading.Event(),
    }
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, doc: dict):
            raw = json.dumps(doc).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            if self.path == "/api/ps":
                if state["ps_models"] is None:
                    self._send(500, {"error": "ps unavailable"})
                else:
                    self._send(200, {"models": state["ps_models"]})
                return
            if self.path == "/api/tags":
                self._send(200, {"models": state["tags"]})
                return
            self._send(200, {"status": "ok"})

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            with lock:
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
                state["requests"].append((self.path, body))
            try:
                if state["gate"] is not None:
                    state["entered"].set()
                    state["gate"].wait(timeout=5)
                if state["delay"] > 0:
                    time.sleep(state["delay"])
                if self.path == "/v1/systemone":
                    model = body.get("model") or "d1:3b"
                    answers = {
                        q: {"type": "choice", "choice": "run", "probabilities": {"run": 0.9, "wait": 0.1}}
                        for q in body.get("questions", {})
                    }
                    self._send(200, {
                        "model": model,
                        "usage": {"input_tokens": 5, "output_tokens": 0},
                        "answers": answers,
                    })
                else:
                    self._send(200, {
                        "model": body.get("model") or "local:1b",
                        "message": {"role": "assistant", "content": "ok"},
                        "response": "ok",
                        "done": True,
                    })
            finally:
                with lock:
                    state["active"] -= 1

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def _request(server, method: str, path: str, raw_body: bytes | None = None, *, headers: dict | None = None):
    req = Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}",
        data=raw_body,
        headers={"Content-Type": "application/json", **(headers or {})},
        method=method,
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read())
    except HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read())


def test_offline_decide_and_forward_propagate_keep_alive_zero_and_update_residency(monkeypatch):
    LOCAL_ADMISSION.reset()
    upstream, state = _upstream_server(
        ps_models=None,
        tags_only=[{"name": "catalog-only:7b", "model": "catalog-only:7b", "size": 100}],
    )
    up_url = f"http://127.0.0.1:{upstream.server_address[1]}"
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **k: None)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=up_url)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # /v1/decide offline=true passes explicit keep_alive=0 to native SDK & reports evicted
        st, hdrs, body = _request(
            server,
            "POST",
            "/v1/decide",
            json.dumps({
                "model": "d1:3b",
                "offline": True,
                "keep_alive": 0,
                "questions": [{"id": "q", "type": "choice", "question": "Pick one?", "options": ["run", "wait"]}],
            }).encode(),
        )
        assert st == 200
        assert state["requests"][-1][0] == "/v1/systemone"
        assert state["requests"][-1][1]["model"] == "d1:3b"
        assert state["requests"][-1][1]["keep_alive"] == 0
        assert body["residency_state"] == "evicted"
        assert hdrs["X-Subactor-Residency-State"] == "evicted"
        assert hdrs["X-Subactor-Keep-Alive"] == "0"

        # /api/chat forwards keep_alive=45 and transitions model residency to loaded
        st2, hdrs2, _ = _request(
            server,
            "POST",
            "/api/chat",
            json.dumps({
                "model": "unregistered-local:1b",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
                "keep_alive": 45,
            }).encode(),
        )
        assert st2 == 200
        assert hdrs2["X-Subactor-Residency-State"] == "loaded"
        assert hdrs2["X-Subactor-Keep-Alive"] == "45"

        # Invalid keep_alive returns 400 cleanly
        st_bad, _, err_bad = _request(
            server,
            "POST",
            "/api/chat",
            json.dumps({
                "model": "unregistered-local:1b",
                "messages": [{"role": "user", "content": "hi"}],
                "keep_alive": "10h",
            }).encode(),
        )
        assert st_bad == 400 and err_bad["error"]["code"] == "INVALID_REQUEST"

        # GET /v1/ai/residency reports loaded/evicted/unknown cleanly and NEVER treats /api/tags as loaded
        st_res, _, res_doc = _request(server, "GET", "/v1/ai/residency")
        assert st_res == 200
        assert res_doc["backend_ps_available"] is False
        assert res_doc["models"]["d1:3b"]["state"] == "evicted"
        assert res_doc["models"]["unregistered-local:1b"]["state"] == "loaded"
        assert "catalog-only:7b" not in res_doc["models"]
    finally:
        LOCAL_ADMISSION.reset()
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


def test_role_profile_keep_alive_and_residency_ps_readback(monkeypatch, tmp_path: Path):
    LOCAL_ADMISSION.reset()
    upstream, state = _upstream_server(
        ps_models=[{"name": "qwen2.5:1.5b", "size_vram": 1024, "expires_at": "2026-12-08T18:00:00Z"}]
    )
    up_url = f"http://127.0.0.1:{upstream.server_address[1]}"
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **k: None)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=up_url)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        store = ProfileStore(tmp_path / "ai-runtime.json")
        profile = store.load()
        profile["enabled"] = True
        profile["gateway"] = {"url": f"http://127.0.0.1:{server.server_address[1]}", "api_key": ""}
        profile["roles"].update({
            "planner": {
                "model": "unregistered-local:1b",
                "parameters": {"protocol": "ollama", "keep_alive": 0, "timeout": 10},
            },
            "generator": {
                "model": "glm-5.3",
                "parameters": {"protocol": "openai", "timeout": 10},
            },
        })
        store.save(profile, expected_revision=0)
        client = GatewayClient(store.load(), application="autodo-test")
        reply = client.infer("planner", {"messages": [{"role": "user", "content": "hi"}]})
        assert reply["choices"][0]["message"]["content"] == "ok"
        assert state["requests"][-1][1]["keep_alive"] == 0

        # Non-Ollama OpenAI role rejects keep_alive explicitly rather than silently ignoring it
        with pytest.raises(ProfileError, match="keep_alive"):
            client.infer("generator", {"messages": [{"role": "user", "content": "hi"}], "keep_alive": 0})

        _, _, res_doc = _request(server, "GET", "/v1/ai/residency")
        assert res_doc["backend_ps_available"] is True
        assert res_doc["models"]["qwen2.5:1.5b"]["state"] == "loaded"
        assert res_doc["models"]["qwen2.5:1.5b"]["source"] == "upstream_ps"
    finally:
        LOCAL_ADMISSION.reset()
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


def test_single_backend_admission_serializes_concurrent_requests_and_times_out_cleanly(monkeypatch):
    LOCAL_ADMISSION.reset()
    upstream, state = _upstream_server()
    gate = threading.Event()
    state["gate"] = gate
    monkeypatch.setenv("SUBLLM_LOCAL_MAX_ACTIVE", "1")
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **k: None)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results: list[tuple[int, dict]] = []
    try:
        def send_first():
            st, _, doc = _request(
                server,
                "POST",
                "/api/chat",
                json.dumps({
                    "model": "planner-local:1b",
                    "messages": [{"role": "user", "content": "first"}],
                    "stream": False,
                    "timeout": 5.0,
                }).encode(),
            )
            results.append((st, doc))

        t1 = threading.Thread(target=send_first)
        t1.start()
        assert state["entered"].wait(timeout=3)

        # Second caller arrives while slot=1 is busy and times out waiting on queue deadline
        st2, _, doc2 = _request(
            server,
            "POST",
            "/api/chat",
            json.dumps({
                "model": "generator-local:1b",
                "messages": [{"role": "user", "content": "second"}],
                "stream": False,
                "timeout": 0.15,
            }).encode(),
        )
        assert st2 == 504 and doc2["error"]["code"] == "UPSTREAM_TIMEOUT"
        assert doc2["error"]["cancellation_state"] == "not_dispatched"

        gate.set()
        t1.join(timeout=5)
        assert results and results[0][0] == 200
        assert state["max_active"] == 1
        assert len(state["requests"]) == 1

        # Next request still acquires cleanly (no leaked slot!)
        state["gate"] = None
        st3, _, _ = _request(
            server,
            "POST",
            "/api/chat",
            json.dumps({
                "model": "generator-local:1b",
                "messages": [{"role": "user", "content": "third"}],
                "stream": False,
                "timeout": 2.0,
            }).encode(),
        )
        assert st3 == 200
    finally:
        gate.set()
        LOCAL_ADMISSION.reset()
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


@pytest.mark.parametrize("endpoint", ["/v1/decide", "/api/chat", "/v1/chat/completions", "/v1/decide/warmup"])
@pytest.mark.parametrize(
    "raw_payload",
    [
        b"[]",
        b"null",
        b'"text"',
        b"12",
        b'{"a": 1, "a": 2}',
        b'{"timeout": NaN}',
        b"\xff\xfe\xfd",
    ],
)
def test_non_object_and_malformed_json_matrix_rejected_with_400_and_zero_backend_calls(
    monkeypatch, endpoint, raw_payload
):
    upstream, state = _upstream_server()
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **k: None)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _, body = _request(server, "POST", endpoint, raw_payload)
        assert status == 400
        assert "error" in body and body["error"]["code"] in {"INVALID_REQUEST", "PROXY-001"}
        assert state["requests"] == []

        # Subsequent valid request still succeeds normally
        ok_status, _, _ = _request(
            server,
            "POST",
            "/api/chat",
            json.dumps({
                "model": "unregistered-local:1b",
                "messages": [{"role": "user", "content": "ok"}],
                "stream": False,
            }).encode(),
        )
        assert ok_status == 200
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


def test_remaining_deadline_budget_absorbs_ci_jitter_margin():
    assert remaining_deadline_budget(300.0, 1300.0, now=1000.0 + 0.01) == 300.0
    assert remaining_deadline_budget(0.2, 100.2, now=100.0 + 0.05) == pytest.approx(0.15)
