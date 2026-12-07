# Ticket 255: Route subllm/auto and slashed catalog models cleanly in proxy (#265)

- **ID**: ticket-255
- **Owner**: agent:gemini
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Fix `SubLLMProxyHandler._execute_model_or_route` in `src/subllm/proxy.py` so that:
1. Explicit `"subllm/auto"` alias advertised by OQLLM/TellMesh routes to declared `(app, func)` headers when present in `ROUTES` or defaults cleanly to `("subactor-proxy", "chat")`.
2. Slashed catalog model names present in `MODELS` (such as `"qwen/qwen3-coder-next"` or `"z-ai/glm-5.3"`) fall through to `_complete_model_direct` instead of throwing `UnknownRouteError("unknown SubLLM route: ...")`.
3. Truly unknown slashed `application/function` pairs absent from both `ROUTES` and `MODELS` continue failing closed with `unknown SubLLM route`.

## Acceptance criteria

- [x] AC-01: `POST /v1/chat/completions` with `model="subllm/auto"` routes cleanly via `complete(...)` without raising `unknown SubLLM route: subllm/auto`.
- [x] AC-02: `POST /v1/chat/completions` with slashed catalog model IDs in `MODELS` routes via `_complete_model_direct`, while unknown `missing-app/missing-fn` still fails closed.
- [x] AC-03: `pytest tests/test_proxy.py tests/test_runtime_profile.py tests/test_cli_transports.py`, `./project/governance-check.sh`, and `wellman check` pass in the ticket-255 worktree.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
