# Ticket 253: Use short /tmp socket dir for forkserver test to avoid AF_UNIX path too long

- **ID**: ticket-253
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-07
- **Authorization**: `SESSION_EXECUTION_AUTHORIZATION` granted by owner directive (`"kontynuuj"`) to resolve the OneDev `onedev/local-verify` blocker observed on `subactor/subllm#262` and `#263`.

## Goal and scope

On OneDev local verification (`ifuri-onedev-pr-executor-2`), `tests/test_usage_indexes.py::test_sqlite_child_does_not_inherit_a_parent_thread_gate[forkserver]` failed with `OSError: AF_UNIX path too long` at `multiprocessing/forkserver.py:149` because the container's `TMPDIR` / worktree tempdir exceeded Linux's 107-byte UNIX domain socket path limit.

Add `_ensure_short_mp_tempdir()` in `tests/test_usage_indexes.py` so `forkserver` binds its listener socket inside a short `/tmp/subllm-mp-*` directory (cleaned up via `multiprocessing.util.Finalize`) whenever the current multiprocessing/tempdir path exceeds `max_len` (60 chars), without touching runtime production code.

## Acceptance criteria

- [x] AC-01: `test_sqlite_child_does_not_inherit_a_parent_thread_gate[forkserver]` passes even when `TMPDIR` is a 95-character path.
- [x] AC-02: Unit test verifies `_ensure_short_mp_tempdir()` replaces an overly long tempdir and leaves a short tempdir untouched.
- [x] AC-03: `pytest tests/test_usage_indexes.py`, linter, `./project/governance-check.sh`, and `onedev/local-verify` pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
