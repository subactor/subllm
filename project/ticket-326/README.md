# Ticket 326: Raise OpenAI worker and completion message cap from 128 to 1024 for long agentic sessions

- **ID**: ticket-326
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-22

## Goal and scope

Raise the OpenAI worker (`src/subllm/openai_worker.py`) and completion CLI (`src/subllm/client_cli.py`) message array cap from 128 to 1024 (`MAX_WORKER_MESSAGES` / `MAX_COMPLETION_MESSAGES`) so long multi-turn agentic coding sessions (`opencode` tool-call histories >128 turns) do not abort mid-session with `OpenAI worker messages must contain 1 to 128 objects`.

## Acceptance criteria

- [x] AC-01: `src/subllm/openai_worker.py` defines `MAX_WORKER_MESSAGES = 1024` and validates `1 <= len(messages) <= MAX_WORKER_MESSAGES`.
- [x] AC-02: `src/subllm/client_cli.py` defines `MAX_COMPLETION_MESSAGES = 1024` and validates `1 <= len(messages) <= MAX_COMPLETION_MESSAGES`.
- [x] AC-03: Unit tests in `tests/test_openai_worker.py`, `./project/governance-check.sh --no-cache`, and `wellman check` pass cleanly.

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
