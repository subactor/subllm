# Ticket 260: Use procache-safe private cache dir in test_proxy_catalog_cache

- **ID**: ticket-260
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Prevent all 17 tests in `tests/test_proxy_catalog_cache.py` from failing when pytest runs under a repo-local `TMPDIR` (such as `wellman` `repository-test-isolation-v1`) whose ancestor directories (such as the shared workspace parent) have group-write bits (`0o022`) without a sticky bit, causing `procache.http.CachedHTTPReads.shared` to reject `tmp_path` (`Fixes #272`).

## Acceptance criteria

- [x] AC-01: Update `private_cache` in `tests/test_proxy_catalog_cache.py` to detect unsafe non-sticky writable ancestors via `_has_unsafe_procache_ancestor` and allocate a `0o700` `tempfile.TemporaryDirectory` under a sticky temporary directory when needed, cleaning it up automatically on fixture teardown.
- [x] AC-02: Preserve per-test `SUBACTOR_PROCACHE_PATH` and `SUBLLM_MODEL_CATALOG_CACHE_TTL` isolation and `proxy._catalog_reader.cache_clear()` without modifying production code under `src/subllm/`.
- [x] AC-03: Add regression test `test_private_cache_dir_falls_back_when_ancestor_is_group_writable` and pass `pytest -q tests/test_proxy_catalog_cache.py` both normally and with repo-local `TMPDIR`, `ruff check`, `./project/governance-check.sh`, and `wellman check`.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
