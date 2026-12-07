# Ticket 252: Route agy-cli to gemini-4-hydrogen-medium and point minis tunnel to port 21434

- **ID**: ticket-252
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-07
- **Authorization**: `SESSION_EXECUTION_AUTHORIZATION` granted by owner directive (`"wykonaj, zbadaj gdzie jest uzywany oqllm.com jako dostawca api z LLM"`) for bounded `application` delivery inside this canonical worktree.

## Goal and scope

Fix two live LLM routing defects observed in `usage.sqlite3` and host port inspection:

1. **`agy-cli` default model mismatch (`src/subllm/policy.py`, `src/subllm/policy_config.py`):** `_DEFAULT`, `_REPAIR`, `_VALIDATOR`, `_CODING`, and `_DEFAULTS["agy-cli"]` defaulted to `"claude-sonnet-4-6"` (mapped to `claude-sonnet-5-5`, failing with `SUBLLM-AGY-FAILED`), whereas `gemini-4-hydrogen-medium` (`13/13` recent successes on `agy-cli`) was missing from `_BASE_MODELS`. Add `gemini-4-hydrogen-medium` and `gemini-4-neon-high` to `_BASE_MODELS` (retaining `claude-sonnet-4-6` for backward compatibility) and route `agy-cli` defaults/chains to `"gemini-4-hydrogen-medium"`.
2. **`minis` custom-provider port collision (`subllm.toml`):** `[custom_providers.minis]` pointed to `http://127.0.0.1:11439/v1`, which is occupied by `oqllm-subllm-lan.service` (`oqllm-proxy`, returning `401` on `/v1/`), while the active `ssh -L 127.0.0.1:21434:127.0.0.1:11434 tom@minis` tunnel listens on `127.0.0.1:21434` serving 28 Ollama models. Point `minis` to `http://127.0.0.1:21434/v1`.

## Acceptance criteria

- [x] AC-01: `_BASE_MODELS` declares `gemini-4-hydrogen-medium` and `gemini-4-neon-high` on `agy-cli`, and `_DEFAULT`/`_REPAIR`/`_VALIDATOR`/`_CODING` + `_DEFAULTS["agy-cli"]` select `gemini-4-hydrogen-medium`.
- [x] AC-02: `[custom_providers.minis]` in `subllm.toml` points to `http://127.0.0.1:21434/v1`.
- [x] AC-03: Full `pytest`, lint, `./project/governance-check.sh`, and `wellman check` pass with 0 errors.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
