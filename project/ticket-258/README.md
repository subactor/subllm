# Ticket 258: Fix ruff checks on test_credential_env and preserve local OLLAMA_API_KEY in lockerless mode

- **ID**: ticket-258
- **Owner**: agent:gemini
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Fix CI `ruff` lint regressions introduced on `main` (`tests/test_credential_env.py` `SIM300` and `E501`) and keep local `OLLAMA_API_KEY` intact when `SUBLLM_CREDENTIAL_SOURCE=lockerless` in `src/subllm/credential_env.py`:
1. Scope `_overlay_authoritative_credentials` in `lockerless` mode to `_LOCKERLESS_MANAGED_CREDENTIAL_NAMES` (the 6 cloud API providers leased from Lockerless) so `OLLAMA_API_KEY` from the local process/environment is preserved for `resolver.py` and `available_provider_order()`.
2. Fix `SIM300` (`assert ... == CURSOR_API_KEY_ENV`) and wrap the two >120-char mock response lines in `tests/test_credential_env.py`, and verify `OLLAMA_API_KEY` preservation alongside stale cloud-key stripping.

## Acceptance criteria

- [x] AC-01: `ruff check --no-respect-gitignore src tests integration` passes with 0 errors.
- [x] AC-02: `SUBLLM_CREDENTIAL_SOURCE=lockerless` overwrites/strips stale managed cloud API keys while preserving local `OLLAMA_API_KEY`.
- [x] AC-03: `pytest tests/test_credential_env.py tests/test_client.py tests/test_health.py tests/test_proxy.py tests/test_runtime_profile.py`, `scripts/check-docs-report.py`, `scripts/check-logs.py`, `./project/governance-check.sh`, and `wellman check` pass in `ticket-258`.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
