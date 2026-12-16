# Ticket 311: Recover timed-out models after provider cooldown

- **ID**: ticket-311
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-16

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION covers the request to fix stalled Heyasa autonomy. STARTER-052 follows the OQLLM incident in STARTER-051. Handle the case where a provider has recovered from a timeout but a cached model timeout still prevents a real request. Preserve the active cooldown and authorization policy.

## Acceptance criteria

- [ ] AC-01: When no ordinary route remains, an eligible timed-out model on a recovered provider can serve the next real request. Preserve class, format, priority, active cooldowns, refusal records and attempt limits. Verify locally with isolated tests.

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
