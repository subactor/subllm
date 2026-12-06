# Ticket 250: feat(cli): add llm-account-hub multi-account rotation for CLI transports

- **ID**: ticket-250
- **Owner**: agent:agy
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-06

## Goal and scope

`SESSION_EXECUTION_AUTHORIZATION`: owner selected integrating `llm-account-hub` account
profile rotation (`prototypowanie`, `sapletta`, `softreck`, `test` alongside `default`)
for CLI subscription transports (`agy-cli`, `claude-cli`, `codex-cli`, `cursor-cli`)
in `subactor/subllm` (`:11435`).

Add `src/subllm/cli_accounts.py` with bounded cooldown tracking and strict `HOME`/`XDG_*`/
`CLAUDE_CONFIG_DIR`/`CODEX_HOME` isolation per hub account, wire optional `account_env`
through `agy_cli`, `claude_cli`, `codex_cli`, `cursor_cli`, and `client_routes._invoke_route()`,
and expose non-secret `account_hub` status in `/health` when configured.

## Acceptance criteria

- [x] AC-01: Unset `SUBLLM_ACCOUNT_HUB_HOMES` preserves exact existing single-default behavior and `/health` payload.
- [x] AC-02: Invalid `SUBLLM_ACCOUNT_HUB_HOMES`, account IDs, duplicates, traversal paths, empty slot resolution, or invalid cooldowns fail closed with `SUBLLM-ACCOUNT-HUB-CONFIG`.
- [x] AC-03: Hub slots receive only isolated `HOME`, `XDG_*`, and transport-specific config dirs with zero secret leakage, and rotate/cooldown cleanly on `-HTTP-429` and `-FAILED` while re-raising non-account errors immediately.
- [x] AC-04: `ruff check`, `pytest`, `./project/governance-check.sh`, and `wellman check` pass with 0 errors.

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
| Estimated effort | 69 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
