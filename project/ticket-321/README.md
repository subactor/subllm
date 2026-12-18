# Ticket 321: Stop closing file descriptors that belong to other threads

- **ID**: ticket-321
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-18

## Goal and scope

`health.py` closed its lock descriptor twice on every normal call. Between the
two calls another thread can open a file or socket with the same number, and
the second call then closes that one. CI showed the effect: a plain text file
returned binary data in a test with six threads.

`adaptive.py`, `interaction_store.py` and `kpi_usage.py` opened and closed the
SQLite file before connecting. On POSIX systems, closing any descriptor of a
file drops all record locks the process holds on it, so another process could
write during an open transaction.

## Acceptance criteria

- [x] AC-01: The health store closes its lock descriptor exactly once.
- [x] AC-02: Preparing an existing database keeps the locks held by the process.
- [x] AC-03: New lock and database files still get mode 0600.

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
| Estimated effort | 60 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
