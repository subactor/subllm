# Ticket 332: Recompile process-catalog registry projection

- **ID**: ticket-332
- **Planfile**: `STARTER-056`
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-22

## Goal and scope

Recompile `src/registry/generated/process-catalog.projection.json` and its `.meta.json` sidecar with `wellmanifest_registry.cli build` to clear `REG-DRIFT-001` (adds `"owner": "service:subllm"` to all 17 POA entries).

## Acceptance criteria

- [x] AC-01: `wellmanifest_registry.cli check src/registry/process-catalog.registry.policy --root .` reports `REGISTRY-CHECK-PASS`.
- [x] AC-02: `tests/test_process_catalog_registry_dsl.py` passes (`2 passed`).
- [ ] AC-03: `./project/governance-check.sh --base origin/main` passes.

## Authorization

`SESSION_EXECUTION_AUTHORIZATION` granted by the user's explicit request to fix issues and execute Planfile tickets.
