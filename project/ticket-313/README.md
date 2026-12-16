# Ticket 313: Exclude retired D1 tags from SubLLM decisions and local fallback selection

- **ID**: ticket-313
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-16

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION under the user request to retire d1:3b across the ecosystem and use OQLLM. Remove obsolete model resolution and prevent stale upstream advertisements from selecting it. Keep the public rollback constant compatible with the supported decision role.

## Acceptance criteria

- [ ] AC-01: The SDK rejects retired requests before I/O, typed and native proxy routes return 410, and a stale model catalog cannot make it eligible for selection.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 64/100 |
| Complexity | L |
| Estimated effort | 72 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
