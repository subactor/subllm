# Ticket 247: Keep the usage journal WAL open across overlapping writers

- **ID**: ticket-247
- **Owner**: agent:codex
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-11-29

## Goal and scope

Keep the WAL open across concurrent private journal commits and release it when the burst drains.

## Acceptance criteria

- [x] AC-01: Preserve independent usage commits and capture references during a concurrent burst.
- [x] AC-02: Preserve the existing FIFO admission deadline, process isolation and idle connection cleanup.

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
