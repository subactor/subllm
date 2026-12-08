"""Regression tests for LLM-005 / semcod/planfile#377: native Ollama options on registered models."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from subllm import client_routes, openai_worker, proxy
from subllm.errors import CompletionError
from subllm.proxy import make_proxy_server
from subllm.runtime_profile import (
    ProfileError,
    apply_request_parameters,
    ollama_parameter_scope,
)
from subllm.types import ResolvedRoute


def _post_json(server, path: str, payload: dict):
    req = Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
    except HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), dict(exc.headers)


def test_registered_local_model_and_alias_parity_preserve_native_ollama_options(monkeypatch):
    recorded: list[tuple[str, dict]] = []

    class UpstreamHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.loads(raw.decode("utf-8"))
            recorded.append((self.path, body))
            reply = json.dumps({
                "model": body["model"],
                "message": {"role": "assistant", "content": '{"ok": true}'},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 7,
                "eval_count": 3,
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **kw: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)

    def fake_worker(request_payload, *, timeout_seconds, policy_file=None):
        def _redirect_request(source, body):
            req = openai_worker.Request(
                f"http://127.0.0.1:{upstream.server_address[1]}/api/chat",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            return req

        monkeypatch.setattr(openai_worker, "http_request", _redirect_request)
        return openai_worker._execute(request_payload)

    monkeypatch.setattr(client_routes, "_invoke_route", lambda route, msgs, **kw: (
        __import__("subllm.client_workers", fromlist=["_complete_openai_compatible"])._complete_openai_compatible(
            route, msgs,
            timeout_seconds=kw["timeout_seconds"],
            request_id=kw.get("request_id"),
            response_format=kw.get("response_format"),
        )
    ))
    monkeypatch.setattr("subllm.client_workers._run_openai_worker", fake_worker)

    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        opts = {"num_ctx": 4096, "top_k": 24, "repeat_penalty": 1.1}
        msgs = [{"role": "user", "content": "hello"}]

        # 1. Registered catalog model `qwen2.5:1.5b` with native Ollama options
        st_reg, body_reg, hdrs_reg = _post_json(server, "/api/chat", {
            "model": "qwen2.5:1.5b",
            "messages": msgs,
            "options": opts,
            "stream": False,
        })
        assert st_reg == 200
        assert body_reg["message"]["content"] == '{"ok": true}'
        applied_reg = set((hdrs_reg.get("X-Subactor-Applied-Parameters") or "").split(","))
        assert {"context_size", "top_k", "repeat_penalty"}.issubset(applied_reg)

        # 2. Unmanaged local alias `fixture-local:4b` with identical options
        st_alias, body_alias, hdrs_alias = _post_json(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": msgs,
            "options": opts,
            "stream": False,
        })
        assert st_alias == 200
        assert body_alias["message"]["content"] == '{"ok": true}'
        assert "X-Subactor-Applied-Parameters" in hdrs_alias

        # Both hit native /api/chat with identical options enforced (never /v1 dropping num_ctx)
        assert len(recorded) == 2
        assert [p for p, _ in recorded] == ["/api/chat", "/api/chat"]
        for _, req_body in recorded:
            assert req_body["options"]["num_ctx"] == 4096
            assert req_body["options"]["top_k"] == 24
            assert req_body["options"]["repeat_penalty"] == 1.1
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


def test_non_ollama_transport_reports_effective_transport_on_native_options(monkeypatch):
    # Direct scope outside native Ollama API and local_only still fails closed
    with pytest.raises(ProfileError, match="Ollama API"), ollama_parameter_scope({"num_ctx": 4096}):
        pass

    # Non-Ollama route under allow_native_controls=True fails with effective provider/transport (no contradiction)
    cloud_route = ResolvedRoute(
        application="subactor-proxy",
        application_name="SubLLM Proxy",
        application_url="",
        function="chat",
        provider="zai",
        model="glm-5.3",
        priority=10,
        api_base="https://api.z.ai/api/paas/v4",
        api_key_env="ZAI_API_KEY",
        litellm_model="zai/glm-5.3",
        wire_model="glm-5.3",
        extra_headers={},
        transport="openai-compatible",
        api_key="id.secret",
    )
    with (
        ollama_parameter_scope({"num_ctx": 4096}, allow_native_controls=True),
        pytest.raises(CompletionError) as exc_info,
    ):
        apply_request_parameters(cloud_route)
    assert exc_info.value.diagnostic_code == "SUBLLM-PARAMETERS-UNSUPPORTED"
    msg = str(exc_info.value)
    assert "zai" in msg and "openai-compatible" in msg and "context_size" in msg
    assert "require the Ollama API" not in msg

    # HTTP /api/chat with cloud model glm-5.3 and options.num_ctx returns typed 400 naming transport
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **kw: False)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setenv("ZAI_API_KEY", "test-id.test-secret")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream="http://127.0.0.1:1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        st, err, _ = _post_json(server, "/api/chat", {
            "model": "glm-5.3",
            "messages": [{"role": "user", "content": "hi"}],
            "options": {"num_ctx": 4096},
            "stream": False,
        })
        assert st == 400
        assert err["error"]["code"] == "INVALID_REQUEST"
        assert "openai-compatible" in err["error"]["message"]
    finally:
        server.shutdown()
        server.server_close()
