# Ticket 318: Preserve explicit reasoning effort for OpenRouter chat requests

- **ID**: ticket-318
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-18

## Goal and scope

PLF-37274 / #334. Preserve validated reasoning_effort on explicit OpenRouter chat calls. Translate it to OpenRouter's documented reasoning.effort and retain generation limits. SESSION_EXECUTION_AUTHORIZATION covers implementation and local transport tests.

## Acceptance criteria

- [x] AC-01: Preserve an explicit HTTP reasoning effort on OpenRouter and reject invalid or unsupported overrides without dispatch.
- [x] AC-02: Confirm the outgoing worker JSON includes reasoning.effort and preserves the output cap.
- [x] AC-03: Run the runtime profile and route regression tests without credentials or network inference.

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
| Estimated effort | 54 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
