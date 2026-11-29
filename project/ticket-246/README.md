# Ticket 246: Observe verified gateway response IDs on SubLLM decision calls

- **ID**: ticket-246
- **Owner**: agent:codex
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-11-29

## Goal and scope

Allow a decision caller to supply an opaque attempt ID and read the HTTP status and gateway receipt associated with that one exchange, including an HTTP rejection.

## Acceptance criteria

- [x] AC-01: Only the opt-in call sends the validated request ID.
- [x] AC-02: Transport evidence comes from this response and remains distinct from its JSON body.
- [x] AC-03: HTTP failures preserve their status and receipt, and missing or invalid receipt headers remain unconfirmed.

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
