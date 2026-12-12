# Ticket 301: Skip oversized individual sources instead of failing code2dsl extraction

- **ID**: ticket-301
- **Owner**: agent:opencode
- **Session**: opencode-2026-12-12-subllm-extraction
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-12

## Goal and scope

The governed coding agent selects `subllm-aider` first. Its extraction copies
every nonignored source below `MAX_FILE_BYTES` (8 MiB) into the code2dsl
snapshot, but one larger tracked file aborts the entire edit:

`CompletionError('code2dsl source file exceeds extraction budget')`.

`semcod/planfile` tracks `analyses/test-integrated.yaml` (10,240,279 bytes,
added in `c83147e`), so every code-edit attempt in that repository fails in
about 120 ms before any selection query. The coding agent retries the blocked
planfile pull-request repairs (`ticket-358`, `ticket-364`) every cycle and
never reaches other tickets; the generic `SUBLLM-CODE-EDIT-FAILED` diagnostic
also hides the cause.

Oversized individual files are outside code2dsl evidence. Exclude them from the
snapshot instead of failing the whole extraction. The aggregate
`MAX_SOURCE_BYTES` and file-count budgets stay fail-closed.

## Authorization

`SESSION_EXECUTION_AUTHORIZATION`: the owner asked to investigate why
autonomous tasks are not executing and to continue. The investigation traced
the stall to this extraction abort.

## Acceptance criteria

- [x] AC-01: A source file above `MAX_FILE_BYTES` is skipped and the remaining
  sources are still extracted.
- [x] AC-02: Exceeding `MAX_SOURCE_BYTES` or the file-count limit still raises
  `code2dsl source snapshot exceeds extraction budget`.
- [x] AC-03: `tests/test_code_context.py` covers both behaviors and passes.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
