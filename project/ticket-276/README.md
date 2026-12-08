# Ticket 276: enforce shared monotonic client deadline across proxy and legacy d1 fallback

- **ID**: ticket-276
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08
- **Source**: `semcod/planfile#376` (`LLM-004` / `SLLM-A04`)

## Goal and scope

Propagate a single shared monotonic client deadline across HTTP proxy handlers
(`/v1/chat/completions`, `/api/chat`, `/api/generate`, `_fast_forward_to_ollama`,
`_forward_upstream`, `_complete_or_forward`) and legacy System One (`/v1/decide`,
`/v1/system-one/decide`, `_decide_locally`, `_decide_remotely`), ensuring
discovery, retry/fallback attempts, and streaming/bounded upstream response
reads share remaining budget with zero new dispatches once exhausted.

## Acceptance criteria

- [x] AC-01: Request deadline initialized once per request from client `timeout` (or endpoint default) before upstream discovery/catalog probes across `/v1/chat/completions`, `/api/chat`, `/api/generate`, and `/v1/decide`.
- [x] AC-02: Native forwarding (`_fast_forward_to_ollama`, `_forward_upstream`) and `read_bounded_body` honor remaining monotonic budget (including sub-second explicit client timeouts) instead of resetting to 120 s or clamping `< 1 s` upward.
- [x] AC-03: Legacy D1 fallback (`_decide_locally`, `qwen_fallback`, `_decide_remotely`) subtracts elapsed discovery and prior attempt duration from one deadline and refuses new attempts once `remaining <= 0`.
- [x] AC-04: Timeout and broken client socket errors expose structured reason/cancellation telemetry (`client_deadline_exceeded` vs `upstream_timeout`, `cancellation_state`) without triggering fallback retries.
- [x] AC-05: Offline unit/integration tests and `./project/governance-check.sh` pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
