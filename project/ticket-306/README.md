# Ticket 306: Split policy_config GOD module and reduce validator cyclomatic complexity

- **ID**: ticket-306
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-14
- **Authorization**: SESSION_EXECUTION_AUTHORIZATION (user requested continuation of autonomous delivery across `c2004/project/analysis.toon.yaml` findings)

## Goal and scope

Split the `src/subllm/policy_config.py` GOD module (722 lines) into three cohesive modules (`policy_config_types.py`, `policy_config_validators.py`, `policy_config.py`) and reduce cyclomatic complexity of every function (notably `_validate_custom_provider`, `load_policy_config`, and `find_policy_file`) to `CC <= 14` while preserving all public and internal symbol exports and exact validation error contracts.

## Acceptance criteria

- [x] AC-01: `src/subllm/policy_config.py`, `src/subllm/policy_config_types.py`, and `src/subllm/policy_config_validators.py` are each <= 300 lines with every function at `CC <= 14`.
- [x] AC-02: All existing public and internal exports (`load_policy_config`, `find_policy_file`, `resolve_attempt_timeout`, `is_local_only_route`, dataclasses, defaults) remain importable from `subllm.policy_config` without circular imports.
- [x] AC-03: Policy, package import, timeout hierarchy, local runtime, provider order, generation limit, client, and calibration tests plus governance checks pass with 0 errors.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
