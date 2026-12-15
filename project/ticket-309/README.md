# Ticket 309: Decouple policy env reads from Lockerless lease and return 503 on CredentialFileError in proxy

- **ID**: ticket-309
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-15

## Goal and scope

When `SUBLLM_CREDENTIAL_SOURCE=lockerless` is active, non-secret policy readers
(`_execution_with_environment`, `resolve_attempt_timeout`, `default_postgres_dsn`,
and `provider_order` with explicit `SUBLLM_PROVIDER_ORDER`) called
`merged_environment()`, which triggered remote Lockerless HTTPS inventory/lease
requests even though Lockerless only supplies provider API keys. In addition,
`SubLLMProxyHandler` left `CredentialFileError` unhandled, dropping client
connections without an HTTP response instead of returning HTTP `503`.

Decouple non-secret policy/DSN/explicit-order environment reads from
Lockerless lease calls and map `CredentialFileError` in `SubLLMProxyHandler`
(`_handle_contract_error`, `do_GET`, `do_POST`) to structured HTTP `503`
(`CREDENTIAL_SOURCE_UNAVAILABLE`).

## Acceptance criteria

- [x] AC-01: `load_policy_config()` and `resolve_attempt_timeout()` read policy settings without triggering `load_lockerless_environment()` when `SUBLLM_CREDENTIAL_SOURCE=lockerless`.
- [x] AC-02: `default_postgres_dsn()` and explicit `provider_order()` do not call `load_lockerless_environment()` when `SUBLLM_CREDENTIAL_SOURCE=lockerless`.
- [x] AC-03: `SubLLMProxyHandler` returns HTTP `200` on `GET /health` without Lockerless access and HTTP `503` (`CREDENTIAL_SOURCE_UNAVAILABLE`) instead of dropping connections when `CredentialFileError` occurs.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 64/100 |
| Complexity | L |
| Estimated effort | 66 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
