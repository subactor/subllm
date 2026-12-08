# Ticket 274: enforce local_only and offline policy across proxy generative endpoints

- **ID**: ticket-274
- **Owner**: antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08

## Goal and scope

Implements `semcod/planfile#374` (`LLM-002`): enforce a unified `local_only` / `offline` policy across all HTTP proxy generative endpoints (`/v1/chat/completions`, `/api/chat`, `/api/generate`) and direct model execution (`_complete_model_direct` / `_build_model_resolved_routes`), so invalid `offline` values are rejected with HTTP 400 and unavailable or non-local models fail closed with HTTP 503 `LOCAL_MODEL_UNAVAILABLE` and zero remote credential lookups or cloud/CLI calls.

## Acceptance criteria

- [x] AC-01: Resolve `execution_mode` (`offline` boolean validation + server `local_only` policy) consistently across `/v1/chat/completions`, `/api/chat`, `/api/generate`, and direct catalog routes before provider selection.
- [x] AC-02: Separate unknown local tags (`LOCAL_MODEL_UNAVAILABLE`), explicit non-local catalog/route blocks (`local_only_blocked`), and explicit local `application/function` routes without falling back to `subactor-proxy/chat` or cloud/CLI providers.
- [x] AC-03: Report effective policy in `/health`, `/v1/ai/capabilities`, response headers (`X-Subactor-Execution-Policy`), and structured `LOCAL_MODEL_UNAVAILABLE` error bodies.
- [x] AC-04: Add offline regression tests covering `is_upstream_ollama_alive=False`, `offline=true`, invalid `offline`, `SUBLLM_EXECUTION_MODE=local_only`, streaming + non-streaming routes, and direct catalog filtering; pass `pytest`, `ruff`, `compileall`, `build`, and governance checks.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 36/100 |
| Complexity | M |
| Estimated effort | 37 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
