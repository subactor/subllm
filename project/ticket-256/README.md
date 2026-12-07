# Ticket 256: Add exponential cooldown backoff on repeated provider failures (#265)

- **ID**: ticket-256
- **Owner**: agent:gemini
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Reduce 60-second thrashing on persistently failing providers (for example repeated `http_429` or `timeout` errors) in `src/subllm/health.py`:
1. In `record_failure`, double transient cooldown windows per consecutive failure beyond `failure_threshold`, capped at `max(cooldown_seconds, uncredited_cooldown_seconds)`.
2. In `order_with_last_resort`, prefer transiently cooling providers with fewer `consecutive_failures` ahead of heavily failing ones while preserving declared priority order when failure counts are tied.

## Acceptance criteria

- [x] AC-01: `record_failure` preserves exact `cooldown_seconds` on initial threshold hit and doubles on consecutive transient failures up to the configured cap, resetting cleanly on `record_success`.
- [x] AC-02: `order_with_last_resort` probes transiently cooling providers with fewer consecutive failures first while keeping tie priority order intact.
- [x] AC-03: `pytest tests/test_health.py tests/test_proxy.py tests/test_runtime_profile.py`, `./project/governance-check.sh`, and `wellman check` pass in the ticket-256 worktree.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
