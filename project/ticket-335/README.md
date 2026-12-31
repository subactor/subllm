# Ticket 335: Accept native d1 rounded expected score level

- **ID**: ticket-335
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-31

## Goal and scope

Follow-up to `#369` (`ticket-334`): live profiling of `3q_choice_8` against
`http://127.0.0.1:18862/v1/systemone` (`llama-server b13355`, `d1:2b`, `7.50s`)
revealed that native `score` emits `round(E[k])` rather than `argmax` — specifically
`score: 1.0` with `probabilities: {"0": 0.4974, "1": 0.4682, "2": 0.0344}`,
where `argmax` is `0` (`confidence: 0.4974`) and `E[k] = 0.5370`.

Accept discrete integer score levels within `0.5 + 1e-6` of `E[k]`
(`rounded_expected_ok`), alongside exact expected value and `argmax`.
Contradictory (`2.0`) and non-expected fractional (`0.9`) scores still fail
closed with `DecisionError`.

## Acceptance criteria

- [x] AC-01: All existing `tests/test_decisions.py` tests pass unchanged.
- [x] AC-02: Live 3q `d1:2b` payload (`score=1.0`, `E[k]=0.5370`, `argmax=0`)
  passes and projects `1.5370024` with `output_tokens=0`; `2.0` and `0.9` still
  raise `DecisionError`.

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
