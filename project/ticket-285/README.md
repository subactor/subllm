# Ticket 285: Tests use an isolated procache database instead of the live shared provider-http cache

- **ID**: ticket-285
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-09

## Goal and scope

Proxy tests wrote catalog responses into the default procache database `~/.cache/subactor/provider-http.sqlite3`, which live services on the same host (subllm-provider-proxy, subllm-cursor-api, uriloop-subllm) hold open. procache waits up to 30 s (`busy_timeout`) for the write lock, longer than the 10 s request timeout in `tests/test_proxy_models.py`, so `test_api_show_forwards_local_tags_and_describes_routed_models_honestly` and `test_api_show_rejects_missing_models_with_404_and_separates_remote_format` timed out intermittently in OneDev local-verify (PR #299, twice), also on unchanged main (0.36 s vs 10.02 s locally). The autouse isolation fixture now points `SUBACTOR_PROCACHE_PATH` at the test's `tmp_path`.

## Acceptance criteria

- [x] AC-01: The failing test runs in 1.6-2.8 s wall time in 6/6 runs while the live proxies keep writing the shared cache.
- [x] AC-02: Full suite 1979 passed, 3 skipped; `./project/governance-check.sh` GOV-PASS.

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
| Estimated effort | 52 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
