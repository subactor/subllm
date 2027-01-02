# Ticket 336: Add persistent GPU service registry and admission controller (PW-SEC-12, PLF-26041)

- **ID**: ticket-336
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2027-01-02

## Goal and scope

Implement `PW-SEC-12` (`PLF-26041`, `subactor/subllm#353`): add a thread-safe,
offline-safe persistent GPU service registry and bounded admission controller in
`src/subllm/gpu_services.py` with unit tests in `tests/test_gpu_services.py`.

Composes existing `LocalBackendAdmission` / `AdmissionTicket` from
`subllm.residency` and `local_base_url` from `subllm.local_runtime` with zero
new runtime dependencies and zero network I/O when `probe_ps=False`.

## Acceptance criteria

- [x] AC-01: `src/subllm/gpu_services.py` provides `GpuServiceSpec`, `GpuServiceLease`, and `PersistentGpuServiceRegistry` with strict validation, deterministic `spec_digest`, per-device/global VRAM budget caps, strict lifecycle FSM, honest health handling, fail-closed FIFO bounded admission, idle TTL eviction, least-loaded selection, and read-only snapshots.
- [x] AC-02: `tests/test_gpu_services.py` passes offline, and `ruff`, `compileall`, CI/agent governance checks, and full `pytest -q` pass.
- [ ] AC-03: Independent OneDev + Validator verification approves and merges the exact head SHA (`Closes #353`).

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
| Estimated effort | 51 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
