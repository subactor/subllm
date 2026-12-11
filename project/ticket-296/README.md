# Ticket 296: Credential template names GLM 5.4 as the Z.AI Coding Plan default model

- **ID**: ticket-296
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-11

## Goal and scope

Follow-up to ticket-294 (#309), which made GLM 5.4 the default Z.AI model. It was kept out of #309 to stay within the 15-file budget. The generated credential template still described the Z.AI Coding Plan key as unlocking `glm-5.3`; it now names `glm-5.4`.

## Acceptance criteria

- [x] AC-01: Scope is approved by a human owner (owner decision 2026-12-11).
- [x] AC-02: Template tests pass (`tests/test_credential_store.py`: 24 passed).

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
