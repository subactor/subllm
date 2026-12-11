# Ticket 293: Supervisor assessment prefers Z.AI GLM 5.4 with GLM 5.3 as the Z.AI fallback

- **ID**: ticket-293
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-10

## Goal and scope

The owner asked (2026-12-10) to run the autonomy supervisor on GLM 5.4. z.ai serves `glm-5.4` on the coding plan
(verified with a lockerless-leased key), but the subllm catalog did not know it, so neither the policy nor the route could select it.

- `glm-5.4` is a Z.AI-only catalog model (wire `glm-5.4`); OpenRouter was not verified and is not listed.
- `supervisor/assessment` puts Z.AI GLM 5.4 first, with GLM 5.3 as the Z.AI fallback ahead of GLM 5.3 Flash.
  All other routes are unchanged.

## Acceptance criteria

- [x] AC-01: Scope is approved by a human owner (owner request 2026-12-10).
- [x] AC-02: `supervisor/assessment` resolves Z.AI `glm-5.4` first and `glm-5.3` second.
- [x] AC-03: Other routes (e.g. `supervisor/delegation`) keep GLM 5.3 and never list GLM 5.4.
- [x] AC-04: Tests that pinned the assessment route to GLM 5.3 now expect GLM 5.4 first (scope extended to them); full suite 2018 passed.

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
