# Ticket 316: Register DeepSeek V4.1 Flash 1214 for exact OpenRouter routing

- **ID**: ticket-316
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-18

## Goal and scope

Add the explicit DeepSeek V4.1 Flash 1214 catalog entry for OpenRouter as a prerequisite for oqllm/api#89. Preserve existing defaults, provider permissions, calibration and offline mode.

## Acceptance criteria

- [x] AC-01: The proxy exposes the exact catalog ID and resolves it only to the OpenRouter 1214 wire model. Local-only or excluded-provider policy yields no remote route.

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
