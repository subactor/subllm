# Ticket 320: Constrain the local decision fallback to a valid answer shape

- **ID**: ticket-320
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-18

## Goal and scope

When the local D1 model runs out of time, SubLLM asks a small text model for
the decision. Two faults made that fallback unreliable:

- `qwen3.5:4b` chose an answer but gave its probability as one number, so
  SubLLM rejected the reply with HTTP 502 `INVALID_DECISION_RESPONSE`.
- A `state` sent as text or a list was dropped, so the model decided without
  any context.

The fallback request now carries a JSON Schema built from the questions, and
the state is passed on unchanged. The strict check of the reply stays.

## Acceptance criteria

- [x] AC-01: The request limits each answer to the question's options and asks
  for one probability per option.
- [x] AC-02: Text, list and object states reach the fallback model.
- [x] AC-03: Questions without usable options keep the plain JSON format.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 56/100 |
| Complexity | L |
| Estimated effort | 61 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
