# Ticket 317: Route Polish speech through OpenRouter in the OQLLM speech API

- **ID**: ticket-317
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-18

## Goal and scope

SESSION_EXECUTION_AUTHORIZATION covers expanding the OQLLM speech API routing. Keep the existing request and response schemas. Support an operator-configured OpenRouter speech URL, normalize Fish MP3 to PCM WAV, and preserve local STT as an independent route. Test synthetic Polish audio only.

## Acceptance criteria

- [x] AC-01: OpenRouter STT receives its documented JSON input under the existing speech API.
- [x] AC-02: Fish audio is returned to OQLLM clients as valid PCM WAV.
- [x] AC-03: Existing local and OpenAI-compatible routes retain their behavior.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 60/100 |
| Complexity | M |
| Estimated effort | 51 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
