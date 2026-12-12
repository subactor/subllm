# Ticket 302: Canonicalize provider aliases and tolerate unknown names in the runtime provider order

- **ID**: ticket-302
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-12

## Goal and scope

A provider name in `SUBLLM_PROVIDER_ORDER` that the policy does not register (the observed `oqllm` case) raised `InvalidPolicyError` and disabled routing for the whole consumer. Aliases such as `z-ai` were also rejected.

Canonicalize known aliases before validation and make the environment parser tolerant: dedupe, drop unregistered names, and fall back to the declared default priorities when no known name remains. The operator-facing strict parser still rejects unknown names.

`SESSION_EXECUTION_AUTHORIZATION` — the owner asked to make current projects resilient to schema and naming changes and to continue the repair.

## Acceptance criteria

- [x] AC-01: `parse_provider_order` canonicalizes aliases (`z-ai`→`zai`, `antigravity`→`agy`, …) and still rejects genuinely unknown names.
- [x] AC-02: `explicit_provider_order`/`provider_order` ignore unregistered names, dedupe aliases and fall back to default priorities when nothing known remains; the `oqllm` failure mode cannot disable routing.
- [x] AC-03: Provider-order, task-model routing and credential tests pass; the full suite passes.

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
