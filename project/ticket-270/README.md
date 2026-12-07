# Ticket 270: Validate proxy JSON object bodies strictly before route dispatch

- **ID**: ticket-270
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-07

## Goal and scope

Harden `SubLLMProxyHandler._read_json()` and `SubLLMProxyHandler.do_POST()` in `src/subllm/proxy.py` (tracking `semcod/planfile#382`) so every POST route—including `/v1/speech/*`, `/v1/decide*`, `/v1/chat/completions`, `/api/chat`, `/api/generate`, `/api/show`, and upstream forward routes—enforces strict UTF-8 and JSON object validation before any `.get()` or handler dispatch, eliminates `None` vs JSON `null` sentinel ambiguity, rejects duplicate JSON keys and non-finite constants (`NaN`/`Infinity`) without leaking request content, and rejects incomplete bodies. Add comprehensive unit and HTTP boundary/fuzz regression tests in `tests/test_proxy.py`.

## Acceptance criteria

- [x] AC-01: `_read_json()` reuses `parse_strict_json_object` with explicit byte bounds and incomplete-body checks so JSON `null`, duplicate keys, non-finite numbers (`NaN`/`Infinity`/`-Infinity`), bad UTF-8, and non-object JSON always return typed HTTP 400 (`INVALID_REQUEST` / `PROXY-001`) with zero prompt/credential leakage.
- [x] AC-02: `do_POST()` checks `isinstance(payload, Mapping)` before `/v1/speech/*` and every inference/forward route so zero backend dispatches occur on malformed inputs, and subsequent valid requests succeed normally.
- [x] AC-03: Regression tests in `tests/test_proxy.py` plus full `pytest`, `ruff check src tests`, `python3 -m compileall -q src tests`, `python3 -m build --no-isolation`, `./project/governance-check.sh`, and `wellman check` pass.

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
