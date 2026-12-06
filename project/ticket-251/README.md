# Ticket 251: fix(cli): scope non-quota CLI account cooldowns per model

- **ID**: ticket-251
- **Owner**: agent:agy
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-06

## Goal and scope

`SESSION_EXECUTION_AUTHORIZATION`: during live E2E verification of `ticket-250`, a
cross-provider fallback failure (`claude-sonnet-5` failing on `agy-cli` with
`SUBLLM-AGY-FAILED`) put all `agy-cli` account slots into a 60s global cooldown, blocking
healthy `gemini-4-hydrogen-medium` requests on those accounts.

Scope `-FAILED` cooldowns in `src/subllm/cli_accounts.py` per `(transport, slot_id, model)`
when `model` is passed from `client_routes._invoke_route()`, while keeping `-HTTP-429`
quota cooldowns account-wide per `(transport, slot_id)`, and report non-empty
`model_cooled_down` in `account_hub_status()`.

## Acceptance criteria

- [x] AC-01: `-FAILED` on one model puts slots into `model_cooled_down` without poisoning unrelated models on the same `(transport, slot_id)`.
- [x] AC-02: `-HTTP-429` quota exhaustion remains account-wide across models on that `(transport, slot_id)`.
- [x] AC-03: Existing and new rotation tests, `ruff check`, `./project/governance-check.sh`, and `wellman check` pass with 0 errors.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 52/100 |
| Complexity | M |
| Estimated effort | 54 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
