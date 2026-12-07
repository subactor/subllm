# Ticket 254: Accept standard OpenAI sampling parameters on CLI transports without aborting failover

- **ID**: ticket-254
- **Owner**: agent:gemini
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Allow `apply_request_parameters` in `src/subllm/runtime_profile.py` to accept standard OpenAI sampling controls (`temperature`, `top_p`, `max_tokens`, `seed`, `presence_penalty`, `frequency_penalty`, `stop`) on declared CLI transports (`CLI_EXECUTABLES`: `agy-cli`, `claude-cli`, `cursor-cli`, `codex-cli`) without raising `SUBLLM-PARAMETERS-UNSUPPORTED` (HTTP 400). This stops OpenAI-compatible callers such as `oqllm-proxy` (`:11439`) and `heyasa` from aborting routed fallback chains whenever standard sampling fields are present. Non-CLI unsupported transports continue to reject cleanly.

## Acceptance criteria

- [x] AC-01: `apply_request_parameters(route)` accepts standard OpenAI sampling parameters on all transports in `CLI_EXECUTABLES` and returns `route` unchanged.
- [x] AC-02: Unknown non-CLI transports still fail fail-closed with `CompletionError(..., diagnostic_code="SUBLLM-PARAMETERS-UNSUPPORTED")`.
- [x] AC-03: `pytest tests/test_runtime_profile.py tests/test_cli_transports.py tests/test_proxy.py`, `./project/governance-check.sh`, and `wellman check` pass in the ticket-254 worktree.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
