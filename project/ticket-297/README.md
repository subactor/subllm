# Ticket 297: Shard large code-context file inventory rows within the page budget

- **ID**: ticket-297
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-11

## Goal and scope

`file_inventory()` emits one aggregate row per source file containing every
symbol. For a large file such as `worker.py` (16,845 lines, 779,233 bytes) that
single row exceeds `PAGE_BYTES = 48_000`, so `pages()` raises
`code2dsl single record exceeds query budget` and code-context selection fails.

Keep the same file-level selection semantics, but split an oversized file row
into multiple bounded rows that share the same path. Each row carries a
deterministic chunk of the sorted symbol list, and all symbols remain available
across the chunks. Files whose aggregate row already fits keep the existing
`file:<index>` row shape.

## Acceptance criteria

- [x] AC-01: Scope approved by the human owner request on 2026-12-11.
- [x] AC-02: Large file rows are sharded so every inventory record fits `PAGE_BYTES`; `pages()` no longer raises for the aggregate.
- [x] AC-03: Sharding preserves every symbol, path-to-row mapping and deterministic ordering.
- [x] AC-04: Regression tests cover a large multi-chunk file; existing code-context tests pass.

## Verification

- `tests/test_code_context.py`: 31 passed.
- Related code-context/DSL suites: 69 passed.
- Full `scripts/verify`: docs, logs, ruff, compileall and build passed; pytest 2018 passed, 4 skipped, with one unrelated flaky worker-reaper test that passed alone and with the full `tests/test_client.py`.
- `./project/governance-check.sh`: GOV-PASS.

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
