# Ticket 315: Keep OQLLM Omni decisions on the requested native model without text substitution

- **ID**: ticket-315
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-16

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION under the user request to retire d1:3b across the ecosystem and use OQLLM. Bind typed Omni decisions on both OQLLM decision paths to the requested native model. A live d1-omni:2b request returned a d1:2b answer on a text-only node.

## Acceptance criteria

- [ ] AC-01: Resolve OQLLM roles consistently in the SDK and proxy, select Omni for D1 audio, preserve caller attribution and do not downgrade a missing Omni model to a text or remote provider. Preserve existing non-Omni text routing.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 56/100 |
| Complexity | M |
| Estimated effort | 57 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
