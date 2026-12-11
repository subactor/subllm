"""Supervisor assessments prefer Z.AI GLM 5.4; GLM 5.3 stays the Z.AI fallback; other routes are unchanged."""
from __future__ import annotations

from subllm import policy, resolver


def _zai(route: str, function: str) -> list[tuple[str, int]]:
    rp = resolver.route_policy(route, function)
    return sorted((c.model, c.priority_offset) for c in rp.candidates if c.provider == "zai")


def test_glm54_is_a_zai_only_catalog_model():
    spec = policy.MODELS["glm-5.4"]
    assert set(spec.providers) == {"zai"}
    assert spec.providers["zai"].wire_model == "glm-5.4"


def test_supervisor_assessment_prefers_glm54_then_glm53():
    assert _zai("supervisor", "assessment") == [("glm-5.3", 1), ("glm-5.3-flash", 2), ("glm-5.4", 0)]


def test_other_routes_keep_glm53_first():
    assert ("glm-5.3", 0) in _zai("supervisor", "delegation")
    assert all(model != "glm-5.4" for model, _ in _zai("supervisor", "delegation"))


def test_supervisor_assessment_resolves_glm54_on_zai(monkeypatch):
    for name in ("SUBLLM_PROVIDER_ORDER", "SUBLLM_POLICY_FILE"):
        monkeypatch.delenv(name, raising=False)
    routes = resolver.configured_routes("supervisor", "assessment", environ={})
    zai = [r for r in routes if r.provider == "zai"]
    assert [r.model for r in zai][:2] == ["glm-5.4", "glm-5.3"]
