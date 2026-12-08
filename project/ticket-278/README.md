# Ticket 278: preserve authentic local model catalog metadata version and show semantics

- **ID**: ticket-278
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08
- **Source**: `semcod/planfile#378` (`LLM-006` / `SLLM-A06`)

## Goal and scope

Eliminate fabricated catalog/version metadata across `/api/tags`, `/v1/models`,
`/api/version`, `/v1/ai/capabilities`, and `/api/show`: preserve authentic local
upstream `size`, `digest`, `modified_at`, `quantization_level`, and
`capabilities` with `None` for missing fields; separate `model_artifact`
(`locality="local"`) from routed `model_alias` (`locality="remote"`,
`metadata_origin="synthetic_alias"`, no fake digest or `gguf` format); report
real `proxy_version`, `backend_version`, and `native_d1_available`; and reject
unknown non-routed models on `/api/show` with `404 MODEL_NOT_FOUND`.

## Acceptance criteria

- [x] AC-01: Local upstream entries in `/api/tags` and `/v1/models` retain authentic `size`, `digest`, `modified_at`, `quantization_level`, and `capabilities` (`None` when omitted, zero invented `32212254720`/timestamps).
- [x] AC-02: Routed catalog entries explicitly separate `model_alias` (`locality="remote"`, `metadata_origin="synthetic_alias"`, `digest=None`, `modified_at=None`) from local `model_artifact` (`locality="local"`).
- [x] AC-03: `/api/version` and `/v1/ai/capabilities` distinguish real `proxy_version`, `backend_version` from upstream `/api/version`, and `native_d1_available`.
- [x] AC-04: `/api/show` returns `404 MODEL_NOT_FOUND` for unknown non-routed models instead of fabricating `200 OK` GGUF metadata, and uses honest `"format": "remote"` for routed aliases.
- [x] AC-05: Offline tests and `./project/governance-check.sh` pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
