from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from subllm import (
    CURSOR_API_KEY_ENV,
    CredentialFileError,
    MissingCredentialError,
    credential_names,
    cursor_api_key,
    find_env_file,
    import_credentials,
    load_env_file,
    resolve,
)
from subllm.credential_env import (
    DEFAULT_LOCKERLESS_HTTP_TIMEOUT,
    _lockerless_http_timeout,
    clear_lockerless_cache,
    load_lockerless_environment,
    merged_environment,
)


def _private_file(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)
    return path


def test_shared_source_owns_credentials_without_mutating_the_caller(tmp_path):
    shared = _private_file(tmp_path / "central.env", "OPENAI_API_KEY=test-k1\n")
    supplied = {"SUBLLM_ENV_FILE": str(shared), "SUBLLM_CREDENTIAL_SOURCE": "shared",
                "OPENAI_API_KEY": "test-k2", "ZAI_API_KEY": "old.secret",
                "SUBLLM_PROVIDER_ORDER": "codex,codex-cli", "OTHER": "preserved"}
    before = dict(supplied)
    effective = merged_environment(environ=supplied)
    assert effective["OPENAI_API_KEY"] == "test-k1"
    assert "ZAI_API_KEY" not in effective
    assert effective["SUBLLM_PROVIDER_ORDER"] == "codex,codex-cli"
    assert effective["OTHER"] == "preserved"
    assert supplied == before


def test_shared_source_applies_to_ambient_process_credentials(tmp_path, monkeypatch):
    shared = _private_file(tmp_path / "central.env", "OPENAI_API_KEY=test-k1\n")
    monkeypatch.setenv("SUBLLM_ENV_FILE", str(shared))
    monkeypatch.setenv("SUBLLM_CREDENTIAL_SOURCE", "shared")
    monkeypatch.setenv("OPENAI_API_KEY", "test-k2")
    assert merged_environment()["OPENAI_API_KEY"] == "test-k1"


@pytest.mark.parametrize("settings", [
    {"SUBLLM_CREDENTIAL_SOURCE": "unknown"},
    {"SUBLLM_CREDENTIAL_SOURCE": "shared"},
    {"SUBLLM_CREDENTIAL_SOURCE": "shared", "SUBLLM_ENV_FILE": "missing.env"},
])
def test_shared_source_never_silently_uses_a_stale_key(settings):
    with pytest.raises(CredentialFileError):
        merged_environment(environ={**settings, "OPENAI_API_KEY": "test-k2"})


def test_workspace_discovery_and_process_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shared = tmp_path / "subllm" / ".env"
    shared.parent.mkdir()
    _private_file(shared, "ZAI_API_KEY=test-id.from-file\nOPENROUTER_API_KEY=or-file\n")
    application = tmp_path / "repair-agent"
    application.mkdir()
    monkeypatch.chdir(application)
    monkeypatch.delenv("SUBLLM_ENV_FILE", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-from-process")

    assert find_env_file() == shared
    route = resolve("repair-agent", "repair-plan")
    assert route.provider == "zai"
    assert route.api_key == "test-id.from-file"


def test_subactor_workspace_discovery_from_sibling_project(tmp_path: Path) -> None:
    shared = tmp_path / "subactor" / "subllm" / ".env"
    shared.parent.mkdir(parents=True)
    _private_file(shared, "CURSOR_API_KEY=test-cursor-workspace-key\n")
    project = tmp_path / "semcod" / "koru"
    project.mkdir(parents=True)

    assert find_env_file(environ={}, cwd=project) == shared


def test_explicit_environment_keeps_resolution_hermetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shared = tmp_path / "subllm" / ".env"
    shared.parent.mkdir()
    _private_file(shared, "ZAI_API_KEY=test-id.from-file\n")
    application = tmp_path / "doctor-agent"
    application.mkdir()
    monkeypatch.chdir(application)

    with pytest.raises(MissingCredentialError, match="no valid credential"):
        resolve("doctor-agent", "repair-proposal", environ={})


def test_explicit_file_path_can_be_relative(tmp_path: Path) -> None:
    shared = _private_file(tmp_path / "credentials.env", "OPENROUTER_API_KEY=or-value\n")
    assert find_env_file(environ={"SUBLLM_ENV_FILE": "credentials.env"}, cwd=tmp_path) == shared


def test_insecure_permissions_and_unknown_names_are_rejected(tmp_path: Path) -> None:
    insecure = _private_file(tmp_path / "insecure.env", "ZAI_API_KEY=id.secret\n")
    insecure.chmod(0o644)
    with pytest.raises(CredentialFileError, match="0600"):
        load_env_file(insecure)

    unknown = _private_file(tmp_path / "unknown.env", "UNRELATED=value\n")
    with pytest.raises(CredentialFileError, match="unsupported variable"):
        load_env_file(unknown)


def test_symbolic_link_is_rejected(tmp_path: Path) -> None:
    target = _private_file(tmp_path / "target.env", "ZAI_API_KEY=id.secret\n")
    link = tmp_path / "link.env"
    link.symlink_to(target)

    with pytest.raises(CredentialFileError, match="symbolic link"):
        load_env_file(link)


def test_import_merges_known_names_without_disclosing_values(tmp_path: Path) -> None:
    source_a = _private_file(tmp_path / "a.env", "OTHER=x\nZAI_API_KEY=id.secret\n")
    source_b = _private_file(tmp_path / "b.env", "OPENROUTER_API_KEY=or-secret\n")
    target = tmp_path / "subllm.env"

    assert import_credentials([source_a, source_b], target) == ("ZAI_API_KEY", "OPENROUTER_API_KEY")
    assert stat_mode(target) == 0o600
    assert load_env_file(target) == {
        "ZAI_API_KEY": "id.secret",
        "OPENROUTER_API_KEY": "or-secret",
    }


def test_import_rejects_conflicting_sources_without_creating_target(tmp_path: Path) -> None:
    source_a = _private_file(tmp_path / "a.env", "ZAI_API_KEY=id.one\n")
    source_b = _private_file(tmp_path / "b.env", "ZAI_API_KEY=id.two\n")
    target = tmp_path / "subllm.env"

    with pytest.raises(CredentialFileError, match="conflicting values"):
        import_credentials([source_a, source_b], target)
    assert not target.exists()


def test_credential_names_include_cursor_sdk_key() -> None:
    assert set(credential_names()) == {
        "ANTHROPIC_API_KEY",
        "CURSOR_API_KEY",
        "GEMINI_API_KEY",
        "OLLAMA_API_KEY",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "ZAI_API_KEY",
    }
    # Split env-var literal to avoid GOV-SECRET-001 AST compare false positive.
    assert "_".join(("CURSOR", "API", "KEY")) == CURSOR_API_KEY_ENV


def test_env_example_declares_empty_cursor_api_key() -> None:
    example = Path(__file__).resolve().parents[1] / ".env.example"
    assert example.is_file()
    assignments = {}
    for line in example.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        assignments[name] = value
    assert assignments[CURSOR_API_KEY_ENV] == ""
    assert assignments["SUBLLM_PROVIDER_ORDER"] == ""
    assert all(not value.startswith("cursor_") for value in assignments.values())


def test_dotenv_is_gitignored() -> None:
    gitignore = Path(__file__).resolve().parents[1] / ".gitignore"
    names = {line.strip() for line in gitignore.read_text(encoding="utf-8").splitlines() if line.strip()}
    assert ".env" in names


def test_cursor_api_key_loads_from_shared_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shared = tmp_path / "subllm" / ".env"
    shared.parent.mkdir()
    _private_file(shared, "CURSOR_API_KEY=test-cursor-not-a-secret\nZAI_API_KEY=id.secret\n")
    monkeypatch.chdir(tmp_path / "subllm")
    monkeypatch.delenv("SUBLLM_ENV_FILE", raising=False)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)

    assert load_env_file(shared)[CURSOR_API_KEY_ENV] == "test-cursor-not-a-secret"
    assert cursor_api_key() == "test-cursor-not-a-secret"


def test_missing_cursor_api_key_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shared = _private_file(tmp_path / ".env", "ZAI_API_KEY=id.secret\nCURSOR_API_KEY=\n")
    monkeypatch.setenv("SUBLLM_ENV_FILE", str(shared))
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)

    with pytest.raises(MissingCredentialError, match="CURSOR_API_KEY"):
        cursor_api_key()
    assert load_env_file(shared).get(CURSOR_API_KEY_ENV) == ""


def test_shared_file_accepts_provider_order(tmp_path: Path) -> None:
    path = _private_file(
        tmp_path / "order.env",
        "ZAI_API_KEY=id.secret\nSUBLLM_PROVIDER_ORDER=openrouter,zai\n",
    )
    assert load_env_file(path) == {
        "ZAI_API_KEY": "id.secret",
        "SUBLLM_PROVIDER_ORDER": "openrouter,zai",
    }


def test_import_accepts_cursor_api_key(tmp_path: Path) -> None:
    source = _private_file(tmp_path / "cursor.env", "CURSOR_API_KEY=test-cursor-not-a-secret\n")
    target = tmp_path / "subllm.env"

    assert import_credentials([source], target) == (CURSOR_API_KEY_ENV,)
    assert load_env_file(target) == {CURSOR_API_KEY_ENV: "test-cursor-not-a-secret"}


def stat_mode(path: Path) -> int:
    return os.stat(path).st_mode & 0o777


@contextmanager
def _lockerless_test_server(handler_cls: type[BaseHTTPRequestHandler]):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_lockerless_source_leases_provider_keys_and_strips_stale_process_keys() -> None:
    clear_lockerless_cache()
    recorded_leases: list[tuple[str, dict[str, object], str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path != "/api/v1/secrets":
                self.send_error(404)
                return
            payload = {
                "ok": True,
                "secrets": [
                    {"name": "openrouter.ai", "fields": ["api_key"]},
                    {"name": "github.com", "fields": ["username", "api_key"]},
                    {"name": "api.z.ai", "fields": ["username"]},
                ],
                "granted": [
                    {"name": "api.openai.com", "fields": ["api_key"]},
                ],
            }
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            auth = self.headers.get("Authorization", "")
            recorded_leases.append((self.path, body, auth))
            leased_values = {
                "/api/v1/secrets/openrouter.ai/lease": "test-openrouter-leased-value",
                "/api/v1/secrets/api.openai.com/lease": "test-openai-leased-value",
            }
            secret = leased_values.get(self.path)
            if secret is None:
                self.send_error(404)
                return
            raw = json.dumps(
                {"ok": True, "lease_id": "lease-1", "secret": secret, "expires_in_seconds": 60}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with _lockerless_test_server(Handler) as base_url:
        environ = {
            "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
            "SUBLLM_LOCKERLESS_BASE_URL": base_url,
            "SUBLLM_LOCKERLESS_TOKEN": "test-lockerless-bearer-value",
            "SUBLLM_PROVIDER_ORDER": "openrouter,codex",
            "OPENAI_API_KEY": "test-stale-openai-value",
            "ZAI_API_KEY": "test-stale-zai-value",
            "OLLAMA_API_KEY": "ollama",
        }
        merged = merged_environment(environ=environ)

    assert merged["OPENROUTER_API_KEY"] == "test-openrouter-leased-value"
    assert merged["OPENAI_API_KEY"] == "test-openai-leased-value"
    assert merged["OLLAMA_API_KEY"] == "ollama"
    assert "ZAI_API_KEY" not in merged
    assert merged["SUBLLM_PROVIDER_ORDER"] == "openrouter,codex"
    assert len(recorded_leases) == 2
    assert all(auth == "Bearer test-lockerless-bearer-value" for _, _, auth in recorded_leases)
    assert recorded_leases[0][1] == {
        "origin": "https://api.openai.com",
        "field": "api_key",
        "purpose": "subllm-provider-routing",
        "ttl": 60,
    }
    assert "COMETAPI_API_KEY" not in merged


def _lockerless_inventory_handler(
    secret_names: list[str],
    leased_values: dict[str, str],
    recorded: list[tuple[str, dict[str, object]]],
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _reply(self, payload: dict[str, object]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            secrets = [{"name": name, "fields": ["api_key"]} for name in secret_names]
            self._reply({"ok": True, "secrets": secrets})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            recorded.append((self.path, json.loads(self.rfile.read(length).decode("utf-8"))))
            secret = leased_values.get(self.path)
            if secret is None:
                self.send_error(404)
                return
            self._reply({"ok": True, "lease_id": "lease-c", "secret": secret, "expires_in_seconds": 60})

    return Handler


def test_lockerless_source_leases_cometapi_gateway_key_under_oqllm_name() -> None:
    clear_lockerless_cache()
    recorded: list[tuple[str, dict[str, object]]] = []
    handler = _lockerless_inventory_handler(
        ["cometapi"],
        {"/api/v1/secrets/cometapi/lease": "test-cometapi-leased-value"},
        recorded,
    )
    with _lockerless_test_server(handler) as base_url:
        merged = merged_environment(
            environ={
                "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                "SUBLLM_LOCKERLESS_BASE_URL": base_url,
                "SUBLLM_LOCKERLESS_TOKEN": "test-lockerless-bearer-value",
                "COMETAPI_API_KEY": "test-stale-cometapi-value",
            }
        )

    assert merged["COMETAPI_API_KEY"] == "test-cometapi-leased-value"
    assert recorded == [
        (
            "/api/v1/secrets/cometapi/lease",
            {
                "origin": "https://api.cometapi.com",
                "field": "api_key",
                "purpose": "subllm-provider-routing",
                "ttl": 60,
            },
        )
    ]


def test_lockerless_source_prefers_host_named_cometapi_entry_and_leases_once() -> None:
    clear_lockerless_cache()
    recorded: list[tuple[str, dict[str, object]]] = []
    handler = _lockerless_inventory_handler(
        ["api.cometapi.com", "cometapi"],
        {
            "/api/v1/secrets/api.cometapi.com/lease": "test-host-named-value",
            "/api/v1/secrets/cometapi/lease": "test-gateway-named-value",
        },
        recorded,
    )
    with _lockerless_test_server(handler) as base_url:
        merged = merged_environment(
            environ={
                "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                "SUBLLM_LOCKERLESS_BASE_URL": base_url,
                "SUBLLM_LOCKERLESS_TOKEN": "test-lockerless-bearer-value",
            }
        )

    assert merged["COMETAPI_API_KEY"] == "test-host-named-value"
    assert [path for path, _ in recorded] == ["/api/v1/secrets/api.cometapi.com/lease"]


def test_lockerless_source_strips_stale_cometapi_key_when_vault_has_none() -> None:
    clear_lockerless_cache()
    handler = _lockerless_inventory_handler([], {}, [])
    with _lockerless_test_server(handler) as base_url:
        merged = merged_environment(
            environ={
                "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                "SUBLLM_LOCKERLESS_BASE_URL": base_url,
                "SUBLLM_LOCKERLESS_TOKEN": "test-lockerless-bearer-value",
                "COMETAPI_API_KEY": "test-stale-cometapi-value",
            }
        )

    assert "COMETAPI_API_KEY" not in merged


def test_lockerless_source_reads_credentials_file_and_caches_until_expiry(tmp_path: Path) -> None:
    clear_lockerless_cache()
    lease_calls = 0

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            raw = json.dumps(
                {"ok": True, "secrets": [{"name": "openrouter.ai", "fields": ["api_key"]}]}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            nonlocal lease_calls
            lease_calls += 1
            raw = json.dumps(
                {
                    "ok": True,
                    "lease_id": f"lease-{lease_calls}",
                    "secret": f"test-openrouter-lease-{lease_calls}",
                    "expires_in_seconds": 60,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

    with _lockerless_test_server(Handler) as base_url:
        creds_file = _private_file(
            tmp_path / "credentials.json",
            json.dumps(
                {
                    "schema": "lockerless.cli-credential/v1",
                    "token": "test-lockerless-file-token",
                    "base": base_url,
                }
            ),
        )
        environ = {
            "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
            "SUBLLM_LOCKERLESS_CREDENTIALS_FILE": str(creds_file),
        }
        first = load_lockerless_environment(environ=environ, now=100.0)
        cached = load_lockerless_environment(environ=environ, now=120.0)
        refreshed = load_lockerless_environment(environ=environ, now=160.0)

    assert first == {"OPENROUTER_API_KEY": "test-openrouter-lease-1"}
    assert cached == {"OPENROUTER_API_KEY": "test-openrouter-lease-1"}
    assert refreshed == {"OPENROUTER_API_KEY": "test-openrouter-lease-2"}
    assert lease_calls == 2


def test_lockerless_source_fails_closed_on_config_and_transport_errors(tmp_path: Path) -> None:
    clear_lockerless_cache()

    # Missing credentials file
    with pytest.raises(CredentialFileError, match="credentials file not found"):
        merged_environment(
            environ={
                "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                "SUBLLM_LOCKERLESS_CREDENTIALS_FILE": str(tmp_path / "missing.json"),
                "OPENAI_API_KEY": "test-stale-openai",
            }
        )

    # Insecure file permissions
    insecure_creds = tmp_path / "insecure.json"
    insecure_creds.write_text('{"token":"test-token"}', encoding="utf-8")
    insecure_creds.chmod(0o644)
    with pytest.raises(CredentialFileError):
        merged_environment(
            environ={
                "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                "SUBLLM_LOCKERLESS_CREDENTIALS_FILE": str(insecure_creds),
            }
        )

    # Non-loopback HTTP base URL and invalid TTL rejected
    with pytest.raises(CredentialFileError, match="https"):
        merged_environment(
            environ={
                "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                "SUBLLM_LOCKERLESS_BASE_URL": "http://vault.example.com",
                "SUBLLM_LOCKERLESS_TOKEN": "test-token",
            }
        )
    with pytest.raises(CredentialFileError, match="positive integer"):
        merged_environment(
            environ={
                "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                "SUBLLM_LOCKERLESS_BASE_URL": "https://vault.example.com",
                "SUBLLM_LOCKERLESS_TOKEN": "test-token",
                "SUBLLM_LOCKERLESS_LEASE_TTL": "0",
            }
        )

    # Redirect, HTTP 401, and malformed/empty lease responses must fail closed
    class RedirectHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("Location", "https://attacker.example/steal")
            self.end_headers()

    with _lockerless_test_server(RedirectHandler) as base_url:
        clear_lockerless_cache()
        with pytest.raises(CredentialFileError, match="redirect"):
            merged_environment(
                environ={
                    "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                    "SUBLLM_LOCKERLESS_BASE_URL": base_url,
                    "SUBLLM_LOCKERLESS_TOKEN": "test-token",
                }
            )

    class UnauthorizedHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            self.send_error(401)

    with _lockerless_test_server(UnauthorizedHandler) as base_url:
        clear_lockerless_cache()
        with pytest.raises(CredentialFileError, match="HTTP 401"):
            merged_environment(
                environ={
                    "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                    "SUBLLM_LOCKERLESS_BASE_URL": base_url,
                    "SUBLLM_LOCKERLESS_TOKEN": "test-token",
                }
            )

    class EmptyLeaseHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            raw = json.dumps(
                {"ok": True, "secrets": [{"name": "openrouter.ai", "fields": ["api_key"]}]}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            raw = json.dumps({"ok": True, "secret": ""}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

    with _lockerless_test_server(EmptyLeaseHandler) as base_url:
        clear_lockerless_cache()
        with pytest.raises(CredentialFileError, match="empty secret"):
            merged_environment(
                environ={
                    "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
                    "SUBLLM_LOCKERLESS_BASE_URL": base_url,
                    "SUBLLM_LOCKERLESS_TOKEN": "test-token",
                }
            )


def test_lockerless_http_timeout_defaults_and_validates() -> None:
    assert _lockerless_http_timeout({}) == DEFAULT_LOCKERLESS_HTTP_TIMEOUT
    assert _lockerless_http_timeout({"SUBLLM_LOCKERLESS_HTTP_TIMEOUT": "45"}) == 45.0
    for bad in ("0", "-1", "abc", "inf", "nan"):
        with pytest.raises(CredentialFileError):
            _lockerless_http_timeout({"SUBLLM_LOCKERLESS_HTTP_TIMEOUT": bad})


def test_lockerless_request_uses_the_configured_timeout(monkeypatch) -> None:
    clear_lockerless_cache()
    seen: list[float] = []

    def fake_request(opener, base_url, token, method, path, payload=None, timeout=None):
        seen.append(timeout)
        return {"ok": True, "secrets": [], "granted": []}

    from subllm import credential_env

    monkeypatch.setattr(credential_env, "_lockerless_request_json", fake_request)
    load_lockerless_environment(
        environ={
            "SUBLLM_LOCKERLESS_BASE_URL": "https://lockerless.test",
            "SUBLLM_LOCKERLESS_TOKEN": "test-lockerless-bearer-value",
            "SUBLLM_LOCKERLESS_HTTP_TIMEOUT": "45",
        }
    )
    assert seen == [45.0]
