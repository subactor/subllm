# Ticket 272: Enforce schema contract and bounded reads on raw upstream proxy forwarding

- **ID**: ticket-272
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08

## Goal and scope

Fix raw local upstream forwarding in `src/subllm/proxy_forward.py` and `src/subllm/proxy.py` (tracking `semcod/planfile#375`, LLM-003):
- Normalize and freeze `response_format` and native Ollama `format` (`"json"` or JSON Schema object) once before dispatch so catalog routes and raw local upstream forwarding enforce the same contract.
- Replace unbounded `resp.read()` / `exc.read()` in `_forward_upstream()` with bounded chunked reading (`MAX_UPSTREAM_RESPONSE_BYTES`, `MAX_UPSTREAM_ERROR_BYTES`) checking `Content-Length` upfront and aborting cleanly without unbounded buffering.
- Validate non-streaming and streaming forwarded inference responses against the frozen JSON / schema contract and completion termination rules before returning HTTP 200, returning typed HTTP 502 errors without cloud fallback or content leakage.
- Add comprehensive offline tests in `tests/test_proxy_forward_usage.py`.

## Acceptance criteria

- [x] AC-01: Freeze OpenAI `response_format` and native Ollama `format` once in `do_POST()` and enforce them across both routed completions and raw `_forward_upstream()` paths.
- [x] AC-02: Enforce byte bounds before full allocation on upstream success bodies, error bodies, and streamed responses.
- [x] AC-03: Validate non-streaming and streaming upstream responses (JSON syntax, duplicate keys, non-finite constants, completion termination, schema conformance) with typed errors and zero content leakage.
- [x] AC-04: Add offline regression tests covering schema mismatch, oversized success/error/stream bodies, invalid/incomplete streams, and parity between catalog and unmanaged local tags; pass `pytest`, `ruff`, `compileall`, `build`, and governance checks.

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
| Estimated effort | 62 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
