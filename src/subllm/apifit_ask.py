"""Translate bounded read-only requests into inert SubLLM CLI previews."""

from __future__ import annotations

import argparse
import json
import re
import sys
from importlib import import_module
from typing import Any

_INVALID_PREVIEW = "Invalid ApiFit query preview"
_SAFE_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def _endpoint(
    op_id: str,
    title: str,
    template: str,
    pl: list[str],
    en: list[str],
    parameters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": op_id,
        "service": "subllm",
        "title": title,
        "protocol": "cli",
        "readOnly": True,
        "effects": ["read"],
        "requiresConfirmation": False,
        "cli": {
            "binary": "subllm",
            "commandTemplate": template,
        },
        "parameters": parameters or [],
        "nlIntents": [
            {"lang": "pl", "phrases": pl},
            {"lang": "en", "phrases": en},
        ],
    }


def registry() -> dict[str, Any]:
    """Expose only read-only CLI endpoints conforming to `wellmanifest.api-registry/v1`."""
    return {
        "schema": "wellmanifest.api-registry/v1",
        "version": "1.0.0",
        "services": [{"id": "subllm", "name": "SubLLM", "protocol": "cli"}],
        "endpoints": [
            _endpoint(
                "subllm.version",
                "version",
                "subllm --version",
                ["pokaż wersję subllm", "wersja subllm"],
                ["show subllm version", "subllm version"],
            ),
            _endpoint(
                "subllm.providers",
                "providers",
                "subllm providers",
                ["pokaż dostawców subllm", "dostawcy subllm"],
                ["show subllm providers", "list subllm providers"],
            ),
            _endpoint(
                "subllm.applications",
                "applications",
                "subllm applications",
                ["pokaż aplikacje subllm", "aplikacje subllm"],
                ["show subllm applications", "list subllm applications"],
            ),
            _endpoint(
                "subllm.poa_catalog",
                "poa-catalog",
                "subllm poa catalog",
                ["pokaż katalog poa subllm", "katalog poa subllm"],
                ["show subllm poa catalog", "subllm poa catalog"],
            ),
            _endpoint(
                "subllm.resolve",
                "resolve",
                "subllm resolve {application} {function} --configured",
                ["rozwiąż trasę subllm {application} {function}"],
                ["resolve subllm route {application} {function}"],
                parameters=[
                    {
                        "name": "application",
                        "location": "arg",
                        "type": "string",
                        "required": True,
                    },
                    {
                        "name": "function",
                        "location": "arg",
                        "type": "string",
                        "required": True,
                    },
                ],
            ),
        ],
    }


def _load_apifit_ask() -> Any:
    """Import optional `apifit.ask`, failing closed when the package is absent."""
    try:
        return import_module("apifit.ask")
    except ModuleNotFoundError as exc:
        if exc.name not in ("apifit", "apifit.ask"):
            raise
        raise ValueError(
            "ask requires the optional ApiFit wheel (tests/apifit/requirements.txt)"
        ) from exc


def _is_safe_ident(value: Any) -> bool:
    return isinstance(value, str) and bool(_SAFE_IDENT.fullmatch(value))


def _validate_resolve(argv: list[Any]) -> list[str]:
    if (
        len(argv) != 5
        or argv[:2] != ["subllm", "resolve"]
        or not _is_safe_ident(argv[2])
        or not _is_safe_ident(argv[3])
        or argv[4] != "--configured"
    ):
        raise ValueError(_INVALID_PREVIEW)
    return [str(part) for part in argv]


def _validate_argv(operation: str, argv: Any) -> list[str]:
    if not isinstance(argv, list):
        raise ValueError(_INVALID_PREVIEW)
    fixed = {
        "subllm.version": ["subllm", "--version"],
        "subllm.providers": ["subllm", "providers"],
        "subllm.applications": ["subllm", "applications"],
        "subllm.poa_catalog": ["subllm", "poa", "catalog"],
    }
    if operation in fixed:
        if argv != fixed[operation]:
            raise ValueError(_INVALID_PREVIEW)
        return list(argv)
    if operation == "subllm.resolve":
        return _validate_resolve(argv)
    raise ValueError(_INVALID_PREVIEW)


def preview(prompt: str) -> dict[str, Any]:
    """Compile a Polish or English read-only request into an inert preview without executing it."""
    api = _load_apifit_ask()
    result = api.ask(prompt, registry())
    if (
        not isinstance(result, dict)
        or result.get("schema") != "apifit/ask/v1"
        or result.get("executed") is not False
    ):
        raise ValueError(_INVALID_PREVIEW)
    operation = result.get("operation")
    if not isinstance(operation, str):
        raise ValueError(_INVALID_PREVIEW)
    argv = _validate_argv(operation, result.get("argv"))
    return {
        "schema": "subllm.ask/v1",
        "operation": operation,
        "argv": argv,
        "executed": False,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint printing a single inert `subllm.ask/v1` JSON preview."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "prompt",
        help="e.g. 'show subllm version' or 'pokaż wersję subllm'",
    )
    try:
        result = preview(parser.parse_args(argv).prompt)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
