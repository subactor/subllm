# Ticket 249: Let claude-cli transport use a configured Claude config dir

- **ID**: ticket-249
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-04

## Goal and scope

`SESSION_EXECUTION_AUTHORIZATION`: the owner chose (in session) to expose the Claude
login used by the `claude2` alias (`CLAUDE_CONFIG_DIR=~/.claude2 claude`) as the
`claude-cli` model behind oqllm.com, so other mesh machines can send prompts to it.

`cli_common.child_environment()` strips `CLAUDE_CONFIG_DIR`, so the transport always
used the default `~/.claude` login. Add an optional operator setting
`SUBLLM_CLAUDE_CONFIG_DIR`: when set to an existing absolute directory (`~` expanded),
`claude_cli` passes only `CLAUDE_CONFIG_DIR` to the child via a new
`run_cli(extra_env=...)`. Unset keeps today's behaviour; an invalid value fails closed
before the CLI runs. No secret is read or forwarded. Deployment is a separate step.

## Acceptance criteria

- [x] AC-01: With `SUBLLM_CLAUDE_CONFIG_DIR` unset the child gets no `CLAUDE_CONFIG_DIR` (an inherited one is still stripped).
- [x] AC-02: With it set to an existing absolute or `~`-relative directory the child gets exactly that `CLAUDE_CONFIG_DIR` and no other new variable.
- [x] AC-03: A relative or missing directory fails with `SUBLLM-CLAUDE-CONFIG-DIR` before the CLI runs.
- [x] AC-04: `tests/test_claude_cli_config_dir.py`, the existing CLI transport tests, the full suite, `./project/governance-check.sh` and `wellman check` pass.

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
| Estimated effort | 51 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
