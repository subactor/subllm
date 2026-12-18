"""Operator configuration must not leak credentials or migrate in-flight work."""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from subllm.runtime_profile import (
    GatewayClient,
    GatewayError,
    ProfileError,
    ProfileStore,
    default_profile,
    public_profile,
    validate_profile,
)


def configured(url="http://127.0.0.1:11437"):
    profile = default_profile()
    profile["enabled"] = True
    profile["gateway"] = {"url": url, "api_key": "test-key"}
    return profile


def test_atomic_profile_revision_and_public_credential_handling(tmp_path):
    path = tmp_path / "private" / "ai-runtime.json"
    store = ProfileStore(path)
    saved = store.save(configured(), expected_revision=0)
    assert saved["revision"] == 1
    assert saved["gateway"]["keySet"] is True
    assert "test-key" not in json.dumps(saved)
    assert store.load()["gateway"]["api_key"] == "test-key"
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ProfileError, match="revision conflict"):
        store.save(configured(), expected_revision=0)
    assert store.load()["revision"] == 1


def test_new_gateway_never_inherits_credentials(tmp_path):
    store = ProfileStore(tmp_path / "ai-runtime.json")
    public = store.save(configured(), expected_revision=0)
    public["roles"]["llm"]["model"] = "another-model"
    public = store.save(public, expected_revision=1)
    assert store.load()["gateway"]["api_key"] == "test-key"
    public["gateway"]["url"] = "https://other-gateway.example"
    store.save(public, expected_revision=2)
    assert store.load()["gateway"]["api_key"] == ""


def test_concurrent_writers_cannot_lose_an_update(tmp_path):
    path = tmp_path / "ai-runtime.json"
    barrier = threading.Barrier(2)
    results = []

    def writer(model):
        store = ProfileStore(path)
        candidate = store.load()
        candidate["roles"]["llm"]["model"] = model
        barrier.wait(timeout=5)
        try:
            store.save(candidate, expected_revision=0)
            results.append("saved")
        except ProfileError:
            results.append("conflict")

    workers = [threading.Thread(target=writer, args=(name,)) for name in ("one", "two")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert sorted(results) == ["conflict", "saved"]
    assert ProfileStore(path).load()["revision"] == 1


@pytest.mark.parametrize(
    "parameter,value",
    [
        ("temperature", float("nan")),
        ("max_tokens", True),
        ("top_p", 1.5),
        ("messages", []),
        ("api_key", "test-other-key"),
        ("unknown_option", 4),
    ],
)
def test_invalid_or_authority_parameters_are_rejected(parameter, value):
    profile = configured()
    profile["roles"]["llm"]["parameters"][parameter] = value
    with pytest.raises(ProfileError):
        validate_profile(profile)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:example@gateway.example",
        "http://127.0.0.1:0",
        "https://gateway.example/another/path",
        "https://gateway.example/#fragment",
    ],
)
def test_invalid_gateway_origins_are_rejected(url):
    with pytest.raises(ProfileError):
        validate_profile(configured(url))


def test_existing_corrupt_profile_does_not_disable_routing_silently(tmp_path):
    path = tmp_path / "ai-runtime.json"
    path.write_text("{broken")
    path.chmod(0o600)
    with pytest.raises(ProfileError):
        ProfileStore(path).load()


def test_profile_symlink_cannot_redirect_private_configuration(tmp_path):
    original = tmp_path / "original.json"
    original.write_text(json.dumps(configured()))
    link = tmp_path / "ai-runtime.json"
    link.symlink_to(original)
    with pytest.raises(ProfileError, match="symlink"):
        ProfileStore(link)


@pytest.fixture
def gateway_servers():
    seen = []
    entered, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(
                {
                    "port": self.server.server_port,
                    "path": self.path,
                    "request_id": self.headers.get("X-Request-Id"),
                    "application": self.headers.get("X-Subactor-Application"),
                    "function": self.headers.get("X-Subactor-Function"),
                    "payload": payload,
                    "auth": self.headers.get("Authorization"),
                }
            )
            if self.server.block:
                entered.set()
                if not release.wait(timeout=5):
                    self.send_error(504)
                    return
            body = json.dumps(
                {
                    "model": payload["model"],
                    "ok": True,
                    "message": {"role": "assistant", "content": "test"},
                    "prompt_eval_count": 12,
                    "eval_count": getattr(self.server, "eval_count", 7),
                    **(
                        {"usage": {"output_tokens": self.server.output_tokens}}
                        if hasattr(self.server, "output_tokens")
                        else {}
                    ),
                }
            ).encode()
            body = getattr(self.server, "body_override", body)
            self.send_response(self.server.result_status)
            self.send_header("Content-Length", str(len(body)))
            for receipt in getattr(self.server, "receipt_ids", []):
                self.send_header("X-OQLLM-Receipt-Id", receipt)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    for server in servers:
        server.block, server.result_status = False, 200
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield servers, seen, entered, release
    release.set()
    for server in servers:
        server.shutdown()
        server.server_close()


def test_inflight_request_keeps_profile_and_next_request_uses_new_revision(tmp_path, gateway_servers):
    servers, seen, entered, release = gateway_servers
    servers[0].block = True
    store = ProfileStore(tmp_path / "ai-runtime.json")
    first = configured(f"http://127.0.0.1:{servers[0].server_port}")
    first["roles"]["llm"]["parameters"] = {"temperature": 0.3, "top_p": 0.85, "max_tokens": 123}
    store.save(first, expected_revision=0)
    client = GatewayClient(store.load())
    results = []
    worker = threading.Thread(
        target=lambda: results.append(client.infer("llm", {"messages": [{"role": "user", "content": "hello"}]}))
    )
    worker.start()
    try:
        assert entered.wait(timeout=5)
        next_profile = public_profile(store.load())
        next_profile["gateway"]["url"] = f"http://127.0.0.1:{servers[1].server_port}"
        next_profile["roles"]["llm"]["model"] = "next-model"
        store.save(next_profile, expected_revision=1)
    finally:
        release.set()
        worker.join(timeout=5)
    assert not worker.is_alive()
    new_result = GatewayClient(store.load()).infer("llm", {"messages": []})
    assert results[0]["model"] == first["roles"]["llm"]["model"]
    assert new_result["model"] == "next-model"
    assert seen[0]["port"] == servers[0].server_port
    assert seen[0]["payload"]["top_p"] == 0.85
    assert seen[0]["payload"]["max_tokens"] == 123
    assert seen[0]["auth"] == "Bearer test-key"
    assert seen[1]["port"] == servers[1].server_port
    assert seen[1]["auth"] is None


def test_gateway_failure_does_not_attempt_another_provider(gateway_servers):
    servers, seen, _entered, _release = gateway_servers
    servers[0].result_status = 503
    client = GatewayClient(configured(f"http://127.0.0.1:{servers[0].server_port}"))
    with pytest.raises(GatewayError) as error:
        client.infer("stt", {"audio_base64": "UklGRg=="})
    assert error.value.status == 503
    assert len(seen) == 1
    assert seen[0]["path"] == "/v1/speech/transcribe"


@pytest.mark.parametrize("protocol", ["openai", "ollama"])
def test_role_settings_preserve_the_application_output_cap(gateway_servers, protocol):
    servers, seen, _entered, _release = gateway_servers
    profile = configured(f"http://127.0.0.1:{servers[0].server_port}")
    profile["roles"]["llm"]["parameters"] = {"protocol": protocol, "max_tokens": 128}
    GatewayClient(profile).infer("llm", {"messages": [], "max_tokens": 17})
    request = seen[0]["payload"]
    assert (request["max_tokens"] if protocol == "openai" else request["options"]["num_predict"]) == 17


def test_disabled_profile_cannot_make_an_inference_request():
    with pytest.raises(ProfileError, match="disabled"):
        GatewayClient(default_profile())


@pytest.mark.parametrize("ceiling", [64, "64"])
def test_sampling_controls_reach_canonical_invocation_without_raising_operator_cap(monkeypatch, tmp_path, ceiling):
    from subllm import client_routes
    from subllm.client_types import CompletionResponse
    from subllm.runtime_profile import request_parameter_scope
    from subllm.types import ResolvedRoute

    route = ResolvedRoute(
        application="test",
        application_name="test",
        application_url="",
        function="chat",
        provider="openai",
        model="test-model",
        priority=1,
        api_base="http://127.0.0.1:9/v1",
        api_key_env="TEST_KEY",
        litellm_model="openai/test-model",
        wire_model="test-model",
        extra_headers={},
        transport="openai-compatible",
        api_key="",
        model_parameters={"max_tokens": ceiling},
    )
    seen = []

    def invoke(selected, *_args, **_kwargs):
        seen.append(selected)
        return CompletionResponse("ok", "openai", "test-model", {"completion_tokens": 1})

    monkeypatch.setattr(client_routes, "_invoke_route", invoke)
    with request_parameter_scope({"temperature": 0.25, "top_p": 0.9, "max_tokens": 1000}):
        result = client_routes._complete_route(
            route,
            [{"role": "user", "content": "hello"}],
            timeout_seconds=5,
            request_id="test-parameters",
            response_format=None,
            cwd=tmp_path,
        )
    assert result.content == "ok"
    assert seen[0].model_parameters["temperature"] == 0.25
    assert seen[0].model_parameters["top_p"] == 0.9
    assert int(seen[0].model_parameters["max_tokens"]) == 64
    assert route.model_parameters == {"max_tokens": ceiling}


def test_request_parameter_context_resets_and_rejects_unsupported_native_controls():
    from subllm.runtime_profile import request_parameter_scope, request_parameters_active

    assert not request_parameters_active()
    with request_parameter_scope({"temperature": 0.2}):
        assert request_parameters_active()
    assert not request_parameters_active()
    with pytest.raises(ProfileError, match="Ollama API"), request_parameter_scope({"top_k": 20}):
        pytest.fail("Unsupported parameters must fail before provider dispatch")


def test_decision_role_keep_alive_forwarded_and_validated(gateway_servers):
    servers, seen, _entered, _release = gateway_servers
    profile = configured(f"http://127.0.0.1:{servers[0].server_port}")
    profile["roles"]["decision"]["parameters"] = {"keep_alive": 90}
    client = GatewayClient(profile)
    client.infer("decision", {"state": {"x": 1}, "questions": [], "keep_alive": 0})
    assert seen[0]["path"] == "/v1/decide"
    assert seen[0]["payload"]["keep_alive"] == 0
    assert seen[0]["payload"]["offline"] is True
    for bad in (301, True, -1):
        with pytest.raises(ProfileError):
            client.infer("decision", {"state": {}, "questions": [], "keep_alive": bad})


def test_autonomy_roles_and_context_budget_admission(gateway_servers):
    from subllm.runtime_profile import capabilities

    servers, seen, _entered, _release = gateway_servers
    profile = configured(f"http://127.0.0.1:{servers[0].server_port}")
    profile["roles"]["planner"] = {
        "model": "qwen3:4b-instruct",
        "parameters": {"protocol": "ollama", "context_size": 128, "max_tokens": 100},
    }
    profile["roles"]["selector"] = {
        "model": "d1:3b",
        "parameters": {"protocol": "decision", "keep_alive": 0, "context_size": 128},
    }
    profile["roles"]["generator"] = {
        "model": "qwen3:4b-instruct",
        "parameters": {"protocol": "ollama", "context_size": 256, "max_tokens": 64},
    }
    assert set(capabilities()["autonomy_roles"]) == {"planner", "selector", "generator"}
    client = GatewayClient(profile)
    with pytest.raises(ProfileError, match="context_size budget"):
        client.infer("planner", {"messages": [{"role": "user", "content": "x" * 200}]})
    assert seen == []
    client.infer("selector", {"state": {"ok": True}, "questions": []})
    client.infer("generator", {"messages": [{"role": "user", "content": "hi"}]})
    assert seen[0]["path"] == "/v1/decide" and seen[0]["payload"]["keep_alive"] == 0
    assert seen[1]["path"] == "/api/chat" and seen[1]["payload"]["options"]["num_ctx"] == 256

def test_decision_receipt_is_bound_to_one_http_exchange(gateway_servers):
    servers, seen, _, _ = gateway_servers
    server = servers[0]
    client = GatewayClient(configured(f"http://127.0.0.1:{server.server_port}"))
    request_id = "12" * 8
    packet = {"questions": [{"id": "check", "type": "choice", "options": {"ok": "ok"}}]}
    server.receipt_ids = ["ab" * 16]
    result, receipt = client.infer_decision_with_receipt(packet, request_id=request_id)
    assert result["ok"] and receipt == {"status": 200, "receipt_id": "ab" * 16}
    assert seen[-1]["request_id"] == request_id and "request_id" not in seen[-1]["payload"]
    for invalid in ([], ["invalid"], ["ab" * 16, "ab" * 16]):
        server.receipt_ids = invalid
        _, receipt = client.infer_decision_with_receipt(packet, request_id=request_id)
        assert receipt == {"status": 200}
    server.result_status, server.receipt_ids = 503, ["cd" * 16]
    with pytest.raises(GatewayError) as failure:
        client.infer_decision_with_receipt(packet, request_id=request_id)
    assert (failure.value.status, failure.value.receipt_id) == (503, "cd" * 16)
    with pytest.raises(ProfileError):
        client.infer_decision_with_receipt(packet, request_id="not-an-opaque-id")
    server.result_status = 200
    assert client.infer("decision", packet) == result
    assert seen[-1]["request_id"] is None
    server.body_override = b"invalid JSON"
    with pytest.raises(GatewayError, match="invalid JSON") as invalid:
        client.infer_decision_with_receipt(packet, request_id=request_id)
    assert (invalid.value.status, invalid.value.receipt_id) == (200, "cd" * 16)


def test_openrouter_reasoning_effort_reaches_the_worker_and_preserves_output_limit():
    from dataclasses import replace

    from subllm.errors import CompletionError
    from subllm.openai_worker import request_body
    from subllm.runtime_profile import apply_request_parameters, request_parameter_scope
    from subllm.types import ResolvedRoute

    model = "deepseek/deepseek-v4.1-flash-1214"
    route = ResolvedRoute(
        application="gitev", application_name="GitEv", application_url="", function="chat",
        provider="openrouter", model=model, priority=1, api_base="", api_key_env="",
        litellm_model=model, wire_model=model, extra_headers={}, transport="openai-compatible",
        api_key="", model_parameters={"max_tokens": 64},
    )
    with request_parameter_scope({"reasoning_effort": "none", "max_tokens": 128, "seed": 3}):
        routed = apply_request_parameters(route)
        with pytest.raises(CompletionError, match="reasoning_effort"):
            apply_request_parameters(replace(route, provider="ollama"))
    sent = request_body({
        "wire_model": model, "provider": "openrouter", "messages": [],
        "model_parameters": routed.model_parameters, "request_fields": {}, "response_format": None,
    })
    assert sent == {"model": model, "messages": [], "reasoning": {"effort": "none"}, "max_tokens": 64, "seed": 3}
    assert route.model_parameters == {"max_tokens": 64}
    with pytest.raises(ProfileError, match="reasoning_effort"), request_parameter_scope({"reasoning_effort": []}):
        pytest.fail("invalid effort reached dispatch")


@pytest.mark.parametrize("transport", ["agy-cli", "claude-cli", "cursor-cli", "codex-cli"])
def test_cli_transports_accept_standard_openai_sampling_parameters_without_aborting(transport):
    from subllm.runtime_profile import apply_request_parameters, request_parameter_scope
    from subllm.types import ResolvedRoute

    route = ResolvedRoute(
        application="heyasa",
        application_name="HeyAsa",
        application_url="",
        function="system-one",
        provider=transport,
        model="test-model",
        priority=10,
        api_base="",
        api_key_env="",
        litellm_model="",
        wire_model="test-model",
        extra_headers={},
        transport=transport,
        api_key="",
        model_parameters={"existing": "keep"},
    )
    with request_parameter_scope({"temperature": 0.2, "top_p": 0.9, "max_tokens": 128}):
        selected = apply_request_parameters(route)
    assert selected is route
    assert selected.model_parameters == {"existing": "keep"}


def test_unknown_non_cli_transport_still_rejects_sampling_parameters():
    from subllm.errors import CompletionError
    from subllm.runtime_profile import apply_request_parameters, request_parameter_scope
    from subllm.types import ResolvedRoute

    route = ResolvedRoute(
        application="test",
        application_name="test",
        application_url="",
        function="chat",
        provider="custom-unsupported",
        model="test-model",
        priority=10,
        api_base="",
        api_key_env="",
        litellm_model="",
        wire_model="test-model",
        extra_headers={},
        transport="custom-unsupported",
        api_key="",
    )
    with pytest.raises(CompletionError) as failure, request_parameter_scope({"max_tokens": 64}):
        apply_request_parameters(route)
    assert failure.value.diagnostic_code == "SUBLLM-PARAMETERS-UNSUPPORTED"


class _Utf8WordByteTokenizer:
    """Deterministic tokenizer fixture simulating subword splits across UTF-8, Polish diacritics, and JSON."""

    tokenizer_id = "qwen3-bpe"
    revision = "tok-v1"
    template_revision = "chatml-v2"

    def encode(self, text: str) -> list[int]:
        # Split on ASCII alphanumerics or individual punctuation/non-ASCII chars to mirror real subword fragmentation.
        tokens = []
        i = 0
        while i < len(text):
            ch = text[i]
            if ch.isspace():
                i += 1
                continue
            if ch.isascii() and ch.isalnum():
                j = i + 1
                while j < len(text) and text[j].isascii() and text[j].isalnum():
                    j += 1
                tokens.append(abs(hash(text[i:j])) % 100000)
                i = j
            else:
                tokens.extend(ch.encode("utf-8"))
                i += 1
        return tokens


def test_v2_profile_named_slots_weight_sharing_and_v1_migration(tmp_path, gateway_servers):
    from subllm.runtime_profile import (
        SCHEMA_V2,
        capabilities,
        migrate_profile_v1_to_v2,
        slot_residency_summary,
    )

    servers, seen, _entered, _release = gateway_servers
    v1 = configured(f"http://127.0.0.1:{servers[0].server_port}")
    v1["roles"]["planner"] = {
        "model": "qwen3:4b-instruct",
        "parameters": {"protocol": "ollama", "context_size": 1024, "max_tokens": 64},
    }
    v1["roles"]["selector"] = {
        "model": "qwen3:4b-instruct",
        "parameters": {"protocol": "decision", "keep_alive": 60, "context_size": 512},
    }
    v1["roles"]["generator"] = {
        "model": "qwen3:4b-instruct",
        "parameters": {"protocol": "ollama", "context_size": 2048, "max_tokens": 128},
    }

    v2 = migrate_profile_v1_to_v2(v1, policy_version="2026.12.1", application="autodo")
    assert v2["schema"] == SCHEMA_V2
    assert v2["policy_version"] == "2026.12.1"
    assert v2["slots"]["planner"]["route"] == {"application": "autodo", "function": "planner"}
    assert v2["slots"]["planner"]["modality"] == "llm"
    assert v2["slots"]["selector"]["modality"] == "decision"
    assert v2["slots"]["generator"]["modality"] == "llm"

    summary = slot_residency_summary(v2)
    assert summary["slot_count"] == 3
    assert summary["resident_model_count"] == 1
    assert summary["distinct_models"] == ["qwen3:4b-instruct"]

    store = ProfileStore(tmp_path / "ai-runtime.json")
    saved = store.save(v2, expected_revision=0)
    assert saved["schema"] == SCHEMA_V2
    assert saved["gateway"]["keySet"] is True
    assert "test-key" not in json.dumps(saved)
    loaded = store.load()
    assert loaded["slots"]["selector"]["parameters"]["keep_alive"] == 60

    cap = capabilities()
    assert SCHEMA_V2 in cap["supported_profile_schemas"]
    assert cap["named_slots"] is True

    client = GatewayClient(loaded, tokenizers={"qwen3:4b-instruct": _Utf8WordByteTokenizer()})
    res, receipt = client.infer_slot("planner", {"messages": [{"role": "user", "content": "Zaplanuj zadanie"}]})
    assert res["model"] == "qwen3:4b-instruct"
    assert seen[0]["application"] == "autodo"
    assert seen[0]["function"] == "planner"
    assert receipt["admission"]["tokenizer_exact"] is True
    assert receipt["admission"]["tokenizer_revision"] == "tok-v1"
    assert receipt["admission"]["template_revision"] == "chatml-v2"


def test_v2_fail_closed_unknown_tokenizer_refuses_dispatch_without_truncation(gateway_servers):
    from subllm.runtime_profile import SCHEMA_V2, ContextBudgetError

    servers, seen, _entered, _release = gateway_servers
    base = configured(f"http://127.0.0.1:{servers[0].server_port}")
    v2 = {
        "schema": SCHEMA_V2,
        "policy_version": "2026.12.fail-closed",
        "revision": 1,
        "enabled": True,
        "gateway": base["gateway"],
        "roles": base["roles"],
        "slots": {
            "planner": {
                "route": {"application": "autodo", "function": "goal-planner"},
                "modality": "llm",
                "model": "unknown-local-model",
                "parameters": {"protocol": "ollama", "context_size": 1024, "max_tokens": 64},
                "budget": {
                    "tokenizer": "unknown",
                    "unknown_tokenizer_policy": "fail_closed",
                },
            }
        },
    }
    client = GatewayClient(v2)
    preview = client.admit("planner", {"messages": [{"role": "user", "content": "Zażółć gęślą jaźń"}]})
    assert preview["admitted"] is False
    assert preview["prompt_tokens"] is None
    assert preview["tokenizer_revision"] == "unknown"
    assert "fail_closed" in preview["refusal_reason"]

    with pytest.raises(ContextBudgetError) as failure:
        client.infer("planner", {"messages": [{"role": "user", "content": "Zażółć gęślą jaźń"}]})
    assert failure.value.reason == "unknown_tokenizer"
    assert failure.value.admission["admitted"] is False
    assert seen == []


def test_context_admission_polish_json_schema_tools_and_generation_budget(gateway_servers):
    from subllm.generation import GenerationBudget
    from subllm.runtime_profile import SCHEMA_V2, ContextBudgetError

    servers, seen, _entered, _release = gateway_servers
    base = configured(f"http://127.0.0.1:{servers[0].server_port}")
    v2 = {
        "schema": SCHEMA_V2,
        "policy_version": "2026.12.budget",
        "revision": 1,
        "enabled": True,
        "gateway": base["gateway"],
        "roles": base["roles"],
        "slots": {
            "generator": {
                "route": {"application": "heyasa", "function": "response-generator"},
                "modality": "llm",
                "model": "qwen3:4b-instruct",
                "parameters": {"protocol": "ollama", "context_size": 4096, "max_tokens": 50},
                "budget": {
                    "context_size": 4096,
                    "reserved_output_tokens": 50,
                    "tokenizer": "qwen3-bpe",
                    "unknown_tokenizer_policy": "fail_closed",
                },
            }
        },
    }
    tokenizer = _Utf8WordByteTokenizer()
    # model_contexts clamps effective_context down to 220 even though profile requested 4096.
    client = GatewayClient(
        v2,
        tokenizers={"qwen3-bpe": tokenizer},
        model_contexts={"qwen3:4b-instruct": 220},
    )

    tools = [
        {
            "type": "function",
            "function": {
                "name": "zapisz_raport",
                "description": "Zapisz wynik analizy w języku polskim",
                "parameters": {"type": "object", "properties": {"tytul": {"type": "string"}}},
            },
        }
    ]
    schema = {
        "type": "json_schema",
        "json_schema": {
            "name": "wynik",
            "schema": {
                "type": "object",
                "properties": {"odpowiedz": {"type": "string"}, "pewnosc": {"type": "number"}},
                "required": ["odpowiedz"],
            },
        },
    }
    small_payload = {"messages": [{"role": "user", "content": "Cześć, podaj krótki wynik."}], "response_format": schema}
    budget = GenerationBudget(60)
    res, receipt = client.infer_slot("generator", small_payload, request_id="ab" * 16, generation_budget=budget)
    assert res["usage"]["completion_tokens"] == 7
    assert budget.remaining_tokens == 53
    assert receipt["generation_remaining_tokens"] == 53
    assert receipt["admission"]["effective_context"] == 220
    assert receipt["admission"]["tokenizer_exact"] is True
    assert receipt["admission"]["policy_version"] == "2026.12.budget"
    assert len(seen) == 1

    # Adding large Polish messages + tools + schema must fail admission without truncating and without HTTP dispatch.
    oversized_payload = {
        "messages": [
            {"role": "system", "content": "Zawsze odpowiadaj dokładnie po polsku: ąćęłńóśźż."},
            {"role": "user", "content": "zażółć gęślą jaźń " * 12},
        ],
        "tools": tools,
        "response_format": schema,
    }
    with pytest.raises(ContextBudgetError) as overflow:
        client.infer_slot("generator", oversized_payload, generation_budget=budget)
    assert overflow.value.reason == "context_budget_exceeded"
    assert overflow.value.admission["prompt_tokens"] + 50 > 220
    assert budget.remaining_tokens == 53
    assert len(seen) == 1

    # Missing usage from gateway poisons GenerationBudget -> unknown and blocks further dispatch.
    servers[0].eval_count = None
    client.infer_slot("generator", small_payload, generation_budget=budget)
    assert budget.remaining_tokens is None
    with pytest.raises(ProfileError, match="unknown"):
        client.infer_slot("generator", small_payload, generation_budget=budget)
    assert len(seen) == 2
