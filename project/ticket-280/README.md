# Ticket 280: Add AI runtime v2 named slots, v1 migration, and tokenizer context admission

- **ID**: ticket-280
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08
- **Source**: `semcod/planfile#381` (`LLM-009` P2)

## Goal and scope

Extend `subllm.ai-runtime` to support version `v2` (`subllm.ai-runtime/v2`)
with named goal `slots` that map explicitly to central `application`/`function`
routes and shared model weights while keeping `modality` (`llm`, `decision`,
`stt`, `tts`) explicit, add lossless `v1 -> v2` migration, and replace the
naive `bytes // 4` heuristic in `admit_context_budget` with a pluggable real
tokenizer & chat-template admission contract with explicit `unknown` /
`fail_closed` vs conservative UTF-8 `byte_bound` policies, structured
admission receipts (effective model, tokenizer/template revision, token counts,
refusal reason, zero silent truncation), and optional `GenerationBudget`
integration.

## Acceptance criteria

- [x] AC-01: Support `subllm.ai-runtime/v2` with `policy_version` and named goal `slots` mapping explicitly to `route` (`application`/`function`), `modality`, shared or distinct `model`, `parameters`, and `budget`, while preserving full `v1` compatibility and `migrate_profile_v1_to_v2`.
- [x] AC-02: Allow `planner`, `selector`, `generator` (and custom slots) to reference the same model weights (`slot_residency_summary`) while keeping `modality` and native `decision` explicit.
- [x] AC-03: Context admission evaluates `prompt_tokens + reserved_output_tokens <= effective_context` across `messages`, `tools`, `response_format` JSON schemas, `state`, and `questions` using injected/registered real tokenizers or explicit `unknown_tokenizer_policy` (`fail_closed` vs conservative `byte_bound`), never presenting `bytes // 4` as exactness or silently truncating instructions.
- [x] AC-04: Expose structured admission receipts (`effective_model`, `tokenizer_id`, `tokenizer_revision`, `template_revision`, `tokenizer_exact`, `prompt_tokens`, `reserved_output_tokens`, `effective_context`, `remaining_tokens`, `policy_version`, `admitted`, `refusal_reason`) via `GatewayClient.admit`, `GatewayClient.infer_slot`, and `ContextBudgetError`.
- [x] AC-05: Preserve `GenerationBudget` output limits and cover Polish UTF-8 text, JSON schemas, and tools in `tests/test_runtime_profile.py`, with `./project/governance-check.sh` and pytest passing.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
