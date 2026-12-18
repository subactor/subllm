# Ticket 319: Preserve partitioned worker requests without a provider field

- **ID**: ticket-319
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-18

## Goal and scope

PLF-37323 / #337. Restore compatibility for worker requests without the provider key after #336. SESSION_EXECUTION_AUTHORIZATION covers the source patch and existing regression tests.

## Acceptance criteria

- [x] AC-01: Reproduce and correct the worker regression detected in CI.
- [x] AC-02: Retain the OpenRouter reasoning setting and output cap in a synthetic GitEv HTTP test.
- [x] AC-03: Verify the affected worker and request profile modules.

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
