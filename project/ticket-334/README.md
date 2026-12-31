# Ticket 334: Accept native d1 argmax score alongside expected-value score

- **ID**: ticket-334
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-31

## Goal and scope

Live profiling of `http://127.0.0.1:18862/v1/systemone` (`llama-server b13355`,
`d1-2B-Q8_0.gguf`) showed that native `d1:2b` returns the discrete **argmax**
level (`"score": 1.0`, matching `"confidence": 0.4197 == probabilities["1"]`)
while `sum(int(k) * v) = 0.7446`.

`subllm.decisions._validate_response()` checked only `abs(score - E[k]) <= 0.001`,
causing every `type: "score"` query (and every 3-question `cotutorial decide`
payload) to fail native validation and fall back to `qwen3.5:4b` `legacy_json`,
which returned `HTTP 502 INVALID_DECISION_RESPONSE` after `22.8s` or timed out
after `30s`.

Accept either expected-value scores (`|score - E[k]| <= 0.001`) or discrete
argmax levels (mirroring the `choice` rule right above it), while continuing to
reject contradictory or non-expected fractional scores.

## Acceptance criteria

- [x] AC-01: All existing `tests/test_decisions.py` tests pass unchanged.
- [x] AC-02: Native `d1:2b` argmax score `1.0` (`E[k]=0.7446`, projected
  `1.744582` on `["1","2","3"]`) is accepted with `output_tokens=0`;
  contradictory `2.0` and fractional `0.9` still raise `DecisionError`.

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
