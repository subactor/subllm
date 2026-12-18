from subllm.proxy import _build_model_resolved_routes, list_proxy_models

MODEL = "deepseek-v4.1-flash-1214"


def test_flash_1214_is_listed_and_resolves_only_to_the_requested_openrouter_revision():
    ids = {item["id"] for item in list_proxy_models(include_upstream=False)}
    assert {MODEL, "deepseek-v4.1-flash-1017", "deepseek-v4.1-flash"} <= ids
    route, = _build_model_resolved_routes(MODEL, environ={"OPENROUTER_API_KEY": "or-key"})
    assert route.provider == "openrouter"
    assert route.model == MODEL
    assert route.wire_model == f"deepseek/{MODEL}"
    assert route.litellm_model == f"openrouter/deepseek/{MODEL}"


def test_flash_1214_respects_execution_and_provider_restrictions():
    env = {"OPENROUTER_API_KEY": "or-key"}
    assert not _build_model_resolved_routes(MODEL, environ={**env, "SUBLLM_EXECUTION_MODE": "local-only"})
    assert not _build_model_resolved_routes(MODEL, environ={**env, "SUBLLM_PROVIDER_ORDER": "ollama"})
