# Ticket 267: Fix two-wave barrier timeout flake in test_completion_audit

- **ID**: ticket-267
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Eliminate the intermittent 10-second `threading.Barrier` timeout / `BrokenBarrierError` flake in `tests/test_completion_audit.py::test_concurrent_requests_never_cross_references` under parallel CI CPU load by running two explicit 4-thread waves with a fresh `threading.Barrier(4, timeout=30)` per wave (`Fixes #271`).

## Acceptance criteria

- [x] AC-01: Update `test_concurrent_requests_never_cross_references` in `tests/test_completion_audit.py` to execute two explicit 4-thread waves using a fresh `threading.Barrier(4, timeout=30)` per wave (`Fixes #271`).
- [x] AC-02: Abort the active wave barrier in an exception handler on non-barrier errors so peer threads fail fast instead of stalling until timeout, while preserving all 8-request isolation assertions without modifying production code.
- [x] AC-03: Pass `pytest -q tests/test_completion_audit.py` across 3 consecutive runs, `ruff check --no-respect-gitignore tests/test_completion_audit.py`, and `./project/governance-check.sh`.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
