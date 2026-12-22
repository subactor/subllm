# Ticket 329: Depend on procache 0.2.0 from PyPI

- **ID**: ticket-329
- **Issue**: https://github.com/subactor/subllm/issues/345 (`STARTER-055`)
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-22

## Goal and scope

Replace all three `subactor-procache` declarations in `pyproject.toml` (`cache`, `test`, and `[dependency-groups] dev`) with a single `procache==0.2.0` requirement in `cache` (referenced by `test` via `subactor-subllm[cache]`) and regenerate `uv.lock`.

Follow-up (governance workstream): update `scripts/verify-release-package.py`, `scripts/tests/test_release_package.py`, `.github/workflows/publish.yml`, and `README.md` to reference `procache` instead of `subactor-procache`. Live proxy environment upgrade/restart remains a separate planned step.

## Acceptance criteria

- [x] AC-01: `pyproject.toml` declares `procache==0.2.0` once (`cache`), `test` uses `subactor-subllm[cache]`, and the `dev` git pin is removed.
- [x] AC-02: Local `uv lock` (gitignored at `.gitignore:23`) resolves `procache 0.2.0` from PyPI (`https://pypi.org/simple`).
- [ ] AC-03: Full pytest suite (`uv run --frozen --extra test python -m pytest -q`) reports 2152 passed, 5 skipped; the 2 failures are `scripts/tests/test_release_package.py::test_real_built_distributions_pass_metadata_and_isolated_six_routes` (fixed in companion `governance` ticket-330) and `tests/test_process_catalog_registry_dsl.py::test_registry_policy_dsl_check_when_compiler_available` (unrelated external `wellmanifest_registry` check).

## Authorization

`SESSION_EXECUTION_AUTHORIZATION` granted by the user's explicit sequential request to execute `subllm #345`.
