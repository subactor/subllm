# Ticket 303: Fix ruff I001 import spacing in provider_order.py to restore green main CI

- **ID**: ticket-303
- **Owner**: tom-sapletta-com
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-13

## Goal and scope

Fix `ruff` `I001` import block trailing blank-line formatting in `src/subllm/provider_order.py` so `scripts/verify` and `main` CI pass cleanly.

## Acceptance criteria

- [x] AC-01: Remove extra blank line after the import block in `src/subllm/provider_order.py` so `ruff check` passes with 0 errors.
- [x] AC-02: Local verification checks (`ruff`, `compileall`, `scripts/check-docs-report.py`, `scripts/check-logs.py`, `governance-check.sh`) pass cleanly.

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
