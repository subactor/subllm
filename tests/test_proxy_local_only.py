"""Tests for LLM-002 / semcod/planfile#374: unified local_only & offline policy in proxy."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from subllm import client_routes, proxy
from subllm.client_types import CompletionResponse
from subllm.proxy import make_proxy_server


def _post_json(server, path: str, payload: dict, *, headers: dict[str, str] | None = None):
    req = Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
    except HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)


def _get_json(server, path: str):
    with urlopen(f"http://127.0.0.1:{server.server_address[1]}{path}", timeout=15) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)


def test_offline_flag_blocks_cloud_fallback_and_validates_type_across_generative_endpoints(monkeypatch):
    remote_calls: list[tuple] = []
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **kw: False)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "complete", lambda *a, **kw: remote_calls.append(("complete", a, kw)))
    monkeypatch.setattr(proxy, "_complete_model_direct", lambda *a, **kw: remote_calls.append(("direct", a, kw)))

    server = make_proxy_server("127.0.0.1", 0, ollama_upstream="http://127.0.0.1:1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        headers = {"X-Subactor-Application": "subactor-proxy", "X-Subactor-Function": "chat"}
        msgs = [{"role": "user", "content": "hi"}]
        cases = [
            ("/v1/chat/completions", {"model": "fixture-local:4b", "messages": msgs, "offline": True, "stream": False}),
            ("/v1/chat/completions", {"model": "fixture-local:4b", "messages": msgs, "offline": True, "stream": True}),
            ("/api/chat", {"model": "fixture-local:4b", "messages": msgs, "offline": True, "stream": False}),
            ("/api/chat", {"model": "fixture-local:4b", "messages": msgs, "offline": True, "stream": True}),
            ("/api/chat", {
                "model": "fixture-local:4b",
                "messages": msgs,
                "offline": True,
                "options": {"num_ctx": 2048},
                "stream": False,
            }),
            ("/api/generate", {"model": "fixture-local:4b", "prompt": "hi", "offline": True, "stream": False}),
        ]
        for path, payload in cases:
            status, body, resp_headers = _post_json(server, path, payload, headers=headers)
            assert status == 503, (path, payload, body)
            assert body["error"]["code"] == "LOCAL_MODEL_UNAVAILABLE"
            assert body["error"]["execution_mode"] == "local_only"
            assert body["error"]["reason"] == "local_upstream_unavailable"
            assert resp_headers.get("X-Subactor-Execution-Policy") == "local_only"

        invalid_cases = [
            ("/v1/chat/completions", {"model": "fixture-local:4b", "messages": msgs, "offline": "yes"}),
            ("/api/chat", {"model": "fixture-local:4b", "messages": msgs, "offline": 1}),
            ("/api/chat", {
                "model": "fixture-local:4b",
                "messages": msgs,
                "offline": "true",
                "options": {"temperature": 0.1},
            }),
            ("/api/generate", {"model": "fixture-local:4b", "prompt": "hi", "offline": None}),
        ]
        for path, payload in invalid_cases:
            status, body, _ = _post_json(server, path, payload)
            assert status == 400
            assert body["error"]["code"] == "INVALID_REQUEST"
            assert "offline must be a boolean" in body["error"]["message"]

        assert remote_calls == []
    finally:
        server.shutdown()
        server.server_close()


def test_local_only_execution_mode_reports_policy_and_blocks_catalog_cloud_models(monkeypatch):
    monkeypatch.setenv("SUBLLM_EXECUTION_MODE", "local_only")
    monkeypatch.setenv("ZAI_API_KEY", "fake-id.fake-secret")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-fake")
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **kw: False)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)

    invocations: list[tuple] = []
    monkeypatch.setattr(
        proxy,
        "_complete_route",
        lambda route, *a, **kw: invocations.append((route.provider, route.model)),
    )
    monkeypatch.setattr(
        client_routes,
        "available_routes",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not discover remote credentials in local_only")),
    )
    monkeypatch.setattr(
        proxy,
        "credential_is_valid",
        lambda provider, *_a, **_kw: (_ for _ in ()).throw(AssertionError(f"must not probe {provider} credential")),
    )

    server = make_proxy_server("127.0.0.1", 0, ollama_upstream="http://127.0.0.1:1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        st_health, health, _ = _get_json(server, "/health")
        assert st_health == 200 and health["execution_mode"] == "local_only"
        st_cap, cap, _ = _get_json(server, "/v1/ai/capabilities")
        assert st_cap == 200 and cap["execution_mode"] == "local_only"

        # Catalog cloud model must fail closed without probing remote credentials or invoking routes
        st_cat, cat_err, cat_hdrs = _post_json(server, "/v1/chat/completions", {
            "model": "glm-5.3",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
        })
        assert st_cat == 503
        assert cat_err["error"]["code"] == "LOCAL_MODEL_UNAVAILABLE"
        assert cat_err["error"]["execution_mode"] == "local_only"
        assert cat_err["error"]["reason"] == "local_only_blocked"
        assert cat_hdrs.get("X-Subactor-Execution-Policy") == "local_only"

        # Even explicit offline=false cannot override server execution_mode=local_only
        st_ovr, ovr_err, _ = _post_json(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": "hi"}],
            "offline": False,
            "stream": False,
        })
        assert st_ovr == 503 and ovr_err["error"]["code"] == "LOCAL_MODEL_UNAVAILABLE"
        assert invocations == []
    finally:
        server.shutdown()
        server.server_close()


def test_offline_preserves_explicit_local_route_and_live_ollama_forward(monkeypatch):
    class UpstreamHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps({
                "model": "fixture-local:4b",
                "message": {"role": "assistant", "content": "local-ok"},
                "done": True,
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **kw: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)

    seen_env_modes: list[str | None] = []

    def fake_route_invoke(route, messages, **kwargs):
        return CompletionResponse("route-local-ok", route.provider, route.wire_model)

    orig_complete = proxy.complete

    def wrapped_complete(app, fn, messages, **kwargs):
        env = kwargs.get("environ")
        seen_env_modes.append(env.get("SUBLLM_EXECUTION_MODE") if env else None)
        return orig_complete(app, fn, messages, **kwargs)

    monkeypatch.setattr(proxy, "complete", wrapped_complete)
    monkeypatch.setattr(client_routes, "_invoke_route", fake_route_invoke)

    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        st_fwd, fwd_body, fwd_hdrs = _post_json(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": "hi"}],
            "offline": True,
            "stream": False,
        })
        assert st_fwd == 200 and fwd_body["message"]["content"] == "local-ok"
        assert fwd_hdrs.get("X-Subactor-Execution-Policy") == "local_only"

        st_rt, rt_body, rt_hdrs = _post_json(server, "/v1/chat/completions", {
            "model": "repair-agent/repair-plan",
            "messages": [{"role": "user", "content": "hi"}],
            "offline": True,
            "stream": False,
        })
        assert st_rt == 200 and rt_body["choices"][0]["message"]["content"] == "route-local-ok"
        assert rt_hdrs.get("X-Subactor-Execution-Policy") == "local_only"
        assert seen_env_modes == ["local_only"]

        st_blk, blk_body, blk_hdrs = _post_json(server, "/v1/chat/completions", {
            "model": "subactor-proxy/deepseek-flash",
            "messages": [{"role": "user", "content": "hi"}],
            "offline": True,
            "stream": False,
        })
        assert st_blk == 503
        assert blk_body["error"]["code"] == "LOCAL_MODEL_UNAVAILABLE"
        assert blk_body["error"]["reason"] == "local_only_blocked"
        assert blk_hdrs.get("X-Subactor-Execution-Policy") == "local_only"
        assert seen_env_modes == ["local_only", "local_only"]
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()
