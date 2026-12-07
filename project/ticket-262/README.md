# Ticket 262: Re-ignore private .subactor runtime subtrees after negation

- **ID**: ticket-262
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Re-ignore the six private local-runtime `.subactor` subdirectories (`/.subactor/leases/`, `/.subactor/sessions/`, `/.subactor/recovery/`, `/.subactor/receipts/`, `/.subactor/cache/`, and `/.subactor/snapshots/`) immediately after `!.subactor/` and `!.subactor/**` in root `.gitignore` so root-only ignore readers (such as `todo2code` `compare-workspace`) do not traverse ephemeral pytest `TMPDIR` fixtures under `.subactor/cache/execution/` while keeping `.subactor/manifest.json` visible (`Fixes #275`).

## Acceptance criteria

- [x] AC-01: Update root `.gitignore` immediately after `!.subactor/**` to re-ignore `/.subactor/leases/`, `/.subactor/sessions/`, `/.subactor/recovery/`, `/.subactor/receipts/`, `/.subactor/cache/`, and `/.subactor/snapshots/` without modifying `.subactor/.gitignore` or files outside the `governance` workstream (`Fixes #275`).
- [x] AC-02: Verify `todo2code` `loadIgnoreMatcher` treats `.subactor/manifest.json` and `src/subllm/cli.py` as visible (`false`) and treats paths inside `.subactor/cache/execution/` and `.subactor/leases/` as ignored (`true`).
- [x] AC-03: Pass `./project/governance-check.sh`, `pytest -q tests/test_credential_env.py`, and `wellman check` cleanly.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
