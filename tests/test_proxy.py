from __future__ import annotations

import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

import subllm.proxy as proxy
from subllm import CompletionResponse, make_proxy_server


@pytest.fixture
def proxy_server(monkeypatch):
    """Start proxy server on ephemeral port."""
    server = make_proxy_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    try:
        yield base_url, server
    finally:
        server.shutdown()
        server.server_close()


def _request(method: str, url: str, payload: dict | None = None, headers: dict | None = None,
             *, timeout_seconds: float = 30) -> tuple[int, dict, dict]:
    """Bound client transport waiting separately from the application's payload timeout."""
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload).encode() if payload is not None else None
    req = Request(url, data=data, headers=req_headers, method=method)
    try:
        with urlopen(req, timeout=timeout_seconds) as resp:
            body = resp.read().decode()
            resp_headers = dict(resp.headers)
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = {"raw": body}
            return resp.status, parsed, resp_headers
    except HTTPError as exc:
        body = exc.read().decode()
        resp_headers = dict(exc.headers)
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body}
        return exc.code, parsed, resp_headers


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/api/chat", "/api/generate"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("descriptor", [{}, {"schema": {"type": "invalid"}},
                                       {"schema": {"$ref": "https://private.invalid/schema"}}])
def test_bad_contract_is_client_error_before_provider_or_passthrough(
    proxy_server, monkeypatch, path, stream, descriptor,
):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid contract invoked generation or raw upstream")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", forbidden)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_forward_upstream", forbidden)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a: True)
    status, body, _ = _request("POST", proxy_server[0] + path, {
        "model": "unregistered-local:1b", "messages": [{"role": "user", "content": "fixture"}],
        "prompt": "fixture", "stream": stream,
        "response_format": {"type": "json_schema", "json_schema": descriptor},
    })
    assert status == 400 and body["error"]["code"] == "INVALID_REQUEST"
    assert "private" not in body["error"]["message"]


def test_runtime_validator_failure_remains_server_error_without_upstream(proxy_server, monkeypatch):
    from subllm.errors import QUALITY_VALIDATOR_ERROR_CODE, CompletionError

    def unavailable(*args):
        raise CompletionError("response schema validator is unavailable", diagnostic_code=QUALITY_VALIDATOR_ERROR_CODE)

    def forbidden(*args, **kwargs):
        pytest.fail("backend validation failure invoked generation or raw upstream")

    monkeypatch.setattr(proxy, "declared_schema_gate", unavailable)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", forbidden)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_forward_upstream", forbidden)
    status, body, _ = _request("POST", proxy_server[0] + "/v1/chat/completions", {
        "model": "glm-5.3", "messages": [{"role": "user", "content": "fixture"}],
        "response_format": {"type": "json_schema", "json_schema": {"schema": {}}},
    })
    assert status == 500 and body["error"]["code"] == "COMPLETION_FAILED"


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/api/chat", "/api/generate"])
def test_server_predicate_failure_does_not_bypass_acceptance_via_upstream(proxy_server, monkeypatch, path):
    from subllm.errors import QUALITY_VALIDATOR_ERROR_CODE, CompletionError

    def broken(*args):
        raise CompletionError("task quality validator failed", diagnostic_code=QUALITY_VALIDATOR_ERROR_CODE)

    def forbidden(*args, **kwargs):
        pytest.fail("broken acceptance predicate fell through to raw upstream")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", broken)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_forward_upstream", forbidden)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a: True)
    status, body, _ = _request("POST", proxy_server[0] + path, {
        "model": "glm-5.3", "messages": [{"role": "user", "content": "fixture"}],
        "prompt": "fixture",
    })
    assert status == 500 and body["error"]["code"] == "COMPLETION_FAILED"


def test_proxy_health_and_cors(proxy_server):
    base_url, _ = proxy_server
    status, body, headers = _request("GET", f"{base_url}/health")
    assert status == 200
    assert body["status"] == "ok"
    assert body["service"] == "subllm-proxy"
    try:
        expected_version = proxy.metadata.version("subactor-subllm")
    except proxy.metadata.PackageNotFoundError:
        expected_version = "unknown"
    assert body["version"] == expected_version
    lowered = {k.lower(): v for k, v in headers.items()}
    assert "access-control-allow-origin" not in lowered  # no wildcard; non-browser clients need no CORS
    assert lowered["vary"] == "Origin"
    status, _, headers = _request("GET", f"{base_url}/health", headers={"Origin": "http://localhost:8800"})
    assert status == 200 and dict(headers)["Access-Control-Allow-Origin"] == "http://localhost:8800"


def test_proxy_health_uses_unknown_when_distribution_metadata_is_missing(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    def missing_distribution(_name):
        raise proxy.metadata.PackageNotFoundError("subactor-subllm")

    monkeypatch.setattr(proxy.metadata, "version", missing_distribution)
    status, body, _ = _request("GET", f"{base_url}/health")
    assert status == 200
    assert body["version"] == "unknown"


@pytest.mark.parametrize("stream", [False, True])
def test_openai_wire_preserves_cached_input_without_counting_it_twice(proxy_server, monkeypatch, stream):
    response = CompletionResponse("review", "codex-cli", "gpt-5.6-sol",
                                  {"input_tokens": 14945, "cached_input_tokens": 11008, "output_tokens": 177})
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", lambda *a: response)
    status, body, _ = _request("POST", proxy_server[0] + "/v1/chat/completions", {
        "model": "glm-5.3", "messages": [{"role": "user", "content": "review fixture"}],
        "stream": stream, "stream_options": {"include_usage": True},
    })
    assert status == 200
    if stream:
        events = [json.loads(line[6:]) for line in body["raw"].splitlines()
                  if line.startswith("data: ") and line != "data: [DONE]"]
        assert events[-1]["choices"] == []
        body = events[-1]
    assert body["usage"] == {"prompt_tokens": 14945, "completion_tokens": 177, "total_tokens": 15122,
                             "prompt_tokens_details": {"cached_tokens": 11008}}


@pytest.mark.parametrize("cached", [None, 0, -1, True, "11008", 14946])
def test_openai_wire_keeps_unknown_or_invalid_cache_unknown(proxy_server, monkeypatch, cached):
    response = CompletionResponse("ok", "fixture", "fixture",
                                  {"prompt_tokens": 14945, "cached_input_tokens": cached, "completion_tokens": 1})
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", lambda *a: response)
    status, body, _ = _request("POST", proxy_server[0] + "/v1/chat/completions", {
        "model": "glm-5.3", "messages": [{"role": "user", "content": "fixture"}],
    })
    assert status == 200
    if type(cached) is int and cached == 0:
        assert body["usage"]["prompt_tokens_details"] == {"cached_tokens": 0}
    else:
        assert "prompt_tokens_details" not in body["usage"]


def test_proxy_options_cors(proxy_server):
    base_url, _ = proxy_server
    status, _, headers = _request("OPTIONS", f"{base_url}/v1/chat/completions",
                                  headers={"Origin": "http://127.0.0.1:7080"})
    assert status == 204
    assert any(k.lower() == "access-control-allow-methods" for k in headers)


def test_proxy_models_openai(proxy_server):
    base_url, _ = proxy_server
    status, body, _ = _request("GET", f"{base_url}/v1/models")
    assert status == 200
    assert body["object"] == "list"
    model_ids = {m["id"] for m in body["data"]}
    assert "glm-5.3" in model_ids
    assert "gpt-5.6-sol" in model_ids
    assert "deepseek-v4-pro" in model_ids
    assert "koru-agent/queue-executor" in model_ids


def test_proxy_tags_ollama(proxy_server):
    base_url, _ = proxy_server
    status, body, _ = _request("GET", f"{base_url}/api/tags")
    assert status == 200
    models = body["models"]
    model_names = {m["name"] for m in models}
    assert "glm-5.3:latest" in model_names
    glm_entry = next(m for m in models if m["name"] == "glm-5.3:latest")
    assert glm_entry["details"]["family"] == "glm"


def test_proxy_version_ollama(proxy_server):
    base_url, _ = proxy_server
    status, body, _ = _request("GET", f"{base_url}/api/version")
    assert status == 200
    assert "version" in body


def test_proxy_show_ollama(proxy_server):
    base_url, _ = proxy_server
    status, body, _ = _request("POST", f"{base_url}/api/show", {"name": "glm-5.3"})
    assert status == 200
    assert "modelfile" in body
    assert body["details"]["family"] == "glm"


def test_proxy_openai_chat_completions_non_streaming(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    fake_response = CompletionResponse(
        content="SubLLM proxy generated answer",
        provider="zai",
        model="glm-5.3",
        usage={"input_tokens": 12, "output_tokens": 8},
        finish_reason="stop",
    )
    monkeypatch.setattr(proxy, "_complete_model_direct", lambda *args, **kwargs: fake_response)

    payload = {
        "model": "glm-5.3@ticket-008",
        "messages": [{"role": "user", "content": "How does subllm work?"}],
        "stream": False,
    }
    status, body, headers = _request("POST", f"{base_url}/v1/chat/completions", payload)
    assert status == 200
    assert body["object"] == "chat.completion"
    assert body["model"] == "glm-5.3"
    assert body["choices"][0]["message"]["content"] == "SubLLM proxy generated answer"
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"]["prompt_tokens"] == 12
    assert body["usage"]["completion_tokens"] == 8
    assert headers.get("X-Subactor-Provider") == "zai"
    assert headers.get("X-Subactor-Ticket") == "ticket-008"


def test_proxy_openai_chat_completions_streaming(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    fake_response = CompletionResponse(
        content="Hello world",
        provider="zai",
        model="glm-5.3",
        usage={"input_tokens": 5, "output_tokens": 2},
        finish_reason="stop",
    )
    monkeypatch.setattr(proxy, "_complete_model_direct", lambda *args, **kwargs: fake_response)

    payload = {
        "model": "glm-5.3",
        "messages": [{"role": "user", "content": "Hi"}],
        "stream": True,
    }
    req = Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=5) as resp:
        assert resp.status == 200
        assert "text/event-stream" in resp.headers.get("Content-Type", "")
        raw = resp.read().decode()
        assert "data: " in raw
        assert "[DONE]" in raw


def test_proxy_ollama_chat_non_streaming(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    fake_response = CompletionResponse(
        content="Ollama format reply",
        provider="zai",
        model="glm-5.3",
        usage={"input_tokens": 7, "output_tokens": 4},
        finish_reason="stop",
    )
    monkeypatch.setattr(proxy, "_complete_model_direct", lambda *args, **kwargs: fake_response)

    payload = {
        "model": "glm-5.3",
        "messages": [{"role": "user", "content": "test"}],
        "stream": False,
    }
    headers = {"X-Ticket": "ticket-101"}
    status, body, resp_headers = _request("POST", f"{base_url}/api/chat", payload, headers=headers)
    assert status == 200
    assert body["done"] is True
    assert body["message"]["role"] == "assistant"
    assert body["message"]["content"] == "Ollama format reply"
    assert body["prompt_eval_count"] == 7
    assert body["eval_count"] == 4
    assert resp_headers.get("X-Subactor-Ticket") == "ticket-101"


def test_proxy_ollama_generate(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    fake_response = CompletionResponse(
        content="Generated completion",
        provider="zai",
        model="glm-5.3",
        usage={"input_tokens": 10, "output_tokens": 5},
        finish_reason="stop",
    )
    monkeypatch.setattr(proxy, "_complete_model_direct", lambda *args, **kwargs: fake_response)

    payload = {
        "model": "glm-5.3",
        "prompt": "Write a poem",
        "stream": False,
    }
    status, body, _ = _request("POST", f"{base_url}/api/generate", payload)
    assert status == 200
    assert body["done"] is True
    assert body["response"] == "Generated completion"


def test_proxy_route_notation_dispatch(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    fake_response = CompletionResponse(
        content="Koru queue plan ready",
        provider="zai",
        model="glm-5.3",
        usage={"input_tokens": 20, "output_tokens": 10},
        finish_reason="stop",
    )
    called = []
    def fake_complete(app, func, messages, **kwargs):
        called.append((app, func))
        return fake_response

    monkeypatch.setattr(proxy, "complete", fake_complete)

    payload = {
        "model": "koru-agent/queue-executor@ticket-042",
        "messages": [{"role": "user", "content": "Execute queue"}],
        "stream": False,
    }
    status, body, headers = _request("POST", f"{base_url}/v1/chat/completions", payload)
    assert status == 200
    assert called == [("koru-agent", "queue-executor")]
    assert body["choices"][0]["message"]["content"] == "Koru queue plan ready"
    assert headers.get("X-Subactor-Ticket") == "ticket-042"


def test_proxy_rejects_non_local_host(proxy_server):
    base_url, _ = proxy_server
    status, body, _ = _request("GET", f"{base_url}/health", headers={"Host": "evil.external.com"})
    assert status == 421
    assert body["error"]["code"] == "PROXY-001"


@pytest.mark.parametrize("explicit,expected", [(None, 130.0), (8, 8.0)])
def test_openai_timeout_uses_policy_unless_explicit(proxy_server, monkeypatch, explicit, expected):
    monkeypatch.setenv("SUBLLM_ATTEMPT_TIMEOUT_SECONDS", "130")
    seen = []

    def execute(self, clean_model, messages, app, func, timeout, req_id, payload):
        seen.append(timeout)
        return CompletionResponse("ok", "cursor-cli", "auto")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", execute)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: False)
    payload = {"model": "cursor-auto", "messages": [{"role": "user", "content": "hello"}]}
    if explicit is not None:
        payload["timeout"] = explicit
    status, _, _ = _request("POST", proxy_server[0] + "/v1/chat/completions", payload)
    assert status == 200
    assert seen == [expected]


@pytest.mark.parametrize("timeout", [0, -1, True, "nan", "inf", "invalid", {}])
def test_openai_invalid_timeout_is_rejected_before_dispatch(proxy_server, monkeypatch, timeout):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid request must not invoke provider")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", unexpected)
    status, body, _ = _request("POST", proxy_server[0] + "/v1/chat/completions", {
        "model": "cursor-auto", "messages": [{"role": "user", "content": "hello"}], "timeout": timeout,
    })
    assert status == 400
    assert body["error"]["code"] == "INVALID_REQUEST"


def test_adaptive_http_alias_exposes_actual_model_and_preserves_strength(proxy_server, monkeypatch, tmp_path):
    from subllm.types import ResolvedRoute
    config = tmp_path / 'adaptive.json'
    config.write_text(json.dumps({'classes': {'strong': ['gemini-3.1-pro-high'], 'fast': ['gpt-5.6-luna']},
                                 'aliases': {'vendor/unavailable-pro': 'strong'},
                                 'routes': {'subactor-proxy/chat': 'strong'}}))
    monkeypatch.setenv('SUBLLM_ADAPTIVE_POLICY', str(config))
    def build(model, *args, **kwargs):
        return [ResolvedRoute(application='subactor-proxy', application_name='test', application_url='',
            function='chat', provider='agy-cli', model=model, priority=1, api_base='', api_key_env='',
            litellm_model='', wire_model=model, extra_headers={}, transport='agy-cli', api_key='')]
    monkeypatch.setattr(proxy, '_build_model_resolved_routes', build)
    monkeypatch.setattr(proxy, '_complete_route',
                        lambda r, *a, **k: CompletionResponse('{"ok":true}', r.provider, r.model))
    base_url,_=proxy_server
    status,body,headers=_request('POST',base_url+'/v1/chat/completions',{
        'model':'vendor/unavailable-pro','messages':[{'role':'user','content':'hello'}],
        'response_format':{'type':'json_object'}})
    assert status==200
    assert body['model']=='gemini-3.1-pro-high'
    assert headers['X-Subactor-Provider']=='agy-cli'
    status, body, _ = _request('POST', base_url+'/v1/chat/completions', {
        'model': 'gpt-5.6-luna', 'messages': [{'role':'user','content':'hello'}]})
    assert status == 200
    assert body['model'] == 'gemini-3.1-pro-high'
    monkeypatch.setattr(proxy, '_build_model_resolved_routes',
                        lambda model, *a, **k: build(model) if model == 'gpt-5.6-luna' else [])
    monkeypatch.setattr(proxy, 'is_upstream_ollama_alive', lambda *a,**k:True)
    # An unrelated live Ollama upstream must never bypass the required class.
    status,body,_=_request('POST',base_url+'/v1/chat/completions',{
        'model':'vendor/unavailable-pro','messages':[{'role':'user','content':'hello'}]})
    assert status==500
    assert 'requested model class' in body['error']['message']


def test_direct_candidates_respect_enabled_custom_provider_without_key(monkeypatch, tmp_path):
    from pathlib import Path
    policy = tmp_path / 'policy.toml'
    base = (Path(__file__).resolve().parents[1] / 'subllm.toml').read_text()
    custom = '''
[custom_providers.quota-test]
api_base = "http://127.0.0.1:1/v1"
api_key_env = ""
default_model = "quota-test-model"
models = ["quota-test-model"]
priority = 1
enabled = true
routes = ["subactor-proxy"]
'''
    policy.write_text(base + custom)
    monkeypatch.setenv('SUBLLM_POLICY_FILE', str(policy))
    routes = proxy._build_model_resolved_routes('quota-test-model')
    assert len(routes) == 1 and routes[0].api_key == ''
    policy.write_text(base + custom.replace('enabled = true', 'enabled = false'))
    assert proxy._build_model_resolved_routes('quota-test-model') == ()


def test_client_wait_is_independent_of_application_timeout(proxy_server, monkeypatch):
    """A slow local backend exposes socket waiting without any provider or database."""
    started, release = threading.Event(), threading.Event()
    seen, delayed_request = [], []
    json_response = proxy.SubLLMProxyHandler._json

    def respond(self, *args, **kwargs):
        try:
            return json_response(self, *args, **kwargs)
        except (BrokenPipeError, ConnectionResetError):
            # Only the intentionally timed-out first client may disconnect.
            if delayed_request and self is delayed_request[0]:
                return None
            raise

    def delayed(self, model, messages, app, func, timeout, request_id, payload):
        seen.append(timeout)
        if not delayed_request:
            delayed_request.append(self)
        started.set()
        assert release.wait(10), "test must release the delayed backend"
        return CompletionResponse("controlled reply", "agy", "gemini-3.8-flash")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", delayed)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_json", respond)
    base_url, server = proxy_server
    payload = {"model": "glm-5.3", "messages": [{"role": "user", "content": "fixture"}], "timeout": .5}
    try:
        with pytest.raises(TimeoutError):
            _request("POST", base_url + "/v1/chat/completions", payload, timeout_seconds=.05)
        assert started.wait(5)
    finally:
        release.set()
    status, body, headers = _request("POST", base_url + "/v1/chat/completions", payload, timeout_seconds=5)
    assert status == 200 and body["choices"][0]["message"]["content"] == "controlled reply"
    assert headers["X-Subactor-Model"] == "gemini-3.8-flash"
    assert seen == [.5, .5]


def test_proxy_system_one_decide_uses_local_qwen3_5_ollama_when_available(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda url, *_: True)
    monkeypatch.setattr(
        proxy,
        "get_upstream_ollama_models",
        lambda url, *_: [
            {"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"},
            {"name": "qwen3.5:4b", "model": "qwen3.5:4b"},
        ],
    )
    seen_ollama = []

    def fake_ollama_system_one(upstream_url, ollama_model, messages, **kwargs):
        seen_ollama.append((ollama_model, kwargs.get("temperature")))
        return CompletionResponse(
            content=json.dumps({
                "answers": {
                    "uri_choice": "heyasa://local/audio/control/set-volume?level=30",
                    "risk_score": "1",
                    "execution_allowed": "true",
                }
            }),
            provider="ollama",
            model=ollama_model,
            usage={"input_tokens": 90, "output_tokens": 28},
            finish_reason="stop",
        )

    monkeypatch.setattr(proxy, "_complete_ollama_system_one", fake_ollama_system_one)

    payload = {
        "schema": "wellmanifest.system-one-request/v1",
        "model": "laya/laya-multilingual-322m@ticket-149",
        "wire_format": "jev-system-one",
        "temperature": 0.35,
        "state": {"query": "ustaw głośność na 30%", "autonomy_mode": "confirm"},
        "questions": [
            {
                "id": "uri_choice",
                "type": "choice",
                "question": "Select the canonical DockURI / Action URI.",
                "options": [
                    "heyasa://local/audio/control/set-volume?level=30",
                    "heyasa://local/system/query/status",
                ],
            },
            {
                "id": "risk_score",
                "type": "score",
                "question": "Score operational risk level from 1 to 3.",
                "options": ["1", "2", "3"],
            },
            {
                "id": "execution_allowed",
                "type": "noul",
                "question": "Is immediate execution safe and free of negation?",
                "options": ["true", "false"],
            },
        ],
    }
    status, body, headers = _request("POST", f"{base_url}/v1/decide", payload)
    assert status == 200
    assert body["schema"] == "wellmanifest.system-one-response/v1"
    assert body["provider"] == "ollama"
    assert body["model"] == "qwen3.5:0.8b"
    assert seen_ollama == [("qwen3.5:0.8b", 0.35)]
    assert headers.get("X-Subactor-Provider") == "ollama"
    assert headers.get("X-Subactor-Model") == "qwen3.5:0.8b"
    assert headers.get("X-Subactor-Ticket") == "ticket-149"

    assert body["probabilities"] == {"uri_choice": None, "risk_score": None, "execution_allowed": None}
    assert body["decision_source"] == "legacy_json"
    assert body["probability_kind"] == "uncalibrated_label"
    assert body["answers"]["risk_score"] == 1
    assert body["answers"]["uri_choice"] == "heyasa://local/audio/control/set-volume?level=30"
    assert body["answers"]["execution_allowed"] is True


@pytest.mark.parametrize("content", ["", "{}", '{"answers":{"route":"unknown"}}',
                                     '{"probabilities":{"route":{"run":0.5,"wait":0.5}}}'])
def test_decide_rejects_unusable_model_output_before_receipt(proxy_server, monkeypatch, content):
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: True)
    monkeypatch.setattr(proxy, "_select_local_system_one_ollama_model", lambda *_: "qwen")
    monkeypatch.setattr(proxy, "_complete_ollama_system_one",
                        lambda *args, **kwargs: CompletionResponse(content, "ollama", "qwen"))
    receipts = []
    monkeypatch.setattr(proxy, "_write_proxy_receipt", lambda *args: receipts.append(args))
    question = {"id": "route", "type": "choice", "options": ["run", "wait"]}
    status, body, _ = _request("POST", proxy_server[0] + "/v1/decide", {"questions": [question]})
    assert status == 502
    assert body["error"]["code"] == "INVALID_DECISION_RESPONSE"
    assert receipts == []


def test_decide_preserves_a_validated_native_answer(proxy_server, monkeypatch):
    from subllm import decisions

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: True)
    monkeypatch.setattr(proxy, "_select_local_system_one_ollama_model", lambda *_: "d1:2b")
    native = {"answers": {"risk": 2.25}, "probabilities": {"risk": {"1": 0.25, "2": 0.25, "3": 0.5}},
              "decision_source": "native_d1", "probability_kind": "native_calibrated"}
    monkeypatch.setattr(decisions, "decide_legacy",
                        lambda *args, **kwargs: dict(native, model="d1:2b", usage={}))
    question = {"id": "risk", "type": "score", "options": ["1", "2", "3"]}
    status, body, _ = _request("POST", proxy_server[0] + "/v1/decide", {"questions": [question]})
    assert status == 200
    assert {key: body[key] for key in native} == native


def test_system_one_model_selection_prefers_d1_and_keeps_qwen_fallback(monkeypatch):
    installed = [
        {"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"},
        {"name": "d1:2b", "model": "d1:2b"},
    ]
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: installed)

    assert proxy._select_local_system_one_ollama_model("d1") == "d1:2b"
    assert proxy._select_local_system_one_ollama_model("d1:2b") == "d1:2b"
    assert proxy._select_local_system_one_ollama_model("d1:2b", exclude_d1=True) == "qwen3.5:0.8b"

    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: installed[:1])
    assert proxy._select_local_system_one_ollama_model("d1:2b") == "qwen3.5:0.8b"

    aliases_only = [
        {"name": "d1:latest", "model": "d1:latest"},
        {"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"},
    ]
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: aliases_only)
    assert proxy._select_local_system_one_ollama_model("d1:2b") == "qwen3.5:0.8b"

    d1_2b_and_3b = [
        {"name": "d1:2b", "model": "d1:2b"},
        {"name": "d1:3b", "model": "d1:3b"},
        {"name": "d1-omni:2b", "model": "d1-omni:2b"},
    ]
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: d1_2b_and_3b)
    assert proxy._select_local_system_one_ollama_model("d1") == "d1:2b"
    assert proxy._select_local_system_one_ollama_model("d1-omni") == "d1-omni:2b"
    assert proxy._select_local_system_one_ollama_model("d1:3b") is None

    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: [{"name": "d1:3b", "model": "d1:3b"}])
    assert proxy._select_local_system_one_ollama_model("d1:2b") is None
    assert proxy._select_local_system_one_ollama_model("d1") is None


def test_ollama_d1_uses_native_system_one_contract_and_normalizes_answers(monkeypatch):
    request_payload = {
        "state": {"query": "Zrestartuj worker na staging."},
        "questions": [
            {
                "id": "operation",
                "type": "choice",
                "question": "Which operation?",
                "options": {"op_0": "Restart", "NO_MATCH": "No match"},
            },
            {"id": "safe", "type": "noul", "question": "Is the operation safe?", "options": ["true", "false"]},
            {"id": "risk", "type": "score", "question": "How risky?", "options": ["1", "2", "3"]},
        ],
    }
    upstream_data = {
        "model": "d1:2b",
        "answers": {
            "operation": {"type": "choice", "choice": "op_0", "probabilities": {"op_0": 0.9, "NO_MATCH": 0.1}},
            "safe": {"type": "noul", "noul": 0.8},
            "risk": {"type": "score", "score": 1.6, "probabilities": {"0": 0.1, "1": 0.2, "2": 0.7}},
        },
        "usage": {"input_tokens": 42, "output_tokens": 0},
    }
    seen = {}
    from subllm.decisions import decide_legacy as real_decide_legacy

    def observe_identity(payload, **kwargs):
        seen["identity"] = {key: kwargs[key] for key in ("application", "function", "request_id")}
        return real_decide_legacy(payload, **kwargs)

    monkeypatch.setattr("subllm.decisions.decide_legacy", observe_identity)

    def fake_native_post(url, body, timeout):
        seen["url"] = url
        seen["timeout"] = timeout
        seen["body"] = json.loads(body)
        return upstream_data

    monkeypatch.setattr("subllm.decisions._post", fake_native_post)
    response = proxy._complete_ollama_system_one(
        "http://127.0.0.1:11434",
        "d1:2b",
        [],
        request_payload=request_payload,
        timeout_seconds=3.0,
        application="willmux",
        function="decision-routing",
        request_id="proxy-d1-identity",
    )

    assert seen["url"] == "http://127.0.0.1:11434/v1/systemone"
    assert seen["timeout"] == 3.0
    assert seen["identity"] == {"application": "willmux", "function": "decision-routing",
                                "request_id": "proxy-d1-identity"}
    assert seen["body"] == {
        "model": "d1:2b",
        "keep_alive": 90,
        "state": {"query": "Zrestartuj worker na staging."},
        "questions": {
            "operation": {
                "type": "choice",
                "instructions": "Which operation?",
                "criteria": {"op_0": "Restart", "NO_MATCH": "No match"},
            },
            "safe": {
                "type": "noul",
                "instructions": "Is the operation safe?",
                "criteria": {"true": "The statement is true.", "false": "The statement is false."},
            },
            "risk": {"type": "score", "instructions": "How risky?", "criteria": ["1", "2", "3"]},
        },
    }
    parsed = json.loads(response.content)
    assert response.provider == "ollama"
    assert response.model == "d1:2b"
    assert response.usage == {"input_tokens": 42, "output_tokens": 0}
    assert parsed["answers"]["operation"] == "op_0"
    assert parsed["probabilities"]["operation"] == {"op_0": 0.9, "NO_MATCH": 0.1}
    assert parsed["probabilities"]["safe"] == {"true": 0.8, "false": 0.2}
    assert parsed["probabilities"]["risk"] == {"1": 0.1, "2": 0.2, "3": 0.7}


def test_malformed_d1_response_raises_for_local_fallback():
    payload = {
        "questions": [
            {"id": "operation", "type": "choice", "question": "Which operation?", "options": ["op_0", "NO_MATCH"]},
        ],
    }
    with pytest.raises(ValueError, match="malformed d1 response"):
        proxy._normalize_ollama_d1_response(
            {"answers": {"operation": {"type": "choice", "choice": "missing", "probabilities": {}}}},
            payload,
        )


def test_proxy_explicit_offline_mode_uses_shared_sdk_with_cold_start_budget(proxy_server, monkeypatch):
    base_url, server = proxy_server
    calls = []

    def local(payload, **kwargs):
        calls.append((payload, kwargs))
        return {"model": "d1:2b", "provider": "ollama", "usage": {"input_tokens": 10, "output_tokens": 0},
                "probabilities": {"safe": {"true": 0.1, "false": 0.9}}, "answers": {"safe": False}}

    monkeypatch.setattr("subllm.decisions.decide_legacy", local)
    monkeypatch.setattr(proxy, "_select_local_system_one_ollama_model",
                        lambda *a, **k: pytest.fail("No discovery in offline mode"))
    status, body, headers = _request("POST", f"{base_url}/v1/decide", {
        "offline": True, "model": "d1:2b", "state": "Do not restart", "questions": [
            {"id": "safe", "type": "noul", "question": "May it restart?"}]},
        headers={"X-Application": "willmux", "X-Function": "decision-routing"})
    assert status == 200
    assert body["provider"] == "ollama" and body["usage"]["output_tokens"] == 0
    assert headers["X-Subactor-Model"] == "d1:2b"
    assert len(calls) == 1
    assert calls[0][1] == {"base_url": server.RequestHandlerClass.ollama_upstream, "timeout_seconds": 120.0,
                           "application": "willmux", "function": "decision-routing", "request_id": body["id"]}


def test_proxy_explicit_offline_failure_never_selects_or_invokes_other_models(proxy_server, monkeypatch):
    from subllm.decisions import DecisionError

    base_url, server = proxy_server
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(1)
        raise DecisionError("PRIVATE NATIVE FAILURE", outcome="timeout")

    def forbidden(*args, **kwargs):
        pytest.fail("Offline failure must not invoke another inference or provider")

    monkeypatch.setattr("subllm.decisions.decide_legacy", unavailable)
    monkeypatch.setattr(proxy, "_select_local_system_one_ollama_model", forbidden)
    monkeypatch.setattr(server.RequestHandlerClass, "_execute_model_or_route", forbidden)
    status, body, _ = _request("POST", f"{base_url}/v1/decide", {
        "offline": True, "model": "d1:2b", "questions": [{"id": "safe", "type": "noul"}]})
    assert status == 503 and calls == [1]
    assert "OFFLINE_DECISION_UNAVAILABLE" in json.dumps(body)
    assert "PRIVATE NATIVE FAILURE" not in json.dumps(body)


@pytest.mark.parametrize("value", ["false", 1, None])
def test_proxy_offline_flag_must_be_boolean(proxy_server, value):
    base_url, _ = proxy_server
    status, _, _ = _request("POST", f"{base_url}/v1/decide", {
        "offline": value, "questions": [{"id": "safe", "type": "noul"}]})
    assert status == 400


def test_proxy_offline_mode_rejects_cloud_model_without_inference(proxy_server, monkeypatch):
    base_url, _ = proxy_server
    monkeypatch.setattr("subllm.decisions._post", lambda *a: pytest.fail("Cloud alias reached inference"))
    status, _, _ = _request("POST", f"{base_url}/v1/decide", {
        "offline": True, "model": "d1:cloud", "questions": [{"id": "safe", "type": "noul"}]})
    assert status == 400


def test_proxy_system_one_retries_qwen_after_local_d1_failure(proxy_server, monkeypatch):
    base_url, _ = proxy_server
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: True)
    monkeypatch.setattr(
        proxy,
        "get_upstream_ollama_models",
        lambda *_: [{"name": "d1:2b", "model": "d1:2b"}, {"name": "qwen3.5:0.8b", "model": "qwen3.5:0.8b"}],
    )
    seen = []
    identities = []

    def fail_d1_then_return_qwen(upstream_url, model, messages, **kwargs):
        seen.append(model)
        if model.startswith("d1"):
            identities.append({key: kwargs[key] for key in ("application", "function", "request_id")})
            raise ValueError("malformed d1 response")
        return CompletionResponse(
            content=json.dumps({"answers": {"operation": "op_0"}}),
            provider="ollama",
            model=model,
            usage={},
            finish_reason="stop",
        )

    monkeypatch.setattr(proxy, "_complete_ollama_system_one", fail_d1_then_return_qwen)
    payload = {
        "schema": "wellmanifest.system-one-request/v1",
        "questions": [
            {
                "id": "operation",
                "type": "choice",
                "question": "Which operation?",
                "options": ["op_0", "NO_MATCH"],
            },
        ],
    }
    status, body, _ = _request("POST", f"{base_url}/v1/decide", payload,
                               headers={"X-Application": "willmux", "X-Function": "routing"})

    assert status == 200
    assert seen == ["d1:2b", "qwen3.5:0.8b"]
    assert body["requested_model"] == "d1:2b"
    assert body["model"] == "qwen3.5:0.8b"
    assert body["answers"]["operation"] == "op_0"
    assert identities == [{"application": "willmux", "function": "routing", "request_id": body["id"]}]


def test_proxy_system_one_decide_falls_back_to_subllm_route_when_ollama_unavailable(proxy_server, monkeypatch):
    base_url, _ = proxy_server

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: False)
    seen_routes = []

    def fake_execute(self, clean_model, messages, app, func, timeout, req_id, payload):
        seen_routes.append((clean_model, app, func, payload.get("response_format")))
        return CompletionResponse(
            content=json.dumps({
                "probabilities": {
                    "selected_operation": {"op_0": 0.9, "NO_MATCH": 0.05, "CLARIFY": 0.03, "PLAN_REQUIRED": 0.02},
                    "read_only_diagnosis": {"true": 0.1, "false": 0.9},
                }
            }),
            provider="zai",
            model="glm-5.3-flash",
            usage={"input_tokens": 64, "output_tokens": 22},
            finish_reason="stop",
        )

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", fake_execute)

    payload = {
        "schema": "wellmanifest.system-one-request/v1",
        "model": "kev/kev-4b-qwen3.5",
        "wire_format": "jev-system-one",
        "state": {"query": "zrestartuj usługę auth"},
        "questions": [
            {
                "id": "selected_operation",
                "type": "choice",
                "question": "Która operacja najlepiej odpowiada żądaniu użytkownika?",
                "options": {
                    "op_0": "Restart usługi systemowej.",
                    "NO_MATCH": "Żadna dostępna operacja nie odpowiada żądaniu.",
                    "CLARIFY": "Żądanie wymaga doprecyzowania.",
                    "PLAN_REQUIRED": "Zadanie wymaga sekwencji operacji.",
                },
            },
            {
                "id": "read_only_diagnosis",
                "type": "noul",
                "question": "Czy użytkownik oczekuje wyłącznie diagnozy?",
                "options": ["true", "false"],
            },
        ],
    }
    status, body, headers = _request("POST", f"{base_url}/v1/system-one/decide", payload)
    # SUB-02: without allow_remote_fallback the decision state never leaves the host.
    assert status == 503 and seen_routes == []
    assert body["error"]["code"] == "LOCAL_DECISION_UNAVAILABLE"
    assert body["error"]["reason"] == "ollama_unavailable" and body["error"]["provider"] is None
    assert headers.get("X-Subactor-Remote-Fallback") == "refused"
    # A headerless request is not attributed to heyasa even when fallback is allowed.
    status, body, _ = _request("POST", f"{base_url}/v1/system-one/decide", dict(payload, allow_remote_fallback=True))
    assert status == 503 and body["error"]["remote_fallback"] == "remote_fallback_route_unspecified"
    assert seen_routes == []
    status, body, headers = _request(
        "POST", f"{base_url}/v1/system-one/decide", dict(payload, allow_remote_fallback=True),
        headers={"X-Subactor-Application": "heyasa", "X-Subactor-Function": "command"})
    assert status == 200
    assert seen_routes == [("heyasa/command", "heyasa", "command", {"type": "json_object"})]
    assert body["provider"] == "zai"
    assert body["model"] == "glm-5.3-flash"
    assert body["answers"]["selected_operation"] == "op_0"
    assert body["answers"]["read_only_diagnosis"] is False
    assert headers.get("X-Subactor-Provider") == "zai"


def test_proxy_system_one_decide_rejects_missing_questions(proxy_server):
    base_url, _ = proxy_server
    status, body, _ = _request("POST", f"{base_url}/v1/decide", {"schema": "wellmanifest.system-one-request/v1"})
    assert status == 400
    assert body["error"]["code"] == "INVALID_REQUEST"


# SUB-01: browser origin allowlist and optional bearer token for routed models.
@pytest.mark.parametrize("method,path", [("OPTIONS", "/v1/chat/completions"), ("GET", "/health"),
                                         ("POST", "/v1/chat/completions"), ("POST", "/api/chat")])
def test_foreign_origin_is_rejected_without_cors_or_provider_attempt(proxy_server, monkeypatch, method, path):
    def forbidden(*args, **kwargs):
        pytest.fail("a foreign origin reached a provider or the raw upstream")
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", forbidden)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_forward_upstream", forbidden)
    payload = {"model": "glm-5.3", "messages": [{"role": "user", "content": "x"}]} if method == "POST" else None
    status, body, headers = _request(method, proxy_server[0] + path, payload,
                                     headers={"Origin": "https://evil.example"})
    assert status == 403 and body["error"]["code"] == "PROXY-ORIGIN"
    assert "access-control-allow-origin" not in {k.lower() for k in headers}


def test_listed_origin_is_allowed_and_echoed(proxy_server, monkeypatch):
    monkeypatch.setenv(proxy.PROXY_ALLOWED_ORIGINS_ENV, "https://ui.example.org, https://other.example")
    status, _, headers = _request("OPTIONS", proxy_server[0] + "/v1/chat/completions",
                                  headers={"Origin": "https://ui.example.org"})
    assert status == 204
    assert dict(headers)["Access-Control-Allow-Origin"] == "https://ui.example.org"
    assert proxy.proxy_origin_allowed("http://127.0.0.1:7080") and proxy.proxy_origin_allowed("http://[::1]:1")
    assert not proxy.proxy_origin_allowed("https://evil.example") and not proxy.proxy_origin_allowed("null")


@pytest.mark.parametrize("stream", [False, True])
def test_route_token_is_required_for_routed_models_when_configured(proxy_server, monkeypatch, stream):
    monkeypatch.setenv(proxy.PROXY_BEARER_ENV, "s3cret")
    monkeypatch.setattr(proxy, "complete", lambda *a, **kw: pytest.fail("routed without token"))
    monkeypatch.setattr(proxy, "_complete_model_direct", lambda *a, **kw: pytest.fail("routed without token"))
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_forward_upstream",
                        lambda *a, **kw: pytest.fail("token failure fell through to raw upstream"))
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a: True)
    request = {"model": "glm-5.3", "messages": [{"role": "user", "content": "x"}], "stream": stream}
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        status, body, _ = _request("POST", proxy_server[0] + "/v1/chat/completions", request, headers=headers)
        assert status == 401 and body["error"]["code"] == "PROXY-AUTH"


def test_route_token_allows_routed_models_and_keeps_local_forward_open(proxy_server, monkeypatch):
    monkeypatch.setenv(proxy.PROXY_BEARER_ENV, "s3cret")
    response = CompletionResponse("ok", "codex-cli", "gpt-5.6-sol", {"input_tokens": 1, "output_tokens": 1})
    monkeypatch.setattr(proxy, "complete", lambda *a, **kw: response)
    monkeypatch.setattr(proxy, "_complete_model_direct", lambda *a, **kw: response)
    status, _, _ = _request("POST", proxy_server[0] + "/v1/chat/completions",
                            {"model": "glm-5.3", "messages": [{"role": "user", "content": "x"}]},
                            headers={"Authorization": "Bearer s3cret"})
    assert status == 200
    forwarded = []
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a: True)
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_forward_upstream",
                        lambda self, method, path, payload: forwarded.append(path) or self._json(200, {"ok": True}))
    status, _, _ = _request("POST", proxy_server[0] + "/v1/chat/completions",
                            {"model": "unregistered-local:1b", "messages": [{"role": "user", "content": "x"}]})
    assert status == 200 and forwarded == ["/v1/chat/completions"]


@pytest.mark.parametrize("allow", [False, True])
def test_local_ollama_500_does_not_reach_cloud_without_explicit_fallback(proxy_server, monkeypatch, allow):
    """SUB-02: a failing local decision model returns 503 unless remote fallback is explicitly allowed."""
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: True)
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: [{"name": "d1:2b", "model": "d1:2b"}])

    def ollama_500(*args, **kwargs):
        raise proxy.HTTPError("http://127.0.0.1:11434/api/chat", 500, "Internal Server Error", None, None)

    monkeypatch.setattr(proxy, "_complete_ollama_system_one", ollama_500)
    routed = []

    def fake_route(self, clean_model, messages, app, func, timeout, req_id, payload):
        routed.append((clean_model, app, func))
        return CompletionResponse(content=json.dumps({"answers": {"operation": "op_0"}}), provider="zai",
                                  model="glm-5.3-flash", usage={}, finish_reason="stop")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", fake_route)
    payload = {"schema": "wellmanifest.system-one-request/v1", "allow_remote_fallback": allow,
               "questions": [{"id": "operation", "type": "choice", "question": "Which?",
                              "options": ["op_0", "NO_MATCH"]}]}
    status, body, _ = _request("POST", proxy_server[0] + "/v1/decide", payload,
                               headers={"X-Subactor-Application": "heyasa", "X-Subactor-Function": "command"})
    if allow:
        assert status == 200 and body["provider"] == "zai" and routed == [("heyasa/command", "heyasa", "command")]
    else:
        assert status == 503 and routed == []
        assert body["error"] == {**body["error"], "code": "LOCAL_DECISION_UNAVAILABLE", "reason": "HTTPError"}


def test_allow_remote_fallback_must_be_boolean(proxy_server):
    status, body, _ = _request("POST", proxy_server[0] + "/v1/decide", {
        "allow_remote_fallback": "yes",
        "questions": [{"id": "q", "type": "choice", "question": "?", "options": ["a", "b"]}]})
    assert status == 400 and body["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize("path", ["/api/chat", "/v1/chat/completions", "/v1/decide", "/api/embeddings"])
@pytest.mark.parametrize("bad_json", [[1, 2], 42, "str"])
def test_non_object_post_json_payloads_return_400(proxy_server, path, bad_json):
    status, body, _ = _request("POST", proxy_server[0] + path, bad_json)
    assert status == 400 and body["error"]["code"] == "INVALID_REQUEST"


def test_hf_co_local_ollama_tag_forwards_with_options_while_unknown_route_fails_closed(proxy_server, monkeypatch):
    forwarded = []
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a: True)
    monkeypatch.setattr(
        proxy.SubLLMProxyHandler, "_forward_upstream",
        lambda self, method, path, payload: forwarded.append((path, payload["model"]))
        or self._json(200, {"ok": True}),
    )

    hf_model = "hf.co/speakleash/Bielik-4.5B-v3.0-Instruct-GGUF:Q8_0"
    status, body, _ = _request("POST", proxy_server[0] + "/api/chat", {
        "model": hf_model,
        "messages": [{"role": "user", "content": "hi"}],
        "options": {"num_ctx": 4096},
        "stream": False,
    })
    assert status == 200 and body == {"ok": True}
    assert forwarded == [("/api/chat", hf_model)]

    bad_status, bad_body, _ = _request("POST", proxy_server[0] + "/api/chat", {
        "model": "missing-app/missing-fn",
        "messages": [{"role": "user", "content": "hi"}],
        "options": {"num_ctx": 4096},
        "stream": False,
    })
    assert bad_status == 400 and bad_body["error"]["code"] == "INVALID_REQUEST"
    assert len(forwarded) == 1


def test_proxy_routes_subllm_auto_and_honors_valid_app_headers(proxy_server, monkeypatch):
    base_url, _ = proxy_server
    calls = []
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a: False)

    def fake_complete(application, function, messages, **kwargs):
        calls.append((application, function, messages))
        return CompletionResponse(
            content="auto-routed",
            provider="ollama",
            model="qwen3-coder:30b",
            usage={"input_tokens": 3, "output_tokens": 1},
            finish_reason="stop",
        )

    monkeypatch.setattr(proxy, "complete", fake_complete)
    status, body, headers = _request("POST", f"{base_url}/v1/chat/completions", {
        "model": "subllm/auto",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert status == 200
    assert body["choices"][0]["message"]["content"] == "auto-routed"
    assert headers.get("X-Subactor-Provider") == "ollama"

    status2, body2, _ = _request("POST", f"{base_url}/v1/chat/completions", {
        "model": "subllm/auto",
        "messages": [{"role": "user", "content": "hi"}],
    }, headers={"X-Subactor-Application": "koru-agent", "X-Subactor-Function": "planning-assistant"})
    assert status2 == 200
    assert body2["choices"][0]["message"]["content"] == "auto-routed"
    assert calls == [
        ("subactor-proxy", "chat", [{"role": "user", "content": "hi"}]),
        ("koru-agent", "planning-assistant", [{"role": "user", "content": "hi"}]),
    ]


def test_proxy_routes_slashed_catalog_model_and_rejects_unknown_slashed_route(proxy_server, monkeypatch):
    base_url, _ = proxy_server
    direct_calls = []
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a: False)

    def fake_direct(model, messages, **kwargs):
        direct_calls.append((model, kwargs.get("application"), kwargs.get("function")))
        return CompletionResponse(
            content="slashed-ok",
            provider="openrouter",
            model=model,
            usage={"input_tokens": 2, "output_tokens": 1},
            finish_reason="stop",
        )

    monkeypatch.setattr(proxy, "_complete_model_direct", fake_direct)
    status, body, _ = _request("POST", f"{base_url}/v1/chat/completions", {
        "model": "z-ai/glm-5.3",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert status == 200
    assert body["choices"][0]["message"]["content"] == "slashed-ok"
    assert direct_calls == [("z-ai/glm-5.3", "subactor-proxy", "chat")]

    err_status, err_body, _ = _request("POST", f"{base_url}/v1/chat/completions", {
        "model": "missing-app/missing-fn",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert err_status == 500
    assert err_body["error"]["code"] == "COMPLETION_FAILED"
    assert "unknown SubLLM route: missing-app/missing-fn" in err_body["error"]["message"]


def _post_raw_bytes(base_url: str, path: str, raw: bytes, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = Request(f"{base_url}{path}", data=raw, headers=req_headers, method="POST")
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as error:
        with error:
            return error.code, json.loads(error.read().decode("utf-8"))


def test_strict_post_json_matrix_returns_typed_400_without_backend_dispatch(proxy_server, monkeypatch):
    from subllm import audio

    base_url, _ = proxy_server
    dispatches: list[str] = []

    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **kw: True)
    monkeypatch.setattr(
        proxy.SubLLMProxyHandler,
        "_execute_model_or_route",
        lambda *a, **kw: dispatches.append("chat") or CompletionResponse("ok", "ollama", "test"),
    )
    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_forward_upstream", lambda *a, **kw: dispatches.append("forward"))
    monkeypatch.setattr(audio, "transcribe", lambda *a, **kw: dispatches.append("stt") or {"ok": True})
    monkeypatch.setattr(audio, "synthesize", lambda *a, **kw: dispatches.append("tts") or {"ok": True})
    monkeypatch.setattr(proxy, "complete", lambda *a, **kw: dispatches.append("complete"))

    paths = (
        "/v1/decide",
        "/api/chat",
        "/v1/chat/completions",
        "/api/generate",
        "/api/show",
        "/v1/decide/warmup",
        "/v1/speech/transcribe",
        "/v1/speech/synthesize",
        "/api/embeddings",
    )
    cases = (
        (b"[]", ("INVALID_REQUEST",)),
        (b"[1, 2]", ("INVALID_REQUEST",)),
        (b"null", ("INVALID_REQUEST",)),
        (b'"text"', ("INVALID_REQUEST",)),
        (b"12", ("INVALID_REQUEST",)),
        (b"true", ("INVALID_REQUEST",)),
        (b'{"a":1,"a":2}', ("INVALID_REQUEST",)),
        (b'{"x":NaN}', ("INVALID_REQUEST",)),
        (b'{"x":Infinity}', ("INVALID_REQUEST",)),
        (b'{"x":-Infinity}', ("INVALID_REQUEST",)),
        (b"[" * 1200 + b"]" * 1200, ("INVALID_REQUEST", "PROXY-001")),
        (b"0", ("PROXY-001",)),
        (b"{not json", ("PROXY-001",)),
        (b'{"prompt":"\xff\xfe"}', ("PROXY-001",)),
        (b"[" * 1200, ("PROXY-001",)),
    )
    for path in paths:
        for raw_body, expected_codes in cases:
            status, body = _post_raw_bytes(base_url, path, raw_body)
            assert status == 400, (path, raw_body[:32], status, body)
            assert body["error"]["code"] in expected_codes, (path, raw_body[:32], body)
            assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    assert dispatches == []


def test_malformed_json_errors_never_leak_prompts_or_credentials_and_preserve_following_requests(
    proxy_server, monkeypatch
):
    base_url, _ = proxy_server
    secret_prompt = "SECRET_PROMPT_DO_NOT_LEAK"
    secret_key = "sk_secret_credential_key"
    monkeypatch.setattr(proxy.adaptive, "policy", lambda *a, **kw: None)
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *a, **kw: False)

    seen_calls: list[str] = []

    def fake_complete(application, function, messages, **kwargs):
        seen_calls.append(f"{application}/{function}")
        return CompletionResponse(
            content="recovered",
            provider="ollama",
            model="qwen3-coder:30b",
            usage={"input_tokens": 2, "output_tokens": 1},
            finish_reason="stop",
        )

    monkeypatch.setattr(proxy, "complete", fake_complete)

    malicious_bodies = [
        f'["{secret_prompt}", "{secret_key}"]'.encode(),
        f'{{"{secret_key}": 1, "{secret_key}": 2}}'.encode(),
        b'{"' + secret_key.encode() + b'": NaN}',
        f'{{"{secret_prompt}": "\xff\xfe"'.encode("latin-1"),
    ]
    for raw in malicious_bodies:
        status, body = _post_raw_bytes(base_url, "/v1/chat/completions", raw)
        assert status == 400
        serialized = json.dumps(body)
        assert secret_prompt not in serialized
        assert secret_key not in serialized

    assert seen_calls == []
    ok_status, ok_body, _ = _request(
        "POST",
        f"{base_url}/v1/chat/completions",
        {
            "model": "subllm/auto",
            "messages": [{"role": "user", "content": "ok"}],
            "unknown_extra_field": "ignored-cleanly",
        },
    )
    assert ok_status == 200
    assert ok_body["choices"][0]["message"]["content"] == "recovered"
    assert seen_calls == ["subactor-proxy/chat"]


def test_incomplete_post_body_returns_400_proxy_error(proxy_server):
    import socket
    from urllib.parse import urlparse

    base_url, _ = proxy_server
    parsed = urlparse(base_url)
    with socket.create_connection((parsed.hostname, parsed.port), timeout=5) as sock:
        sock.sendall(
            b"POST /v1/chat/completions HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 10\r\n"
            b"\r\n"
            b"{}"
        )
        sock.shutdown(socket.SHUT_WR)
        raw_response = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            raw_response += chunk
    header_block, _, body_bytes = raw_response.partition(b"\r\n\r\n")
    assert b"400" in header_block.splitlines()[0]
    parsed_error = json.loads(body_bytes.decode("utf-8"))
    assert parsed_error["error"]["code"] == "PROXY-001"
    assert parsed_error["error"]["message"] == "request body is incomplete"


def test_provider_order_header_is_parsed_without_changing_the_body():
    assert proxy._provider_order_from_headers({}) is None
    assert proxy._provider_order_from_headers({"X-Subllm-Provider-Order": ""}) is None
    assert proxy._provider_order_from_headers({"X-Subllm-Provider-Order": "ollama, cometapi"}) == ("ollama", "cometapi")
    assert proxy._provider_order_from_headers({"X-Subactor-Provider-Order": "cometapi"}) == ("cometapi",)


def test_proxy_health_succeeds_without_lockerless_lease(proxy_server, monkeypatch):
    from subllm import credential_env

    def forbidden_lockerless(*_args, **_kwargs):
        raise AssertionError("load_lockerless_environment should not run on GET /health")

    monkeypatch.setattr(credential_env, "load_lockerless_environment", forbidden_lockerless)
    monkeypatch.setenv("SUBLLM_CREDENTIAL_SOURCE", "lockerless")
    monkeypatch.setenv("SUBLLM_LOCKERLESS_CREDENTIALS_FILE", "/nonexistent/lockerless.json")
    status, body, _ = _request("GET", f"{proxy_server[0]}/health")
    assert status == 200
    assert body["status"] == "ok"


def test_proxy_returns_503_json_when_credential_source_unavailable(proxy_server, monkeypatch):
    from subllm.errors import CredentialFileError

    def broken_credentials(*_args, **_kwargs):
        raise CredentialFileError("lockerless API GET /api/v1/secrets failed: timed out")

    monkeypatch.setattr(proxy.SubLLMProxyHandler, "_execute_model_or_route", broken_credentials)
    status, body, _ = _request("POST", f"{proxy_server[0]}/v1/chat/completions", {
        "model": "glm-5.3",
        "messages": [{"role": "user", "content": "fixture"}],
    })
    assert status == 503
    assert body["error"]["code"] == "CREDENTIAL_SOURCE_UNAVAILABLE"
    assert "timed out" in body["error"]["message"]


@pytest.mark.parametrize("path", [
    "/v1/decide", "/v1/system-one/decide", "/v1/systemone", "/v1/decide/warmup", "/api/chat",
])
@pytest.mark.parametrize("model", ["ollama/D1:3B@ticket-123", "d1-3b:latest", "models/D1-3B:Q8_0"])
def test_retired_d1_is_refused_before_any_upstream_call(proxy_server, monkeypatch, path, model):
    base_url, _ = proxy_server
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: pytest.fail("unexpected discovery"))
    status, body, _ = _request("POST", base_url + path, {"model": model})
    assert status == 410
    assert body["error"]["code"] == "MODEL_RETIRED"


def test_tagged_retired_d1_cannot_be_selected_even_if_installed(monkeypatch):
    retired = ["d1-3b:latest", "registry/team/D1-3B:q8_0@sha256:abc"]
    active = ["d1:2b", "d1-omni:2b", "other-d1-3b:latest", "d1-3bigger:latest"]
    rows = [{"name": tag, "model": tag} for tag in retired + active]
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: rows)
    assert proxy._installed_ollama_model_names("http://127.0.0.1:1") == active
    for model in retired:
        assert proxy._select_local_system_one_ollama_model(model) is None


def test_unloaded_omni_selection_never_returns_an_installed_text_model(monkeypatch):
    installed = [{"name": "d1:2b"}, {"name": "qwen3.5:0.8b"}]
    monkeypatch.setattr(proxy, "get_upstream_ollama_models", lambda *_: installed)
    for model in ("d1-omni:2b", "decision-omni", "d1-omni:latest", "mesh/d1-omni"):
        assert proxy._select_local_system_one_ollama_model(model) is None
    installed.append({"name": "d1-omni:2b"})
    assert proxy._select_local_system_one_ollama_model("decision-omni") == "d1-omni:2b"


@pytest.mark.parametrize("route, model, media, offline", [
    ("/v1/decide", "d1-omni:2b", {}, False),
    ("/v1/system-one/decide", "decision-omni", {}, True),
    ("/v1/decide", "d1:2b", {"files": ["data:audio/wav;base64,UklGRg=="]}, False),
    ("/v1/decide", "decision", {"files": ["data:audio/wav;base64,UklGRg=="]}, True),
])
def test_omni_unavailable_does_not_invoke_another_model(proxy_server, monkeypatch, route, model, media, offline):
    from subllm.decisions import DecisionError

    base_url, server = proxy_server
    calls = []

    def unavailable(payload, **kwargs):
        calls.append(payload)
        raise DecisionError("private backend details")

    monkeypatch.setattr("subllm.decisions.decide_legacy", unavailable)
    monkeypatch.setattr(proxy, "_resolve_system_one_ollama_upstream", lambda *_: "http://127.0.0.1:1")
    monkeypatch.setattr(proxy, "is_upstream_ollama_alive", lambda *_: False)
    monkeypatch.setattr(server.RequestHandlerClass, "_execute_model_or_route",
                        lambda *a, **k: pytest.fail("unexpected remote model"))
    status, body, _ = _request("POST", base_url + route, {
        "offline": offline, "model": model, "state": "example", **media,
        "questions": [{"id": "safe", "type": "noul"}],
    })
    assert status == 503 and body["error"]["code"] == "OFFLINE_DECISION_UNAVAILABLE"
    assert [call["model"] for call in calls] == ["d1-omni:2b"]
    assert calls[0].get("files") == media.get("files")
    assert "private" not in json.dumps(body)


def test_typed_omni_preserves_requested_role_and_reports_actual_model(proxy_server, monkeypatch):
    def local(payload, **kwargs):
        return {"model": payload["model"], "answers": {"safe": False}, "usage": {}}

    monkeypatch.setattr("subllm.decisions.decide_legacy", local)
    status, body, headers = _request("POST", proxy_server[0] + "/v1/decide", {
        "offline": True, "model": "decision-omni", "questions": [{"id": "safe", "type": "noul"}],
    })
    assert status == 200 and body["requested_model"] == "decision-omni"
    assert headers["X-Subactor-Model"] == body["model"] == "d1-omni:2b"


def test_completion_headers_emit_degraded_only_when_present():
    degraded = CompletionResponse("ok", "openrouter", "glm-5.3", {}, "stop", degradation="cooldown_fallback:zai")
    headers = proxy.SubLLMProxyHandler._completion_headers(degraded, 42, None)
    assert headers["X-Subactor-Degraded"] == "cooldown_fallback:zai"

    healthy = CompletionResponse("ok", "zai", "glm-5.3", {}, "stop")
    healthy_headers = proxy.SubLLMProxyHandler._completion_headers(healthy, 42, None)
    assert "X-Subactor-Degraded" not in healthy_headers


def test_complete_model_direct_keeps_code_generation_healthy_and_surfaces_slow_chat(monkeypatch, tmp_path):
    from subllm import provider_health

    monkeypatch.setenv("SUBLLM_HEALTH_STATE_FILE", str(tmp_path / "proxy-health.json"))
    monkeypatch.setenv("SUBLLM_SLOW_RESPONSE_SECONDS", "10")
    monkeypatch.setenv("ZAI_API_KEY", "id.secret")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-sk-or-v1-testkey")

    now = [100.0]

    def fake_monotonic():
        return now[0]

    def slow_route(route, messages, **_kwargs):
        now[0] += 25.0
        return CompletionResponse("patched", route.provider, route.wire_model, {"output_tokens": 5}, "stop")

    monkeypatch.setattr(proxy.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(proxy, "_complete_route", slow_route)

    codegen_reply = proxy._complete_model_direct(
        "glm-5.3",
        [{"role": "user", "content": "edit"}],
        application="onedev-agent",
        function="code-edit",
    )
    assert codegen_reply.provider == "zai"
    assert codegen_reply.degradation is None
    receipt = next(item for item in provider_health() if item.provider == "zai")
    assert receipt.status == "healthy"

    chat_reply = proxy._complete_model_direct(
        "glm-5.3",
        [{"role": "user", "content": "hi"}],
        application="subactor-proxy",
        function="chat",
    )
    assert chat_reply.provider == "zai"
    assert chat_reply.degradation == "slow_response"
    degraded_receipt = next(item for item in provider_health() if item.provider == "zai")
    assert degraded_receipt.status == "degraded"
    assert degraded_receipt.reason == "slow_response"
