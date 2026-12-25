# ticket-333: Bound code-edit context selection by verified host scope and expose correlated phase progress

- **ID**: ticket-333
- **Owner**: agent:coding-agent
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION

## Goal and scope

Verify and harden host-bound code-edit context scoping, unified query budget accounting across selection and edit attempts, and correlated phase/attempt progress events with offline regression tests.

SESSION_EXECUTION_AUTHORIZATION: validated native ticket PLF-34367; Willman request 200ae90d-79db-4428-a6b6-c78234a5a508; protected publication only.

## Acceptance criteria

- [x] AC-01: AC-1: Offline fixture with thousands of unrelated records and a tiny verified scope proves semantic selection queries are bounded by the selected scope and query budget without calling a paid LLM.
- [x] AC-02: AC-2: Scoped execution covers new files, explicit read_paths dependencies/tests, forged paths, symlinks, stale HEAD/intent bindings, missing scope, and out-of-scope generated edits without prompt-based path inference.
- [x] AC-03: AC-3: Opt-in correlated progress events distinguish extraction, selection, query, apply, and run phases with run_id, sequence, model-attempt duration_ms, remaining budget, and failure diagnostics without leaking prompts, source, credentials, or raw provider exceptions.
- [x] AC-04: AC-4: A single context query budget spans inventory, detailed pages, schema retries, and reduction passes, failing closed with completed-attempt metadata on exhaustion without retrying paid requests on sink failure.
- [ ] AC-05: AC-5: Governance checks and scoped pytest suites pass on the final checkout.
- Note: focused scoped pytest suites pass locally; the trusted runner executes the authoritative governance and full-suite gate exactly once.

## Evidence

- `src/subllm/code_context_scope.py`: refuses write or read scope paths matching the bound intent's `forbiddenPaths` in addition to `allowedPaths` and existing path/symlink/staleness checks.
- `src/subllm/code_edit_progress.py`: every progress event now carries `remaining_context_queries`; each attempt carries a measured `duration_ms`, and `finish()` publishes one terminal query event per attempt.
- `src/subllm/dsl_edit.py`: emits correlated `generation`, `verify` and `apply` phases alongside `extraction`, `selection` and `run`, while preserving the single final JSON stdout response and the shared paid-query budget.
- `tests/test_code_edit_scope.py`: adds forbidden-intent-path rejection and a 3000-unrelated-path regression proving scoped selection queries depend on the verified scope, not repository size.
- `tests/test_code_edit_progress.py`: asserts phase correlation, per-attempt `duration_ms`, remaining query budget and budget-exhaustion diagnostic without leaking prompt/source/credential text.
- Focused regression run: `pytest tests/test_code_edit_scope.py tests/test_code_edit_progress.py tests/test_code_context.py -q` -> 69 passed. The trusted runner owns the final governance and full-suite gate.

