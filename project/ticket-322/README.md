# Ticket 322: Avoid slow-response cooldown on code-generation successes and surface degradation

- **ID**: ticket-322
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-20
- **Source Planfile**: STARTER-026

## Goal and scope

Prevent successful slow responses on code-generation functions from placing
healthy providers on cooldown, scale slow-response latency thresholds with
response output size for non-codegen calls, and surface provider degradation
reasons (`slow_response` and `cooldown_fallback:<provider>`) on
`CompletionResponse`, proxy HTTP headers (`X-Subactor-Degraded`), and proxy
receipts.

Scope:
- `src/subllm/health.py`
- `src/subllm/client_types.py`
- `src/subllm/client_routes.py`
- `src/subllm/proxy.py`
- `src/subllm/adaptive.py`
- `tests/test_health.py`
- `tests/test_client.py`
- `tests/test_proxy.py`

## Acceptance criteria

- [x] AC-01: Successful slow code-generation responses do not trigger provider cooldown.
- [x] AC-02: Slow-response threshold scales with response output size on non-codegen calls while keeping empty/unspecified calls backwards compatible.
- [x] AC-03: Degradation (`slow_response` or `cooldown_fallback:<provider>`) is surfaced in `CompletionResponse.degradation`, `X-Subactor-Degraded`, and proxy receipts.
- [x] AC-04: Ruff, compileall, pytest, and `./project/governance-check.sh` pass cleanly.
