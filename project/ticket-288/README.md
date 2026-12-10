# Ticket 288: Decision model warmup loads d1 through native System One because Ollama rejects generate for decision models

- **ID**: ticket-288
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-10

## Goal and scope

`warmup()` loaded the decision model with `/api/generate` and an empty prompt. Ollama rejects that for decision-capability models (HTTP 400 "\"d1:3b\" does not support generate"), so `/v1/decide/warmup` never worked against the real d1:3b. The model is now loaded with one native System One `noul` question on `/v1/systemone`. A response with no answer raises `DecisionError`. `load_duration_ms` is reported when Ollama provides it and is `null` otherwise.

## Acceptance criteria

- [x] AC-01: `tests/test_decisions.py`: native request shape, `load_duration` present or absent, invalid response.
- [x] AC-02: Live against the .212 Ollama: cold load 24.5 s, warm 0.5–0.6 s, HTTP 200. Before the fix: HTTP 400.
- [x] AC-03: Full suite 2000 passed, 4 skipped. `./project/governance-check.sh`: GOV-PASS.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 52/100 |
| Complexity | M |
| Estimated effort | 51 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
