# Ticket 268: Add --version introspection to remaining subllm CLI entrypoints

- **ID**: ticket-268
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Expose `-V` and `--version` version introspection across the remaining five `[project.scripts]` entrypoints (`subllm-code-edit`, `subllm-complete`, `subllm-gateway`, `subllm-mcp-proxy`, and `subllm-proxy`) reusing `subllm.cli_parser._resolve_version()` while keeping direct Python calls to `serve_proxy(host=..., port=..., ollama_upstream=...)` backwards-compatible (`Fixes #281`).

## Acceptance criteria

- [x] AC-01: Expose `-V` and `--version` on `subllm-code-edit`, `subllm-complete`, `subllm-gateway`, `subllm-mcp-proxy`, and `subllm-proxy` exiting `0` cleanly with `<prog> <version>`, and extend `tests/test_cli_version.py`.
- [x] AC-02: Preserve existing `serve_proxy(host=..., port=..., ollama_upstream=...)` callers and pass existing CLI/client/gateway/proxy tests, `ruff check`, `./project/governance-check.sh`, and `wellman check` with zero `PYTHON-DIST-002` warnings.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
