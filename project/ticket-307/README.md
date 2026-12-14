# Ticket 307: Fix ruff import sorting and line length in split policy_config modules

- **ID**: ticket-307
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-14
- **Authorization**: SESSION_EXECUTION_AUTHORIZATION (continuation to resolve CI ruff findings from `subactor/subllm#320`)

## Goal and scope

Resolve the 6 `ruff check` findings (`I001` import sorting and `E501` line length > 120) introduced in `src/subllm/policy_config.py`, `src/subllm/policy_config_types.py`, and `src/subllm/policy_config_validators.py` while keeping all modules `<= 300` lines and every function `CC <= 14`.

## Acceptance criteria

- [x] AC-01: `python -m ruff check --no-respect-gitignore src tests integration` exits 0 with zero errors.
- [x] AC-02: `python -m compileall -q src tests integration` and targeted `pytest` suites pass with zero failures.
- [x] AC-03: `./project/governance-check.sh` passes with 0 errors and all modules remain `<= 300` lines with `CC <= 14`.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
