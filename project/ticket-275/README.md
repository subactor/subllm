# Ticket 275: preserve native Ollama options on registered local models

- **ID**: ticket-275
- **Owner**: antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08

## Goal and scope

Implements `semcod/planfile#377` (`LLM-005`): separate native Ollama controls (`num_ctx`/`context_size`, `top_k`, `repeat_penalty`) from OpenAI-compatible sampling controls, allow native Ollama endpoints (`/api/chat`, `/api/generate`) to apply them on registered local models (`ollama`/`minis`) via the native Ollama chat payload instead of rejecting or silently dropping them, and return a typed capability error naming the effective provider/transport when a non-Ollama route is selected.

## Acceptance criteria

- [x] AC-01: Separate `_OPENAI_SAMPLING_PARAMETERS` from `_OLLAMA_NATIVE_PARAMETERS` in `runtime_profile.py` and allow `ollama_parameter_scope(..., allow_native_controls=True)` from native Ollama endpoints.
- [x] AC-02: Enforce transport capability validation in `apply_request_parameters(route)` and translate native controls into Ollama `/api/chat` `options` in `openai_worker.py` and `stream_worker.py` without silent drops or implicit raw fallback.
- [x] AC-03: Report applied parameter names in `X-Subactor-Applied-Parameters` and name effective provider/transport in `SUBLLM-PARAMETERS-UNSUPPORTED` errors.
- [x] AC-04: Add offline regression tests comparing registered local models (`qwen2.5:1.5b`) and unmanaged local aliases (`fixture-local:4b`) with `options.num_ctx`/`top_k`/`repeat_penalty`, plus non-Ollama transport rejection; pass `pytest`, `ruff`, `compileall`, `build`, and governance checks.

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
