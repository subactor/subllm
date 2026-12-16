# Ticket 312: Recover the last healthy text route after an invalid reply

- **ID**: ticket-312
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-16

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION covers continuing the repair of Heyasa autonomy. STARTER-053 follows the live OQLLM failure recorded under STARTER-051. One invalid text response kept the last healthy provider unavailable to unrelated requests for the full observation lifetime.

## Acceptance criteria

- [ ] AC-01: After the minimum cooldown allow one coordinated real text request when the provider is confirmed healthy and ordinary routes are exhausted. Keep quality rejection, account restrictions, structured formats, model class, priority and request budgets intact. Test recovery, concurrency and failure cases offline.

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
