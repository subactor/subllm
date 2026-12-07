# Ticket 265: Make gzip payloads deterministic in test_code_context

- **ID**: ticket-265
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Pass `mtime=0` to `gzip.compress` and explicit deterministic parametrize `ids=['plain-bytes', 'truncated-gzip', 'trailing-bytes']` in `test_invalid_or_truncated_extraction_fails_closed` inside `tests/test_code_context.py` so parallel `pytest-xdist` workers collect identical node IDs across 1-second boundaries (`Fixes #277`).

## Acceptance criteria

- [x] AC-01: Pass `mtime=0` to both `gzip.compress` calls and set `ids=['plain-bytes', 'truncated-gzip', 'trailing-bytes']` on `@pytest.mark.parametrize` for `test_invalid_or_truncated_extraction_fails_closed` in `tests/test_code_context.py` (`Fixes #277`).
- [x] AC-02: Verify `pytest -q tests/test_code_context.py` passes and two independent `pytest --collect-only -q tests/test_code_context.py` runs across a 1.1-second gap produce identical collected node IDs.
- [x] AC-03: Pass `ruff check` on `tests/test_code_context.py` and `./project/governance-check.sh`.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
