# Ticket 271: Fix Python 3.11 deep-nesting assertion in test_proxy

- **ID**: ticket-271
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-07

## Goal and scope

Make the deeply nested JSON array case in `tests/test_proxy.py::test_strict_post_json_matrix_returns_typed_400_without_backend_dispatch` compatible with both Python 3.11 (where `json.loads` raises `RecursionError` -> `PROXY-001`) and Python 3.12+ (where iterative `json.loads` parses `list` -> `INVALID_REQUEST`).

## Acceptance criteria

- [x] AC-01: Deep-nesting case accepts both `INVALID_REQUEST` and `PROXY-001` typed HTTP 400 codes while preserving strict assertions for all other cases.
- [x] AC-02: `tests/test_proxy.py`, `ruff check src tests`, `python3 -m compileall -q src tests`, and `./project/governance-check.sh` pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 48/100 |
| Complexity | M |
| Estimated effort | 44 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
