"""SUB-04: raw Ollama forwards are recorded in the usage journal with attribution, counts only."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

import subllm.proxy as proxy
from subllm import make_proxy_server
from subllm.usage import journal_path, query_usage

SECRET_PROMPT = "prompt-text-that-must-never-be-logged"
SECRET_ANSWER = "answer-text-that-must-never-be-logged"


def _upstream(status: int = 200):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            if self.path == "/api/embed":
                body = json.dumps({"embeddings": [[0.1, 0.2]], "prompt_eval_count": 6}).encode()
            elif self.path == "/v1/embeddings":
                usage = {"prompt_tokens": 4, "total_tokens": 4}
                body = json.dumps({"data": [{"embedding": [0.1]}], "usage": usage}).encode()
            elif self.path.startswith("/api/") and request.get("stream"):
                lines = [{"message": {"content": SECRET_ANSWER}, "done": False},
                         {"done": True, "prompt_eval_count": 21, "eval_count": 8}]
                body = "\n".join(json.dumps(line) for line in lines).encode()
            elif self.path.startswith("/api/"):
                body = json.dumps({"message": {"content": SECRET_ANSWER}, "done": True,
                                   "prompt_eval_count": 11, "eval_count": 5}).encode()
            else:
                body = json.dumps({"choices": [{"message": {"content": SECRET_ANSWER}}],
                                   "usage": {"prompt_tokens": 13, "completion_tokens": 3}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def forward(monkeypatch):
    servers = []

    def start(status: int = 200):
        upstream = _upstream(status)
        monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
        monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
        server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.extend([server, upstream])
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _post(server, path, payload, headers=None):
    req = Request(f"http://127.0.0.1:{server.server_address[1]}{path}", data=json.dumps(payload).encode(),
                  headers={"Content-Type": "application/json", **(headers or {})}, method="POST")
    try:
        with urlopen(req, timeout=30) as resp:
            return resp.status
    except HTTPError as exc:
        return exc.code


def _attempts():
    return query_usage({"provider": "ollama"})["attempts"]


@pytest.mark.parametrize(("path", "stream", "tokens"), [
    ("/api/chat", False, (11, 5)), ("/api/chat", True, (21, 8)), ("/api/generate", False, (11, 5)),
    ("/v1/chat/completions", False, (13, 3)), ("/api/embed", False, (6, None)), ("/v1/embeddings", False, (4, None)),
])
def test_forward_is_journaled_with_attribution_and_counts(forward, path, stream, tokens):
    server = forward()
    payload = {"model": "qwen2.5-coder:7b", "stream": stream, "prompt": SECRET_PROMPT,
               "messages": [{"role": "user", "content": SECRET_PROMPT}]}
    headers = {"X-Subactor-Application": "autonom", "X-Subactor-Function": "argfill"}
    assert _post(server, path, payload, headers) == 200
    attempt, = _attempts()
    assert (attempt["application"], attempt["function"], attempt["provider"], attempt["model"]) == (
        "autonom", "argfill", "ollama", "qwen2.5-coder:7b")
    assert attempt["status"] == "success"
    assert (attempt["input_tokens"], attempt["output_tokens"]) == tokens
    raw = journal_path().read_bytes()
    assert SECRET_PROMPT.encode() not in raw and SECRET_ANSWER.encode() not in raw


def test_forward_without_headers_is_attributed_to_the_proxy(forward):
    server = forward()
    assert _post(server, "/api/chat", {"model": "d1:3b", "messages": [{"role": "user", "content": "x"}]}) == 200
    attempt, = _attempts()
    assert (attempt["application"], attempt["function"]) == ("subactor-proxy", "forward")


def test_upstream_http_error_is_journaled_as_error(forward):
    server = forward(status=500)
    assert _post(server, "/api/chat", {"model": "d1:3b", "messages": [{"role": "user", "content": "x"}]}) == 500
    attempt, = _attempts()
    assert attempt["status"] == "error" and attempt["diagnostic_code"] == "HTTP_500"
    assert attempt["input_tokens"] is None


@pytest.mark.parametrize(("path", "body", "expected"), [
    ("/api/chat", b'{"done": true, "prompt_eval_count": 4, "eval_count": 2}',
     {"prompt_tokens": 4, "completion_tokens": 2}),
    ("/v1/chat/completions",
     b'data: {"choices": []}\n\ndata: {"usage": {"prompt_tokens": 7, "completion_tokens": 1}}\n\ndata: [DONE]\n',
     {"prompt_tokens": 7, "completion_tokens": 1}),
    ("/api/chat", b"not json", {}), ("/api/chat", b"\xff\xfe", {}),
    ("/api/chat", b'{"done": true, "prompt_eval_count": -1, "eval_count": "2"}', {}),
])
def test_forward_usage_counts(path, body, expected):
    assert proxy.forward_usage_counts(path, body) == expected


def test_parse_strict_json_object_and_correlated_telemetry():
    from subllm.proxy_forward import ForwardJSONError, correlate_forward_telemetry, parse_strict_json_object

    assert parse_strict_json_object(b'{"model":"d1:3b"}') == {"model": "d1:3b"}
    for raw, status in [(b"[1, 2]", 400), (b"null", 400), (b"123", 400), (b'{"a":1,"a":2}', 400),
                        (b'{"x":NaN}', 400), (b"\xff\xfe", 400), (b"{}" * 600_000, 413)]:
        with pytest.raises(ForwardJSONError) as exc_info:
            parse_strict_json_object(raw)
        assert exc_info.value.status == status
    try:
        parse_strict_json_object(f'["{SECRET_PROMPT}"]'.encode())
    except ForwardJSONError as err:
        assert SECRET_PROMPT not in str(err)

    seen = set()
    missing_usage = correlate_forward_telemetry(
        "/api/chat", b'{"message":{"content":"ok"}}',
        client_request_id="req-client-1", proxy_request_id="proxy-9", attempt_id="att-1",
        auth_owner="local-user", application="subactor-autonomy", function="generator", seen_attempts=seen,
    )
    assert missing_usage["usage_known"] is False
    assert missing_usage["input_tokens"] is None and missing_usage["output_tokens"] is None
    assert (missing_usage["client_request_id"], missing_usage["proxy_request_id"], missing_usage["attempt_id"]) == (
        "req-client-1", "proxy-9", "att-1"
    )
    assert correlate_forward_telemetry(
        "/api/chat", b"{}", client_request_id="req-client-1", proxy_request_id="proxy-9",
        attempt_id="att-1", seen_attempts=seen,
    ) is None


def _post_with_body(server, path: str, payload: dict) -> tuple[int, dict, bytes]:
    req = Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Subactor-Application": "autodo",
                 "X-Subactor-Function": "decide"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=30) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            body: dict = {}
            if "application/json" in ctype or (raw.strip().startswith(b"{") and b"\n" not in raw.strip()):
                try:
                    body = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    body = {}
            return resp.status, body, raw
    except HTTPError as exc:
        raw = exc.read()
        return exc.code, json.loads(raw.decode("utf-8")), raw


_INT_VALUE_SCHEMA = {
    "type": "object",
    "properties": {"value": {"type": "integer"}},
    "required": ["value"],
    "additionalProperties": False,
}


def test_raw_local_forwarding_enforces_response_format_and_native_format_schema(monkeypatch):
    served: list[tuple[int, bytes, dict[str, str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            data = json.dumps({"models": [{"name": "fixture-local:4b"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, body, extra = served.pop(0)
            self.send_response(status)
            self.send_header("Content-Type", extra.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "complete", lambda *a, **kw: pytest.fail("must not fall back to cloud"))
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # 1. Native Ollama `format` schema mismatch -> 502 (never 200)
        served.append((200, json.dumps({
            "model": "fixture-local:4b",
            "message": {"role": "assistant", "content": '{"value":"wrong-type"}'},
            "done": True,
        }).encode(), {}))
        status, err, _ = _post_with_body(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": SECRET_PROMPT}],
            "format": _INT_VALUE_SCHEMA,
            "stream": False,
        })
        assert status == 502
        assert err["error"]["code"] == "RESPONSE_QUALITY_REJECTED"
        assert "wrong-type" not in json.dumps(err)
        assert SECRET_PROMPT not in json.dumps(err)

        # 2. Pretty-printed valid schema reply on `/api/generate` -> 200
        served.append((200, json.dumps({
            "model": "fixture-local:4b",
            "response": '{"value": 42}',
            "done": True,
        }, indent=2).encode(), {}))
        status, ok, _ = _post_with_body(server, "/api/generate", {
            "model": "fixture-local:4b",
            "prompt": "ok",
            "format": _INT_VALUE_SCHEMA,
            "stream": False,
        })
        assert status == 200 and ok["response"] == '{"value": 42}'

        # 3. Duplicate keys / non-finite JSON in forwarded response_format -> 502
        for bad_content in ('{"value":1,"value":2}', '{"value":NaN}'):
            served.append((200, json.dumps({
                "choices": [{"message": {"content": bad_content}, "finish_reason": "stop"}],
            }).encode(), {}))
            status, err, _ = _post_with_body(server, "/v1/chat/completions", {
                "model": "fixture-local:4b",
                "messages": [{"role": "user", "content": "ok"}],
                "response_format": {"type": "json_schema", "json_schema": {"schema": _INT_VALUE_SCHEMA}},
                "stream": False,
            })
            assert status == 502 and err["error"]["code"] in {"INVALID_UPSTREAM_RESPONSE", "RESPONSE_QUALITY_REJECTED"}

        # 4. Streaming NDJSON incomplete (no done: true) and schema-valid complete stream
        served.append((200, (
            b'{"message":{"content":"{\\"value\\":"},"done":false}\n'
            b'{"message":{"content":"7}"},"done":false}\n'
        ), {"Content-Type": "application/x-ndjson"}))
        status, err, _ = _post_with_body(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": "ok"}],
            "format": _INT_VALUE_SCHEMA,
            "stream": True,
        })
        assert status == 502 and err["error"]["code"] == "RESPONSE_INCOMPLETE"

        served.append((200, (
            b'{"message":{"content":"{\\"value\\":"},"done":false}\n'
            b'{"message":{"content":"7}"},"done":true,"prompt_eval_count":5,"eval_count":2}\n'
        ), {"Content-Type": "application/x-ndjson"}))
        status, _, raw = _post_with_body(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": "ok"}],
            "format": _INT_VALUE_SCHEMA,
            "stream": True,
        })
        assert status == 200 and b'"done":true' in raw

        # 5. SSE stream on /v1/chat/completions validated against response_format
        served.append((200, (
            b'data: {"choices":[{"delta":{"content":"{\\"value\\":\\"bad\\"}"}}]}\n\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            b'data: [DONE]\n\n'
        ), {"Content-Type": "text/event-stream"}))
        status, err, _ = _post_with_body(server, "/v1/chat/completions", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": "ok"}],
            "response_format": {"type": "json_schema", "json_schema": {"schema": _INT_VALUE_SCHEMA}},
            "stream": True,
        })
        assert status == 502 and err["error"]["code"] == "RESPONSE_QUALITY_REJECTED"
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


def test_raw_local_forwarding_bounds_success_error_and_stream_reads_and_keeps_catalog_parity(monkeypatch):
    from subllm import CompletionResponse
    from subllm.errors import RESPONSE_QUALITY_CODE
    from subllm.proxy_forward import read_bounded_body

    # Check read_bounded_body short-circuits oversized Content-Length BEFORE any read() call
    class NeverReadStream:
        headers = {"Content-Length": "900"}

        def read(self, *_a):
            raise AssertionError("must reject declared oversized Content-Length before reading")

    with pytest.raises(proxy.ForwardResponseError) as exc_info:
        read_bounded_body(NeverReadStream(), 256, kind="response")
    assert exc_info.value.code == "UPSTREAM_RESPONSE_TOO_LARGE"

    # Incremental read stops immediately upon crossing limit without buffering huge payload
    class ChunkedInfinite:
        headers: dict[str, str] = {}
        reads = 0

        def read(self, n=-1):
            self.reads += 1
            return b"x" * (n if n > 0 else 1024)

    stream = ChunkedInfinite()
    with pytest.raises(proxy.ForwardResponseError) as exc_info:
        read_bounded_body(stream, 300, kind="response")
    assert exc_info.value.code == "UPSTREAM_RESPONSE_TOO_LARGE"
    assert stream.reads == 1

    # End-to-end HTTP bounds for success, HTTP error body, and catalog/local parity
    monkeypatch.setattr(proxy, "MAX_UPSTREAM_RESPONSE_BYTES", 256)
    monkeypatch.setattr(proxy, "MAX_UPSTREAM_ERROR_BYTES", 128)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)

    responses: list[tuple[int, bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, body = responses.pop(0)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # Oversized upstream 200 body -> 502 UPSTREAM_RESPONSE_TOO_LARGE
        responses.append((200, json.dumps({
            "message": {"role": "assistant", "content": "A" * 400},
            "done": True,
        }).encode()))
        status, err, _ = _post_with_body(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": "x"}],
            "stream": False,
        })
        assert status == 502 and err["error"]["code"] == "UPSTREAM_RESPONSE_TOO_LARGE"

        # Oversized upstream HTTP 500 error body -> 502 UPSTREAM_RESPONSE_TOO_LARGE
        responses.append((500, json.dumps({"error": "E" * 300}).encode()))
        status, err, _ = _post_with_body(server, "/api/chat", {
            "model": "fixture-local:4b",
            "messages": [{"role": "user", "content": "x"}],
            "stream": False,
        })
        assert status == 502 and err["error"]["code"] == "UPSTREAM_RESPONSE_TOO_LARGE"

        # Parity: routed and catalog executions passing native Ollama `format` receive normalized contract
        seen_formats = []

        def fake_complete(app, fn, messages, **kwargs):
            seen_formats.append(("route", kwargs.get("response_format")))
            return CompletionResponse('{"value": 9}', "zai", "glm-5.3")

        def fake_direct(model_id, messages, **kwargs):
            seen_formats.append(("catalog", kwargs.get("response_format")))
            return CompletionResponse('{"value": 10}', "zai", model_id)

        monkeypatch.setattr(proxy, "complete", fake_complete)
        monkeypatch.setattr(proxy, "_complete_model_direct", fake_direct)
        status, ok_route, _ = _post_with_body(server, "/api/chat", {
            "model": "subactor-proxy/chat",
            "messages": [{"role": "user", "content": "x"}],
            "format": _INT_VALUE_SCHEMA,
            "stream": False,
        })
        assert status == 200 and ok_route["message"]["content"] == '{"value": 9}'

        status, ok_catalog, _ = _post_with_body(server, "/api/chat", {
            "model": "glm-5.3",
            "messages": [{"role": "user", "content": "x"}],
            "format": _INT_VALUE_SCHEMA,
            "stream": False,
        })
        assert status == 200 and ok_catalog["message"]["content"] == '{"value": 10}'
        expected_contract = {"type": "json_schema", "json_schema": {"schema": _INT_VALUE_SCHEMA}}
        assert seen_formats == [("route", expected_contract), ("catalog", expected_contract)]
        # Suppress unused import warning on RESPONSE_QUALITY_CODE while confirming constant exists
        assert RESPONSE_QUALITY_CODE
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()
