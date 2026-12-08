# Ticket 273: fix B904 raise-from-None in proxy_forward read_bounded_body

- **ID**: ticket-273
- **Owner**: antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08

## Goal and scope

Fix Ruff `B904` lint failure in `src/subllm/proxy_forward.py` (`read_bounded_body`) introduced during PR #287 (`ticket-272`) by handling the 0-arg `stream.read()` fallback outside the `except TypeError:` handler so `CI` (`./scripts/verify`) passes cleanly on Python 3.11-3.13.

## Acceptance criteria

- [x] AC-01: Deduplicate and un-nest the `stream.read()` `TypeError` fallback in `src/subllm/proxy_forward.py` (`read_bounded_body`) so Ruff `B904` is resolved.
- [x] AC-02: Pass `ruff check --no-respect-gitignore src tests integration`, `compileall`, `pytest`, `build`, and governance checks.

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
