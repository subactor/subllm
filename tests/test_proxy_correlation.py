"""Regression tests for client/proxy/attempt correlation and telemetry coverage (LLM-007)."""
from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import subllm.proxy as proxy
from subllm import CompletionResponse, make_proxy_server
from subllm.proxy_forward import resolve_proxy_auth_owner
from subllm.proxy_security import PROXY_BEARER_ENV
from subllm.usage import journal_path, query_usage


def _upstream_capture(response_payload: dict | None = None, *, status: int = 200):
    seen_headers: list[dict[str, str]] = []
    default_body = response_payload or {"message": {"content": "ok"}, "done": True}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen_headers.append({k.lower(): v for k, v in self.headers.items()})
            raw = json.dumps(default_body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen_headers


def _start_proxy(monkeypatch, upstream_url: str):
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **k: None)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=upstream_url)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _post(server, path: str, payload: dict, *, headers: dict[str, str] | None = None):
    req = Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read())
    except HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read())


def test_raw_forward_propagates_distinct_correlation_chain_without_auth_leak(monkeypatch):
    upstream, captured = _upstream_capture({"message": {"content": "private-reply"}, "done": True})
    proxy_srv = _start_proxy(monkeypatch, f"http://127.0.0.1:{upstream.server_address[1]}")
    token_val = f"tok-{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv("SUBLLM_PROXY_TOKEN", token_val)
    try:
        status, resp_headers, _ = _post(
            proxy_srv,
            "/api/chat",
            {"model": "unregistered-local:1b", "messages": [{"role": "user", "content": "SECRET_TEXT"}],
             "stream": False},
            headers={
                "X-Request-ID": "goal1:planner",
                "X-Subactor-Application": "heyasa",
                "X-Subactor-Function": "planner",
                "Authorization": f"Bearer {token_val}",
            },
        )
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
        upstream.shutdown()
        upstream.server_close()

    assert status == 200
    assert len(captured) == 1
    up = captured[0]
    assert up["x-request-id"] == "goal1:planner"
    assert up["x-subactor-client-request-id"] == "goal1:planner"
    assert up["x-subactor-proxy-request-id"].startswith("ollama-")
    assert up["x-subactor-attempt-id"].startswith("att-")
    assert up["x-subactor-proxy-request-id"] != "goal1:planner"
    assert up["x-subactor-attempt-id"] != up["x-subactor-proxy-request-id"]
    assert up["x-subactor-application"] == "heyasa"
    assert up["x-subactor-function"] == "planner"
    assert "authorization" not in up

    lower_resp = {k.lower(): v for k, v in resp_headers.items()}
    assert lower_resp["x-subactor-client-request-id"] == "goal1:planner"
    assert lower_resp["x-subactor-proxy-request-id"] == up["x-subactor-proxy-request-id"]
    assert lower_resp["x-subactor-attempt-id"] == up["x-subactor-attempt-id"]
    assert lower_resp["x-subactor-auth-owner"].startswith("bearer:")
    assert token_val not in lower_resp["x-subactor-auth-owner"]
    raw_journal = journal_path().read_bytes()
    assert b"SECRET_TEXT" not in raw_journal and token_val.encode("utf-8") not in raw_journal


def test_invalid_client_request_id_rejected_before_upstream_dispatch(monkeypatch):
    upstream, captured = _upstream_capture()
    proxy_srv = _start_proxy(monkeypatch, f"http://127.0.0.1:{upstream.server_address[1]}")
    try:
        status, _, body = _post(
            proxy_srv,
            "/api/chat",
            {"model": "unregistered-local:1b", "messages": [{"role": "user", "content": "hi"}], "stream": False},
            headers={"X-Request-ID": "bad id with spaces"},
        )
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
        upstream.shutdown()
        upstream.server_close()

    assert status == 400
    assert body["error"]["code"] == "INVALID_REQUEST"
    assert captured == []


def test_missing_tokens_mean_unknown_and_shared_client_id_keeps_separate_attempts(monkeypatch):
    upstream, _ = _upstream_capture({"message": {"content": "ok"}, "done": True})
    proxy_srv = _start_proxy(monkeypatch, f"http://127.0.0.1:{upstream.server_address[1]}")
    try:
        for app, fn in [("heyasa", "planner"), ("koru-agent", "executor")]:
            st, _, _ = _post(
                proxy_srv,
                "/api/chat",
                {"model": "unregistered-local:1b", "messages": [{"role": "user", "content": "x"}], "stream": False},
                headers={"X-Request-ID": "shared-goal-42", "X-Subactor-Application": app, "X-Subactor-Function": fn},
            )
            assert st == 200
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
        upstream.shutdown()
        upstream.server_close()

    usage = query_usage({})
    assert usage["summary"]["requests"] == 1
    assert usage["summary"]["attempts"] == 2
    assert usage["summary"]["usage_known"] == 0
    assert usage["summary"]["input_tokens"] is None
    assert usage["summary"]["output_tokens"] is None
    assert {(row["application"], row["function"]) for row in usage["attempts"]} == {
        ("heyasa", "planner"),
        ("koru-agent", "executor"),
    }


def test_duplicate_attempt_id_deduplicates_while_collector_failure_never_retries(monkeypatch):
    upstream, captured = _upstream_capture({"message": {"content": "ok"}, "done": True, "prompt_eval_count": 3})
    handler = proxy.SubLLMProxyHandler.__new__(proxy.SubLLMProxyHandler)
    handler.ollama_upstream = f"http://127.0.0.1:{upstream.server_address[1]}"
    handler.headers = {"X-Request-ID": "req-dedup-1", "X-Subactor-Application": "heyasa", "X-Subactor-Function": "run"}
    handler._client_request_id = "req-dedup-1"
    handler._proxy_request_id = "ollama-proxy-1"
    handler._auth_owner = "local-loopback"
    handler._seen_telemetry_attempts = set()
    try:
        t1 = handler._record_forward(
            "POST", "/api/chat", {"model": "local:1b"}, 0.0, 200, None,
            b'{"done": true, "prompt_eval_count": 3}', attempt_id="att-same-1",
        )
        t2 = handler._record_forward(
            "POST", "/api/chat", {"model": "local:1b"}, 0.0, 200, None,
            b'{"done": true, "prompt_eval_count": 3}', attempt_id="att-same-1",
        )
        assert t1 is not None and t2 is None
        assert query_usage({})["summary"]["attempts"] == 1

        # Collector failure on live HTTP request preserves 200 and dispatches upstream once
        monkeypatch.setattr(proxy, "record_attempt", lambda **kw: (_ for _ in ()).throw(RuntimeError("db broken")))
        proxy_srv = _start_proxy(monkeypatch, f"http://127.0.0.1:{upstream.server_address[1]}")
        try:
            st, _, _ = _post(
                proxy_srv,
                "/api/chat",
                {"model": "unregistered-local:1b", "messages": [{"role": "user", "content": "hi"}], "stream": False},
            )
            assert st == 200
            assert len(captured) == 1
        finally:
            proxy_srv.shutdown()
            proxy_srv.server_close()
    finally:
        upstream.shutdown()
        upstream.server_close()


def test_local_qwen_system_one_propagates_correlation_and_survives_collector_error(monkeypatch):
    upstream, captured = _upstream_capture(
        {"model": "qwen3.5:0.8b", "message": {"content": json.dumps({"answers": {"route": "run"}})}, "done": True}
    )
    proxy_srv = _start_proxy(monkeypatch, f"http://127.0.0.1:{upstream.server_address[1]}")
    monkeypatch.setattr(
        proxy,
        "get_upstream_ollama_models",
        lambda *a, **k: [{"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"}],
    )
    monkeypatch.setattr(proxy, "_write_proxy_receipt", lambda *a, **k: None)
    try:
        st1, hdr1, body1 = _post(
            proxy_srv,
            "/v1/decide",
            {"model": "qwen3.5:0.8b", "questions": [{"id": "route", "type": "choice", "options": ["run", "wait"]}]},
            headers={"X-Request-ID": "goal1:decide", "X-Subactor-Application": "heyasa", "X-Subactor-Function": "d1"},
        )
        assert st1 == 200 and body1["answers"] == {"route": "run"}
        usage = query_usage({})
        assert usage["summary"]["attempts"] == 1
        assert usage["summary"]["usage_known"] == 0
        assert usage["attempts"][0]["input_tokens"] is None

        monkeypatch.setattr(proxy, "record_attempt", lambda **kw: (_ for _ in ()).throw(RuntimeError("collector down")))
        st2, _, body2 = _post(
            proxy_srv,
            "/v1/decide",
            {"model": "qwen3.5:0.8b", "questions": [{"id": "route", "type": "choice", "options": ["run", "wait"]}]},
            headers={"X-Request-ID": "goal1:decide-2"},
        )
        assert st2 == 200 and body2["answers"] == {"route": "run"}
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
        upstream.shutdown()
        upstream.server_close()

    assert len(captured) == 2
    assert captured[0]["x-request-id"] == "goal1:decide"
    assert captured[0]["x-subactor-proxy-request-id"].startswith("sysone-")
    assert captured[0]["x-subactor-attempt-id"].startswith("att-")
    lower_hdr1 = {k.lower(): v for k, v in hdr1.items()}
    assert lower_hdr1["x-subactor-client-request-id"] == "goal1:decide"
    assert lower_hdr1["x-subactor-proxy-request-id"] == body1["id"]
    assert lower_hdr1["x-subactor-attempt-id"] == captured[0]["x-subactor-attempt-id"]
    assert lower_hdr1["x-subactor-auth-owner"] == "local-loopback"


def test_receipt_and_auth_owner_stay_distinct_from_caller_metadata(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    resp = CompletionResponse("ok", "zai", "glm-5.3", {}, "stop")
    proxy._write_proxy_receipt(
        "ticket-277", "caller-app", "caller-fn", "glm-5.3", resp, 12,
        client_request_id="req-9", proxy_request_id="chatcmpl-1", attempt_id="att-1",
        auth_owner="local-loopback",
    )
    files = list((tmp_path / ".subactor" / "receipts").glob("ticket-277--*.json"))
    assert len(files) == 1
    doc = json.loads(files[0].read_text(encoding="utf-8"))
    assert doc["client_request_id"] == "req-9"
    assert doc["proxy_request_id"] == "chatcmpl-1"
    assert doc["attempt_id"] == "att-1"
    assert doc["auth_owner"] == "local-loopback"
    assert doc["application"] == "caller-app"
    assert doc["usage_known"] is False
    assert resolve_proxy_auth_owner({"X-Subactor-Application": "spoofed"}, environ={}) == "local-loopback"
    assert PROXY_BEARER_ENV == "SUBLLM_PROXY_TOKEN"


def test_backend_error_on_forward_records_correlated_error_row(monkeypatch):
    upstream, _ = _upstream_capture({"error": "backend failure"}, status=502)
    proxy_srv = _start_proxy(monkeypatch, f"http://127.0.0.1:{upstream.server_address[1]}")
    try:
        status, _, _ = _post(
            proxy_srv,
            "/api/chat",
            {"model": "unregistered-local:1b", "messages": [{"role": "user", "content": "hi"}], "stream": False},
            headers={"X-Request-ID": "goal-err-99", "X-Subactor-Application": "heyasa", "X-Subactor-Function": "err"},
        )
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
        upstream.shutdown()
        upstream.server_close()

    assert status == 502
    usage = query_usage({})
    assert usage["summary"]["attempts"] == 1
    assert usage["summary"]["errors"] == 1
    row = usage["attempts"][0]
    assert row["status"] == "error" and row["diagnostic_code"] == "HTTP_502"
    assert row["input_tokens"] is None and row["output_tokens"] is None
