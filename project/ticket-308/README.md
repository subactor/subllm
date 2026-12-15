# Ticket 308: Make the Lockerless API timeout configurable and raise its default in SubLLM credential lease

- **ID**: ticket-308
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-15

## Goal and scope

`oqllm-deepseek-1017-probe.service` fails with 502 because
`subllm-provider-proxy` (127.0.0.1:11435) cannot lease provider keys:
`subllm.errors.CredentialFileError: lockerless API GET /api/v1/secrets failed:
The read operation timed out`. The Lockerless API is reachable (unauthenticated
request answers 401 in ~1 s), but `_lockerless_request_json` hardcodes
`timeout=5.0`, and the authenticated inventory fetch exceeds that under
current conditions.

Make the per-call timeout configurable via
`SUBLLM_LOCKERLESS_HTTP_TIMEOUT` (positive seconds) and raise the default to
30 s. Malformed values fail closed with `CredentialFileError`. The variable is
added to `POLICY_ENV_NAMES` so it survives subprocess/merged-environment
filtering.

## Session execution authorization

The user repeatedly requested continued execution ("wyoknaj"/"kontynuuj") and
selected repairing the remaining failed units; recorded here as
SESSION_EXECUTION_AUTHORIZATION for this bounded fix.

## Acceptance criteria

- [x] AC-01: `_lockerless_request_json` uses the configured timeout; default is `DEFAULT_LOCKERLESS_HTTP_TIMEOUT` (30 s).
- [x] AC-02: `SUBLLM_LOCKERLESS_HTTP_TIMEOUT` is passed by `load_lockerless_environment` and is an allowed policy env name.
- [x] AC-03: Invalid values (0, negative, non-numeric, inf, nan) raise `CredentialFileError`.
- [x] AC-04: `pytest tests/test_credential_env.py` and `ruff check` pass.

## Verification

- `python -m pytest tests/test_credential_env.py` — 28 passed.
- `ruff check src/subllm/credential_env.py tests/test_credential_env.py` — All checks passed.
- `./project/governance-check.sh` — GOV-PASS (1 pre-existing unowned-paths warning).

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
