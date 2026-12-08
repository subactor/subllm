# Ticket 279: add local backend residency admission contract keep_alive propagation and ci timeout margin

- **ID**: ticket-279
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-08
- **Source**: `semcod/planfile#380` (`LLM-008`), `semcod/planfile#382` (`LLM-010`), plus CI 3.11 5.76ms overhead fix on `test_proxy_forward_timeout.py`

## Goal and scope

Introduce a shared local backend admission & model residency contract
(`src/subllm/residency.py`, `GET /v1/ai/residency`), full `keep_alive`
propagation across Ollama role profiles and HTTP endpoints (with explicit
rejection on non-Ollama OpenAI protocol or invalid bounds), malformed non-object
JSON boundary test coverage across all inference endpoints (`LLM-010`), and a
50ms (`<= 1%`) handler-dispatch margin in `remaining_deadline_budget` so
loaded CI runners do not falsely shave 5–10ms off 300s upstream timeouts.

## Acceptance criteria

- [x] AC-01: `keep_alive` (`0..300` / bounded duration) propagates consistently across `/v1/decide` (online & offline), `/api/chat`, `/api/generate`, and `GatewayClient` Ollama role profiles (`llm`, `planner`, `selector`, `generator`, `decision`), while non-Ollama OpenAI roles or invalid values are explicitly rejected.
- [x] AC-02: Optional single-backend admission (`SUBLLM_LOCAL_MAX_ACTIVE`) enforces bounded FIFO queuing with deadline expiry (`504 UPSTREAM_TIMEOUT`) and slot release in `finally:` across D1/Qwen/Ollama forwards.
- [x] AC-03: `GET /v1/ai/residency` reports `requested` / `loaded` / `evicted` / `unknown` states backed by `/api/ps` and admission state, never treating `/api/tags` catalog entries as resident models.
- [x] AC-04: `remaining_deadline_budget` absorbs up to 50ms (`min(0.05, total * 0.01)`) of pure handler dispatch jitter while enforcing sub-second deadlines strictly.
- [x] AC-05: Malformed/non-object JSON payloads (`[]`, `null`, `"text"`, `12`, duplicates, `NaN`, invalid UTF-8) return typed HTTP 400 with zero backend dispatches across POST routes.
- [x] AC-06: Offline tests and `./project/governance-check.sh` pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
