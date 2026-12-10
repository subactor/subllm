---
{
  "schema": "subactor.doc/v1",
  "id": "subllm.documentation-index",
  "version": 9,
  "status": "current",
  "updated": "2026-11-12"
}
---

# Documentation index

Follow the [repository agent instructions](../AGENTS.md). Durable information belongs in `information/`, final reports in `analysis/`, refactoring plans in `refactoring/` and decisions in `decisions/`. Index every delivered document here. Cross-repository reports belong in `subactor/docs`; raw logs and recovery archives remain private.

- [Architecture](architecture.md)
- [Credential Strategies](credential-strategies.md)
- [Operations](operations.md)
- [Poa Api](poa-api.md)
- [Runtime Failover](runtime-failover.md)

Existing documentation retains its historical format.

- [Supervisor assessment latency](analysis/supervisor-assessment-latency.md)

- [Local Codex CLI integration and verification](analysis/codex-cli-integration.md)
- [Subscription CLI providers as fallback](analysis/cli-provider-fallback.md)

- [LLM selection over code2dsl context](information/code2dsl-context.md)

- [Versioned routing contract](information/routing-contract.md)

- [Unified LLM and MCP proxy](information/unified-proxy.md)
- [Local proxy browser access control](information/proxy-access-control.md) — origin allowlist, `403 PROXY-ORIGIN`, optional bearer token for routed models.

- [DeepSeek V4.1 cost, latency and backlog audit](analysis/deepseek-v41-routing.md)
- [Dobór modeli do zadań i bramka jakości odpowiedzi](analysis/task-model-routing.md)
- [DeepSeek V4.1 Flash 1017 przez oqllm i CometAPI](analysis/oqllm-deepseek-1017-rollout.md) — wdrożenie dla Heyasa i Coding Agenta, poprawka strumienia, powód odrzucenia, ograniczenia.

- [Generacje API SubLLM i profile migracji](information/subllm-api-generations.md) — wymagane API, locki i warunki wydania.
- [Realizacja S1–S7](analysis/subllm-integration-tickets.md) — implementacja, testy, zależności i rzeczywiste zgłoszenia.
