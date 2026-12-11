"""GLM 5.4 is the default Z.AI model for every route; GLM 5.3 is the Z.AI fallback right behind it."""
from __future__ import annotations

from subllm import policy, resolver


def _zai(route: str, function: str) -> list[tuple[str, int]]:
    rp = resolver.route_policy(route, function)
    return sorted(((c.model, c.priority_offset) for c in rp.candidates if c.provider == "zai"), key=lambda x: x[1])


def test_glm54_is_served_by_zai_and_openrouter():
    spec = policy.MODELS["glm-5.4"]
    assert set(spec.providers) == {"zai", "openrouter"}
    assert spec.providers["zai"].wire_model == "glm-5.4"
    assert spec.providers["openrouter"].wire_model == "z-ai/glm-5.4"


def test_supervisor_assessment_prefers_glm54_then_glm53():
    assert _zai("supervisor", "assessment") == [("glm-5.4", 0), ("glm-5.3", 1), ("glm-5.3-flash", 2)]


def test_every_zai_route_puts_glm54_first_and_glm53_next():
    checked = 0
    for application, function in policy.ROUTES:
        zai = _zai(application, function)
        if not zai:
            continue
        checked += 1
        assert zai[0][0] == "glm-5.4", (application, function, zai)
        assert zai[1][0] == "glm-5.3", (application, function, zai)
    assert checked > 50


def test_supervisor_assessment_resolves_glm54_on_zai(monkeypatch):
    for name in ("SUBLLM_PROVIDER_ORDER", "SUBLLM_POLICY_FILE"):
        monkeypatch.delenv(name, raising=False)
    routes = resolver.configured_routes("supervisor", "assessment", environ={})
    zai = [r for r in routes if r.provider == "zai"]
    assert [r.model for r in zai][:2] == ["glm-5.4", "glm-5.3"]
