"""Tests for authentic local model catalog, version/capabilities, and /api/show (LLM-006)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import subllm.proxy as proxy
from subllm import make_proxy_server


def _upstream_server(tags: list[dict], *, backend_version: str = "0.17.9", show_map: dict[str, dict] | None = None):
    state = {"tags": list(tags), "version": backend_version}
    show_lookup = show_map or {}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, doc: dict):
            raw = json.dumps(doc).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            if self.path == "/api/version":
                self._send(200, {"version": state["version"]})
                return
            self._send(200, {"models": state["tags"]})

        def do_POST(self):  # noqa: N802
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            name = payload.get("name") or payload.get("model")
            if name in show_lookup:
                self._send(200, show_lookup[name])
                return
            self._send(404, {"error": f"model '{name}' not found"})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def _call(server, method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}",
        data=data,
        headers={"Content-Type": "application/json", "Cache-Control": "no-cache"},
        method=method,
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_catalog_preserves_authentic_local_metadata_and_distinguishes_aliases(monkeypatch):
    initial_tags = [
        {
            "name": "local-fixture:7b",
            "model": "local-fixture:7b",
            "size": 1234,
            "digest": "sha256:deadbeef1234",
            "modified_at": "2026-09-01T12:00:00Z",
            "capabilities": ["completion", "tools"],
            "details": {"parameter_size": "7B", "quantization_level": "Q8_0"},
        },
        {
            "name": "partial-local:1b",
            "model": "partial-local:1b",
            "details": {"family": "qwen2"},
        },
        {
            "name": "d1:3b",
            "model": "d1:3b",
            "size": 2048,
            "digest": "sha256:d1feed",
        },
    ]
    upstream, state = _upstream_server(initial_tags, backend_version="0.18.2")
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: True)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream=f"http://127.0.0.1:{upstream.server_address[1]}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        st_tags, tags_doc = _call(server, "GET", "/api/tags")
        assert st_tags == 200
        by_name = {item["name"]: item for item in tags_doc["models"]}

        local = by_name["local-fixture:7b"]
        assert local["size"] == 1234
        assert local["digest"] == "sha256:deadbeef1234"
        assert local["modified_at"] == "2026-09-01T12:00:00Z"
        assert local["capabilities"] == ["completion", "tools"]
        assert local["details"]["quantization_level"] == "Q8_0"
        assert local["locality"] == "local"
        assert local["resource_kind"] == "model_artifact"
        assert local["metadata_origin"] == "upstream_ollama"

        partial = by_name["partial-local:1b"]
        assert partial["size"] is None
        assert partial["digest"] is None
        assert partial["modified_at"] is None
        assert partial["details"]["quantization_level"] == "unknown"

        alias = by_name["glm-5.3:latest"]
        assert alias["size"] == 0
        assert alias["digest"] is None
        assert alias["modified_at"] is None
        assert alias["locality"] == "remote"
        assert alias["resource_kind"] == "model_alias"
        assert alias["metadata_origin"] == "synthetic_alias"
        assert alias["details"]["format"] == "remote"

        st_v1, v1_doc = _call(server, "GET", "/v1/models")
        assert st_v1 == 200
        v1_by_id = {item["id"]: item for item in v1_doc["data"]}
        assert v1_by_id["local-fixture:7b"]["locality"] == "local"
        assert v1_by_id["local-fixture:7b"]["digest"] == "sha256:deadbeef1234"
        assert v1_by_id["glm-5.3"]["resource_kind"] == "model_alias"
        assert v1_by_id["glm-5.3"]["locality"] == "remote"

        # Reflects changed local digest cleanly when upstream artifact updates
        state["tags"][0] = {**initial_tags[0], "digest": "sha256:updated999", "size": 5678}
        _, updated_tags = _call(server, "GET", "/api/tags")
        updated = {item["name"]: item for item in updated_tags["models"]}["local-fixture:7b"]
        assert updated["digest"] == "sha256:updated999" and updated["size"] == 5678

        # /api/version & /v1/ai/capabilities expose distinct proxy_version, backend_version, and native_d1_available
        st_ver, ver_doc = _call(server, "GET", "/api/version")
        assert st_ver == 200
        assert ver_doc["backend_version"] == "0.18.2"
        assert ver_doc["proxy_version"]
        assert ver_doc["native_d1_available"] is True

        st_cap, cap_doc = _call(server, "GET", "/v1/ai/capabilities")
        assert st_cap == 200
        assert cap_doc["backend_version"] == "0.18.2"
        assert cap_doc["native_d1_available"] is True
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


def test_api_show_rejects_missing_models_with_404_and_separates_remote_format(monkeypatch):
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **k: False)
    server = make_proxy_server("127.0.0.1", 0, ollama_upstream="http://127.0.0.1:1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        st_missing, missing_body = _call(server, "POST", "/api/show", {"name": "nonexistent-model:99b"})
        assert st_missing == 404
        assert missing_body["error"]["code"] == "MODEL_NOT_FOUND"

        st_bad, bad_body = _call(server, "POST", "/api/show", {"name": ""})
        assert st_bad == 400
        assert bad_body["error"]["code"] == "INVALID_REQUEST"

        st_alias, alias_body = _call(server, "POST", "/api/show", {"name": "glm-5.3"})
        assert st_alias == 200
        assert alias_body["resource_kind"] == "model_alias"
        assert alias_body["locality"] == "remote"
        assert alias_body["details"]["format"] == "remote"
        assert alias_body["details"]["quantization_level"] == "remote"

        st_ver, ver_doc = _call(server, "GET", "/api/version")
        assert st_ver == 200
        assert ver_doc["backend_version"] is None
        assert ver_doc["native_d1_available"] is False
        assert ver_doc["version"] == ver_doc["proxy_version"]
    finally:
        server.shutdown()
        server.server_close()
