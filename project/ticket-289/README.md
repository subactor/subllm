# Ticket 289: Lease the CometAPI gateway key from Lockerless

- **ID**: ticket-289
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-10

## Goal and scope

In Lockerless credential mode subllm leased keys only for six built-in providers, so a CometAPI
custom provider (oqllm gateway, e.g. `deepseek-v4.1-flash-1017`) never received `COMETAPI_API_KEY`.
Lease it from Lockerless as `api.cometapi.com` or `cometapi` (oqllm's entry name).

## Acceptance criteria

- [x] AC-01: `COMETAPI_API_KEY` is leased fail-closed from Lockerless under either entry name, at most once.
- [ ] AC-02: Governance and Wellman checks pass.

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
