# Ticket 269: Add goal.yaml for governed release lifecycle

- **ID**: ticket-269
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-07

## Goal and scope

Add canonical `goal.yaml` for `subactor-subllm` (linked to GitHub issue
`subactor/subllm#283`), tracking `VERSION` and `pyproject.toml:version` with
`governance.delivery.require_goal_a: true`, clearing Wellman `PYTHON-GOAL-001`.

## Acceptance criteria

- [x] AC-01: `python_pack_checker.check_python_pack` reports 0 errors and 0
  warnings (`PYTHON-GOAL-001` / `PYTHON-GOAL-002` clear).
- [x] AC-02: `./project/governance-check.sh` passes cleanly.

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
| Estimated effort | 48 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
