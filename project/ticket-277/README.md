# Ticket 277: correlate client request proxy attempt and usage telemetry across native forwarding

- **ID**: ticket-277
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08
- **Source**: `semcod/planfile#379` (`LLM-007` / `SLLM-A07`)

## Goal and scope

Preserve validated `client_request_id`, distinct per-request `proxy_request_id`,
and per-attempt `attempt_id` across raw/native Ollama forwarding, OpenAI/Ollama
endpoints, and System One D1/local inference, wiring `correlate_forward_telemetry`
with separated `auth_owner` vs caller-declared `application`/`function`,
explicit unknown (`None`) usage on missing token counts, `attempt_id`
deduplication, and non-retrying collector failure handling.

## Acceptance criteria

- [x] AC-01: Validated `X-Request-ID` (`client_request_id`), distinct `proxy_request_id`, and unique `attempt_id` propagate across `_forward_upstream`, OpenAI/Ollama handlers, System One D1/local calls, response headers, and proxy receipts.
- [x] AC-02: `_record_forward` and `_complete_ollama_system_one` record usage/errors via `correlate_forward_telemetry` and `record_attempt` with `event_key=attempt_id` deduplication, preserving separate real attempts and storing missing token counts as unknown (`None`/`NULL`, never `0`).
- [x] AC-03: Verified `auth_owner` stays distinct from caller-declared `application`/`function` metadata; prompts, answers, and credentials are never persisted or forwarded as caller attribution.
- [x] AC-04: Telemetry/collector failures never trigger a fallback retry or abort a completed inference response.
- [x] AC-05: Offline unit/integration tests and `./project/governance-check.sh` pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
