# Ticket 330: Switch release verifier and docs to procache

- **ID**: ticket-330
- **Issue**: https://github.com/subactor/subllm/issues/345 (`STARTER-055`)
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-22

## Goal and scope

Companion `governance`-workstream change for `subllm #345` (`ticket-329` updates `pyproject.toml` and `uv.lock` in `integration`):
- Point `scripts/verify-release-package.py` at `PROCACHE_PACKAGE = "procache"` on PyPI (temporarily allowing `subactor-procache==<ver>` in metadata regex during the transition so this PR passes CI before `ticket-329` lands).
- Update `scripts/tests/test_release_package.py`, `.github/workflows/publish.yml`, and `README.md` to reference `procache==0.2.0`.

## Acceptance criteria

- [x] AC-01: `PROCACHE_PACKAGE` is `procache`, and workflow/README/test fixtures reference `procache` (`0.2.0`).
- [x] AC-02: `scripts/tests/test_release_package.py` (`6 passed`) and `./project/governance-check.sh --base origin/main` (`GOV-PASS`, 1 pre-existing warning `GOV-WORKSTREAM-005`) pass.

## Authorization

`SESSION_EXECUTION_AUTHORIZATION` granted by the user's explicit sequential request to execute `subllm #345`.
