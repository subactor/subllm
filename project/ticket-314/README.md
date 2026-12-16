# Ticket 314: Exclude tagged D1 3B aliases from SubLLM routing and model selection

- **ID**: ticket-314
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-16

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION under the user request to retire d1:3b across the ecosystem and use OQLLM. Close the tagged alias gap discovered while migrating TRIZ. Stop registry-qualified or quantized tags of the retired family before any model selection or dispatch.

## Acceptance criteria

- [ ] AC-01: Reject d1-3b:latest and registry-tagged 3B aliases, keep 2B and unrelated names available, and verify without sending requests to a real 3B runtime.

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
