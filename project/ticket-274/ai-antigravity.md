# AI Work Log — ticket-274 (`semcod/planfile#374` / `LLM-002`)

- Session authorization: `SESSION_EXECUTION_AUTHORIZATION` (user `kontynuuj` + `stworz tickety z planfile`, implementing P0 `LLM-002` from `semcod/planfile#374`).
- Added `LocalModelUnavailableError`, `resolve_execution_mode`, and `local_only_environ` in `src/subllm/proxy_forward.py`.
- Enforced unified `local_only` / `offline` policy across `_build_model_resolved_routes`, `_complete_model_direct`, `/v1/chat/completions`, `/api/chat`, `/api/generate`, `_execute_model_or_route`, `_complete_or_forward`, and `/health` in `src/subllm/proxy.py`.
