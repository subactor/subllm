# Ticket 257: Support fail-closed Lockerless credential leases via SUBLLM_CREDENTIAL_SOURCE=lockerless (#265)

- **ID**: ticket-257
- **Owner**: agent:gemini
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Add a fail-closed `lockerless` credential source (`SUBLLM_CREDENTIAL_SOURCE=lockerless`) in `src/subllm/credential_env.py` (Closes #265):
1. Discover stored/granted LLM provider secrets (`api_key` field) via `GET /api/v1/secrets` and lease active provider API keys via `POST /api/v1/secrets/{name}/lease`, caching leases per token/config until shortly before expiry (`clear_lockerless_cache()` for deterministic reset).
2. Authenticate via `SUBLLM_LOCKERLESS_TOKEN` or a private (`0600`) Lockerless credentials file (`SUBLLM_LOCKERLESS_CREDENTIALS_FILE` or `~/.config/lockerless/credentials.json`), enforcing HTTPS on non-loopback origins and blocking HTTP redirects via `_NoRedirect`.
3. Fail closed with `CredentialFileError` on missing/insecure config, invalid TTL/URL, redirects, transport errors, HTTP errors, or malformed/empty leases, while stripping any stale process credentials in `merged_environment`.

## Acceptance criteria

- [x] AC-01: `SUBLLM_CREDENTIAL_SOURCE=lockerless` leases declared LLM provider keys via `/api/v1/secrets` and `/api/v1/secrets/{name}/lease`, caches until expiry, and strips stale process credentials in `merged_environment`.
- [x] AC-02: Configuration, TLS/loopback, redirect, HTTP status, and malformed lease failures raise `CredentialFileError` fail-closed without falling back to ambient environment variables.
- [x] AC-03: `pytest tests/test_credential_env.py tests/test_health.py tests/test_proxy.py tests/test_runtime_profile.py`, `./project/governance-check.sh`, and `wellman check` pass in the ticket-257 worktree.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
