# Ticket 266: Add version introspection flag to subllm CLI

- **ID**: ticket-266
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: VALIDATION
- **Created**: 2026-12-07

## Goal and scope

Add `--version` (and `-V`) introspection on the root argument parser in `src/subllm/cli_parser.py` and handle it early in `src/subllm/cli.py` so `subllm --version` prints the package name and version and exits `0` without initializing `PolicyBus` or network I/O, clearing `wellman check` warning `PYTHON-DIST-002` for `src/subllm/cli.py` (`Fixes #274`).

## Acceptance criteria

- [x] AC-01: Register `-V` and `--version` with `action='version'` on the root parser in `src/subllm/cli_parser.py` using `_resolve_version()` (`importlib.metadata` with `pyproject.toml`/`VERSION` fallback) and support early version handling in `src/subllm/cli.py` without invoking `PolicyBus` (`Fixes #274`).
- [x] AC-02: Preserve parsing and behavior for all existing subcommands (`check`, `contract`, `list`, `providers`, `applications`, `env`, `poa`, `serve`, `mcp`, `ask`, `dsl`, `proxy`, and `resolve`).
- [x] AC-03: Add focused unit tests in `tests/test_cli_version.py` and pass `pytest -q tests/test_cli_version.py`, `ruff check --no-respect-gitignore src/subllm/cli.py src/subllm/cli_parser.py tests/test_cli_version.py`, `./project/governance-check.sh`, and `wellman check` with `0` errors and no `PYTHON-DIST-002` warning for `src/subllm/cli.py`.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
