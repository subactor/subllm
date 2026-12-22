# Ticket 328: Allow pre-output stream failover and configurable usage journal write budget

- **ID**: ticket-328
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-22

## Goal and scope

Resolve `PLF-39562`:
1. Set `controller.observed = True` in `src/subllm/stream_transport.py` only on non-empty `text_delta` or `tool_call_delta` (not on `opened`, `usage`, or empty `""` deltas) and defer SSE HTTP 200 headers in `src/subllm/proxy_stream.py` until visible output or clean completion, so empty reasoning-only streams (`SUBLLM-RESPONSE-QUALITY-REJECTED`) fail over across remaining routes or return clean HTTP 502 instead of false 200/abort.
2. Raise default `_sqlite_write_slot` budget in `src/subllm/usage.py` from `0.5s` to `1.5s` with bounded `SUBLLM_USAGE_JOURNAL_BUDGET_SECONDS` env override (`0 < budget <= 5.0`) to eliminate lock-wait drops on busy shared `usage.sqlite3`.

## Acceptance criteria

- [x] AC-01: Empty reasoning-only streams trigger route failover in `stream_complete` and proxy SSE, or return HTTP 502 when all routes fail, while partial output still never retries.
- [x] AC-02: `SUBLLM_USAGE_JOURNAL_BUDGET_SECONDS` (default `1.5s`, clamped to `(0, 5.0]`) configures `_usage_transaction()` write-slot budget cleanly.
- [x] AC-03: All usage, streaming, proxy, quality, governance, and `wellman check` checks pass cleanly.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 60/100 |
| Complexity | L |
| Estimated effort | 63 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
