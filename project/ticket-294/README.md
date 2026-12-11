# Ticket 294: GLM 5.4 becomes the default Z.AI model for every route, GLM 5.3 as the Z.AI fallback

- **ID**: ticket-294
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-11

## Goal and scope

The owner decided (2026-12-11) that GLM 5.4 is the default LLM for autonomy, subactor, Heyasa, Koru and the other
subllm consumers. ticket-293 had added `glm-5.4` only for `supervisor/assessment`.

- Every route whose Z.AI primary was GLM 5.3 now puts Z.AI GLM 5.4 first, then GLM 5.3 as the Z.AI fallback
  (offset +1), then GLM 5.3 Flash. OpenRouter candidates are unchanged.
- The `glm-5.4` catalog entry also maps OpenRouter `z-ai/glm-5.4` (listed by OpenRouter on 2026-12-11).
- The built-in and repository (`subllm.toml`) Z.AI `default_model`, and the proxy default for requests without
  `model`, are now `glm-5.4`.
- Test fixtures in `test_resolver.py` and `test_provider_order.py` now use `test-` placeholder keys, which the
  GOV-SECRET-001 scanner requires before these files can be changed.
- Follow-ups: the release verifier pin `scripts/verify-release-package.py` (integration workstream) and the
  credential template hint (kept out to stay within the 15-file budget).

## Acceptance criteria

- [x] AC-01: Scope is approved by a human owner (owner request 2026-12-11).
- [x] AC-02: Every route with Z.AI candidates resolves Z.AI `glm-5.4` first and `glm-5.3` second (`tests/test_supervisor_glm54_route.py`).
- [x] AC-03: Built-in, repository and proxy defaults are `glm-5.4`; full suite 2017 passed, the only failure being the release-verifier pin fixed by the integration follow-up.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 56/100 |
| Complexity | M |
| Estimated effort | 60 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
