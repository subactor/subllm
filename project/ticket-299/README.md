# Ticket 299: Adopt new-project standard v0.20.175 with terminal release fix

- **ID**: ticket-299
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-11

## Goal and scope

Adopt the published `wellmanifest/new-project` standard v0.20.175
(`4b1433e841ba7adfed2487517f8231c342dce123`) atomically into subllm. The
upgrade replaces 42 managed governance artifacts, including the terminal
owner-release merge-commit fix, and updates the standard pin and immutable
adoption lock. Product code and runtime pins are unchanged.

Allocation used the exact published native adoption plan:
`.subactor`-external `/tmp/opencode/subllm-0.20.175-adoption-plan.json`
(digest `04034a4e...`), generated from the same source revision.

## Acceptance criteria

- [x] AC-01: Human owner approved the adoption ("tak", 2026-12-11).
- [x] AC-02: `goal governance adopt` applies the published v0.20.175 package and the post-adoption `--check` reports zero managed drift.
- [x] AC-03: The updated `./project/governance-check.sh` and `./scripts/verify` pass.
- [x] AC-04: No product/runtime pin changes outside the immutable standard-adoption paths; the target-owned docs lock allowlist acknowledges the reviewed 0.20.175 lock digest.

## Verification

- `goal governance adopt --source-revision 4b1433e8... --target-root . --check`: up-to-date, zero managed drift.
- `./project/governance-check.sh`: GOV-PASS (0 errors, 1 pre-existing workstream warning).
- `./scripts/verify`: docs, logs, ruff, compileall and build passed; 2020 passed, 4 skipped.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 80/100 |
| Complexity | L |
| Estimated effort | 192 min |
| Planning budget | 120 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
