# Ticket 295: Release verifier expects GLM 5.4 as the representative Z.AI route model

- **ID**: ticket-295
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-11

## Goal and scope

After ticket-294 (#309) made GLM 5.4 the default Z.AI model for every route, `scripts/verify-release-package.py` still pinned `EXPECTED_ROUTE_MODEL = "glm-5.3"`, so the isolated-wheel route check failed with ROUTE_CONTRACT_DRIFT. The representative routes now expect `glm-5.4`.

## Acceptance criteria

- [x] AC-01: Scope is approved by a human owner (owner decision 2026-12-11, follow-up of ticket-294).
- [x] AC-02: `scripts/tests/test_release_package.py` passes (6 passed).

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
| Estimated effort | 52 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
