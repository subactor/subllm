"""Tests for optional ApiFit CLI preview profile and offline wheel contract."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from subllm import apifit_ask

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_ENDPOINTS = {
    "subllm.version",
    "subllm.providers",
    "subllm.applications",
    "subllm.poa_catalog",
    "subllm.resolve",
}
FORBIDDEN_TOKENS = {
    "env",
    "import",
    "command",
    "serve",
    "mcp",
    "--set",
}


def test_registry_exposes_only_read_only_cli_endpoints() -> None:
    doc = apifit_ask.registry()
    assert doc["schema"] == "wellmanifest.api-registry/v1"
    endpoints = doc["endpoints"]
    assert {ep["id"] for ep in endpoints} == EXPECTED_ENDPOINTS
    for ep in endpoints:
        assert ep["service"] == "subllm"
        assert ep["protocol"] == "cli"
        assert ep["readOnly"] is True
        assert ep["effects"] == ["read"]
        assert ep["requiresConfirmation"] is False
        assert ep["cli"]["binary"] == "subllm"
        template_tokens = set(ep["cli"]["commandTemplate"].split())
        assert not (template_tokens & FORBIDDEN_TOKENS)


def test_apifit_requirements_pins_private_wheel_offline() -> None:
    req = (REPO_ROOT / "tests" / "apifit" / "requirements.txt").read_text(encoding="utf-8")
    lines = [line.strip() for line in req.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert "--no-index" in lines
    assert "apifit==0.4.1" in lines


def test_missing_apifit_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _missing(_name: str):
        raise ModuleNotFoundError("No module named 'apifit.ask'", name="apifit.ask")

    monkeypatch.setattr(apifit_ask, "import_module", _missing)
    with pytest.raises(ValueError, match="tests/apifit/requirements\\.txt"):
        apifit_ask.preview("show subllm version")
    assert apifit_ask.main(["show subllm version"]) == 2
    assert "tests/apifit/requirements.txt" in capsys.readouterr().err


@pytest.mark.parametrize(
    "fake_result",
    [
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.version",
            "argv": ["subllm", "--version"],
            "executed": True,
        },
        {
            "schema": "apifit/ask/v2",
            "operation": "subllm.version",
            "argv": ["subllm", "--version"],
            "executed": False,
        },
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.env_import",
            "argv": ["subllm", "env", "import"],
            "executed": False,
        },
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.poa_catalog",
            "argv": ["subllm", "poa", "command"],
            "executed": False,
        },
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.resolve",
            "argv": ["subllm", "resolve", "doctor", "advise"],
            "executed": False,
        },
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.resolve",
            "argv": ["subllm", "resolve", "../evil", "advise", "--configured"],
            "executed": False,
        },
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.resolve",
            "argv": ["subllm", "resolve", "doctor", "-advise", "--configured"],
            "executed": False,
        },
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.providers",
            "argv": ["subllm", "env", "template"],
            "executed": False,
        },
        {
            "schema": "apifit/ask/v1",
            "operation": "subllm.version",
            "argv": ["rm", "-rf", "/"],
            "executed": False,
        },
    ],
)
def test_preview_rejects_tampered_results(monkeypatch: pytest.MonkeyPatch, fake_result: dict) -> None:
    monkeypatch.setattr(apifit_ask, "_load_apifit_ask", lambda: SimpleNamespace(ask=lambda prompt, reg: fake_result))
    with pytest.raises(ValueError, match="Invalid ApiFit query preview"):
        apifit_ask.preview("show subllm version")


def test_live_apifit_preview_round_trip(capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("apifit.ask")
    from apifit.mapping import Incompatible

    cases = [
        ("show subllm version", "subllm.version", ["subllm", "--version"]),
        ("pokaż wersję subllm", "subllm.version", ["subllm", "--version"]),
        ("show subllm providers", "subllm.providers", ["subllm", "providers"]),
        ("pokaż dostawców subllm", "subllm.providers", ["subllm", "providers"]),
        ("show subllm applications", "subllm.applications", ["subllm", "applications"]),
        ("pokaż aplikacje subllm", "subllm.applications", ["subllm", "applications"]),
        ("show subllm poa catalog", "subllm.poa_catalog", ["subllm", "poa", "catalog"]),
        ("pokaż katalog poa subllm", "subllm.poa_catalog", ["subllm", "poa", "catalog"]),
        (
            "resolve subllm route doctor advise",
            "subllm.resolve",
            ["subllm", "resolve", "doctor", "advise", "--configured"],
        ),
        (
            "rozwiąż trasę subllm doctor advise",
            "subllm.resolve",
            ["subllm", "resolve", "doctor", "advise", "--configured"],
        ),
    ]
    for prompt, expected_op, expected_argv in cases:
        out = apifit_ask.preview(prompt)
        assert out == {
            "schema": "subllm.ask/v1",
            "operation": expected_op,
            "argv": expected_argv,
            "executed": False,
        }

    with pytest.raises(Incompatible):
        apifit_ask.preview("subllm env import")

    assert apifit_ask.main(["show subllm version"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["operation"] == "subllm.version"
    assert payload["executed"] is False
