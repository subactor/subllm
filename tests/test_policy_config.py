from __future__ import annotations

from pathlib import Path

import pytest

from subllm import (
    ROUTES,
    InvalidPolicyError,
    configured_routes,
    find_policy_file,
    load_policy_config,
    resolve,
)


@pytest.mark.parametrize("function", ["code-edit", "code-context"])
def test_luna_codex_cli_policy_routes_exact_model(tmp_path, monkeypatch, function):
    policy = _policy_file(tmp_path / "subllm.toml")
    with policy.open("a") as stream:
        stream.write('\n[providers.codex-cli]\nenabled = true\npriority = 16\n'
                     'default_model = "gpt-6-luna"\n')
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))
    monkeypatch.setenv("SUBLLM_PROVIDER_ORDER", "codex-cli")
    routes = configured_routes("onedev-agent", function)
    assert len(routes) == 1
    assert routes[0].provider == routes[0].transport == "codex-cli"
    assert routes[0].wire_model == "gpt-6-luna"
    assert routes[0].api_key_env == routes[0].api_base == ""
    policy.write_text(policy.read_text().replace(
        "[providers.codex-cli]\nenabled = true", "[providers.codex-cli]\nenabled = false"))
    with pytest.raises(InvalidPolicyError, match="no enabled candidate"):
        configured_routes("onedev-agent", function)


def test_luna_and_terra_admitted_for_api_provider(tmp_path, monkeypatch):
    policy = _policy_file(tmp_path / "subllm.toml", codex_model="gpt-6-luna")
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))
    cfg = load_policy_config()
    assert cfg.providers["codex"].default_model == "gpt-6-luna"


def _policy_file(
    path: Path,
    *,
    zai_enabled: bool = True,
    zai_priority: int = 0,
    zai_model: str = "glm-5.3",
    agy_enabled: bool = True,
    agy_priority: int = 10,
    agy_model: str = "gemini-3.1-pro-high",
    codex_enabled: bool = True,
    codex_priority: int = 15,
    codex_model: str = "gpt-5.6-sol",
    claude_enabled: bool = True,
    claude_priority: int = 18,
    claude_model: str = "claude-opus-5",
    cursor_enabled: bool = True,
    cursor_priority: int = 20,
    cursor_model: str = "gpt-5.6-sol",
    ollama_enabled: bool = True,
    ollama_priority: int = 25,
    ollama_model: str = "qwen3-coder:30b",
    openrouter_enabled: bool = True,
    openrouter_priority: int = 30,
    openrouter_model: str = "glm-5.3-flash",
) -> Path:
    path.write_text(
        "\n".join(
            (
                "schema_version = 2",
                "",
                "[providers.zai]",
                f"enabled = {str(zai_enabled).lower()}",
                f"priority = {zai_priority}",
                f'default_model = "{zai_model}"',
                "",
                "[providers.agy]",
                f"enabled = {str(agy_enabled).lower()}",
                f"priority = {agy_priority}",
                f'default_model = "{agy_model}"',
                "",
                "[providers.codex]",
                f"enabled = {str(codex_enabled).lower()}",
                f"priority = {codex_priority}",
                f'default_model = "{codex_model}"',
                "",
                "[providers.claude]",
                f"enabled = {str(claude_enabled).lower()}",
                f"priority = {claude_priority}",
                f'default_model = "{claude_model}"',
                "",
                "[providers.cursor]",
                f"enabled = {str(cursor_enabled).lower()}",
                f"priority = {cursor_priority}",
                f'default_model = "{cursor_model}"',
                "",
                "[providers.ollama]",
                f"enabled = {str(ollama_enabled).lower()}",
                f"priority = {ollama_priority}",
                f'default_model = "{ollama_model}"',
                "",
                "[providers.openrouter]",
                f"enabled = {str(openrouter_enabled).lower()}",
                f"priority = {openrouter_priority}",
                f'default_model = "{openrouter_model}"',
                "",
                '[applications.doctor-agent]',
                'name = "doctor-agent"',
                'url = "https://github.com/subactor/doctor-agent"',
                "",
                '[applications.repair-agent]',
                'name = "repair-agent"',
                'url = "https://github.com/subactor/repair-agent"',
                "",
                '[applications.validator-agent]',
                'name = "validator-agent"',
                'url = "https://github.com/subactor/validator-agent"',
                "",
                '[applications.skills-agent]',
                'name = "skills-agent"',
                'url = "https://github.com/subactor/skills-agent"',
                "",
                '[applications.onedev-agent]',
                'name = "onedev-agent"',
                'url = "https://github.com/subactor/onedev-agent"',
                "",
                '[applications.todo2code]',
                'name = "todo2code"',
                'url = "https://github.com/autogrammar/todo2code"',
                "",
                '[applications.koru-agent]',
                'name = "Koru"',
                'url = "https://github.com/semcod/koru"',
                "",
                '[applications.c2004-system]',
                'name = "C2004"',
                'url = "https://github.com/maskservice/c2004"',
                "",
                '[applications.prellm]',
                'name = "PreLLM"',
                'url = "https://github.com/semcod/prellm"',
                "",
                '[applications.semcod-nfo]',
                'name = "NFO"',
                'url = "https://github.com/semcod/nfo"',
                "",
                '[applications.semcod-code2logic]',
                'name = "code2logic"',
                'url = "https://github.com/semcod/code2logic"',
                "",
                '[applications.semcod-code2docs]',
                'name = "code2docs"',
                'url = "https://github.com/semcod/code2docs"',
                "",
                '[applications.semcod-vallm]',
                'name = "vallm"',
                'url = "https://github.com/semcod/vallm"',
                "",
                '[applications.semcod-taskill]',
                'name = "taskill"',
                'url = "https://github.com/semcod/taskill"',
                "",
                '[applications.semcod-fixos]',
                'name = "fixos"',
                'url = "https://github.com/semcod/fixos"',
                "",
                '[applications.semcod-pfix]',
                'name = "pfix"',
                'url = "https://github.com/semcod/pfix"',
                "",
                '[applications.semcod-algitex]',
                'name = "algitex"',
                'url = "https://github.com/semcod/algitex"',
                "",
                '[applications.semcod-docval]',
                'name = "docval"',
                'url = "https://github.com/semcod/docval"',
                "",
                '[applications.semcod-planfile]',
                'name = "planfile"',
                'url = "https://github.com/semcod/planfile"',
                "",
                '[applications.autogrammar-nexu]',
                'name = "nexu"',
                'url = "https://github.com/autogrammar/nexu"',
                "",
                '[applications.autogrammar-intract]',
                'name = "intract"',
                'url = "https://github.com/autogrammar/intract"',
                "",
                '[applications.autogrammar-nlp2cmd]',
                'name = "nlp2cmd"',
                'url = "https://github.com/autogrammar/nlp2cmd"',
                "",
                '[applications.autogrammar-nlp2dsl]',
                'name = "nlp2dsl"',
                'url = "https://github.com/autogrammar/nlp2dsl"',
                "",
                '[applications.autogrammar-imgl]',
                'name = "imgl"',
                'url = "https://github.com/autogrammar/imgl"',
                "",
                '[applications.autogrammar-tillm]',
                'name = "tillm"',
                'url = "https://github.com/autogrammar/tillm"',
                "",
                '[applications.autogrammar-hillm]',
                'name = "hillm"',
                'url = "https://github.com/autogrammar/hillm"',
                "",
                '[applications.autogrammar-doql]',
                'name = "doql"',
                'url = "https://github.com/autogrammar/doql"',
                "",
                '[applications.autogrammar-toonic]',
                'name = "toonic"',
                'url = "https://github.com/autogrammar/toonic"',
                "",
                '[applications.autogrammar-curllm]',
                'name = "curllm"',
                'url = "https://github.com/autogrammar/curllm"',
                "",
                '[applications.autogrammar-testql]',
                'name = "testql"',
                'url = "https://github.com/autogrammar/testql"',
                "",
                '[applications.autogrammar-redsl]',
                'name = "redsl"',
                'url = "https://github.com/autogrammar/redsl"',
                "",
                '[applications.autogrammar-vql]',
                'name = "vql"',
                'url = "https://github.com/autogrammar/vql"',
                "",
                '[applications.twinstudio]',
                'name = "TwinStudio"',
                'url = "https://github.com/subactor/twinstudio"',
                "",
                '[applications.platform]',
                'name = "Subactor Platform"',
                'url = "https://github.com/subactor/platform"',
                "",
                '[applications.szeptnik-one]',
                'name = "Szeptnik One"',
                'url = "https://github.com/tom-sapletta-com/watch"',
                "",
                '[applications.supervisor]',
                'name = "Subactor Supervisor"',
                'url = "https://github.com/subactor/supervisor"',
                "",
            )
        ),
        encoding="utf-8",
    )
    return path


def test_repository_policy_file_is_discovered() -> None:
    path = find_policy_file(cwd=Path(__file__).resolve().parents[1])
    assert path is not None
    assert path.name == "subllm.toml"
    policy = load_policy_config(environ={}, cwd=path.parent)
    assert policy.providers["zai"].priority == 0
    assert policy.providers["zai"].default_model == "glm-5.4"
    assert policy.providers["agy"].default_model == "gemini-3.8-flash"
    assert policy.providers["codex"].default_model == "gpt-6-luna"
    assert policy.providers["codex-cli"].default_model == "gpt-6-sol"
    assert policy.providers["claude"].default_model == "claude-opus-5"
    assert policy.providers["cursor"].priority == 20
    assert policy.providers["cursor"].default_model == "gpt-5.6-sol"
    assert policy.providers["ollama"].default_model == "qwen3-coder:30b"
    assert policy.providers["openrouter"].priority == 30
    assert policy.providers["openrouter"].default_model == "glm-5.3-flash"
    assert policy.execution.failover_enabled is True
    assert policy.execution.attempt_timeout_seconds == 90.0
    assert policy.execution.slow_response_seconds == 45.0
    assert policy.execution.cooldown_seconds == 60.0
    assert policy.execution.failure_threshold == 1
    assert policy.execution.max_attempts == 6
    assert policy.applications["platform"].name == "Subactor Platform"
    assert policy.applications["twinstudio"].url == "https://github.com/subactor/twinstudio"
    assert policy.applications["szeptnik-one"].name == "Szeptnik One"
    assert policy.applications["semcod-nfo"].url == "https://github.com/semcod/nfo"
    assert policy.applications["semcod-pfix"].url == "https://github.com/semcod/pfix"
    assert policy.applications["autogrammar-nlp2dsl"].url == (
        "https://github.com/autogrammar/nlp2dsl"
    )


def test_builtin_policy_matches_repository_zai_glm54_default(tmp_path: Path) -> None:
    policy = load_policy_config(environ={}, cwd=tmp_path, defaults_only=True)

    assert policy.source is None
    assert policy.providers["zai"].priority == 0
    assert policy.providers["zai"].default_model == "glm-5.4"
    assert policy.providers["agy"].default_model == "gemini-3.8-flash"
    assert policy.providers["codex"].default_model == "gpt-5.6-sol"
    assert policy.providers["claude"].default_model == "claude-opus-5"
    assert policy.providers["cursor"].priority == 20
    assert policy.providers["cursor"].default_model == "gpt-5.6-sol"
    assert policy.providers["ollama"].default_model == "qwen3-coder:30b"
    assert policy.providers["openrouter"].priority == 30
    assert policy.applications["todo2code"].url == "https://github.com/autogrammar/todo2code"
    assert policy.applications["twinstudio"].name == "TwinStudio"
    assert [(route.provider, route.model) for route in configured_routes("semcod-nfo", "analyze")][0] == (
        "zai",
        "glm-5.4",
    )
    assert configured_routes("semcod-pfix", "repair")[0].model == "glm-5.4"
    assert configured_routes("autogrammar-doql", "translate")[0].provider == "zai"


def test_schema_v3_rejects_slow_threshold_above_attempt_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = _policy_file(tmp_path / "subllm.toml")
    text = policy.read_text(encoding="utf-8")
    execution = """\
[execution]
failover_enabled = true
attempt_timeout_seconds = 12.0
slow_response_seconds = 13.0
cooldown_seconds = 60.0
failure_threshold = 1
max_attempts = 6

"""
    policy.write_text(
        text.replace("schema_version = 2\n", f"schema_version = 3\n\n{execution}", 1),
        encoding="utf-8",
    )
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    with pytest.raises(InvalidPolicyError, match="must not exceed"):
        load_policy_config()


def test_runtime_environment_can_raise_bounded_attempt_deadline() -> None:
    root = Path(__file__).resolve().parents[1]

    policy = load_policy_config(
        environ={
            "SUBLLM_ATTEMPT_TIMEOUT_SECONDS": "30",
            "SUBLLM_SLOW_RESPONSE_SECONDS": "20",
            "SUBLLM_UNCREDITED_COOLDOWN_SECONDS": "7200",
        },
        cwd=root,
    )

    assert policy.execution.attempt_timeout_seconds == 30.0
    assert policy.execution.slow_response_seconds == 20.0
    assert policy.execution.uncredited_cooldown_seconds == 7200.0
    assert policy.execution.max_attempts == 6
    assert policy.source == root / "subllm.toml"


@pytest.mark.parametrize(
    ("environ", "message"),
    (
        ({"SUBLLM_ATTEMPT_TIMEOUT_SECONDS": "not-a-number"}, "must be a number"),
        ({"SUBLLM_ATTEMPT_TIMEOUT_SECONDS": "0"}, "must be from"),
        (
            {
                "SUBLLM_ATTEMPT_TIMEOUT_SECONDS": "15",
                "SUBLLM_SLOW_RESPONSE_SECONDS": "20",
            },
            "must not exceed",
        ),
    ),
)
def test_invalid_runtime_execution_override_fails_closed(
    environ: dict[str, str],
    message: str,
) -> None:
    with pytest.raises(InvalidPolicyError, match=message):
        load_policy_config(environ=environ, cwd=Path(__file__).resolve().parents[1])


def test_priority_can_be_reversed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    policy = _policy_file(
        tmp_path / "subllm.toml",
        cursor_enabled=False,
        agy_enabled=False,
        codex_enabled=False,
        claude_enabled=False,
        ollama_enabled=False,
        zai_priority=20,
        openrouter_priority=10,
    )
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    route = resolve(
        "doctor-agent",
        "repair-proposal",
        environ={"ZAI_API_KEY": "id.secret", "OPENROUTER_API_KEY": "or-key"},
    )
    assert route.provider == "openrouter"
    assert route.priority == 10


def test_role_specific_fallback_survives_default_model_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = _policy_file(
        tmp_path / "subllm.toml",
        cursor_enabled=False,
        zai_enabled=False,
        openrouter_model="grok-4.5",
    )
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    route = resolve(
        "repair-agent",
        "repair-plan",
        environ={"ZAI_API_KEY": "id.secret", "OPENROUTER_API_KEY": "or-key"},
    )
    assert route.provider == "openrouter"
    assert route.model == "glm-5.3"
    assert route.litellm_model == "openrouter/z-ai/glm-5.3"


def test_default_model_deduplicates_the_same_explicit_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = _policy_file(tmp_path / "subllm.toml", openrouter_model="glm-5.3")
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    routes = configured_routes("repair-agent", "repair-plan")
    assert [(route.provider, route.model) for route in routes].count(
        ("openrouter", "glm-5.3")
    ) == 1


def test_all_providers_disabled_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    policy = _policy_file(
        tmp_path / "subllm.toml",
        cursor_enabled=False,
        zai_enabled=False,
        openrouter_enabled=False,
        agy_enabled=False,
        codex_enabled=False,
        claude_enabled=False,
        ollama_enabled=False,
    )
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    with pytest.raises(InvalidPolicyError, match="no enabled candidate"):
        configured_routes("doctor-agent", "repair-proposal")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    (
        ({"openrouter_model": "gemini-3.1-pro-preview"}, "forbidden default model"),
        ({"zai_model": "grok-4.5"}, "unavailable through provider zai"),
        ({"cursor_model": "glm-5.2"}, "unavailable through provider cursor"),
        ({"zai_priority": 20, "openrouter_priority": 20}, "unique priorities"),
    ),
)
def test_invalid_provider_configuration_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, object],
    message: str,
) -> None:
    policy = _policy_file(tmp_path / "subllm.toml", **kwargs)
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    with pytest.raises(InvalidPolicyError, match=message):
        load_policy_config()


def test_application_name_and_url_control_openrouter_attribution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = _policy_file(tmp_path / "subllm.toml")
    text = policy.read_text(encoding="utf-8").replace(
        'name = "doctor-agent"\nurl = "https://github.com/subactor/doctor-agent"',
        'name = "Subactor Doctor"\nurl = "https://subactor.com/doctor"',
    )
    policy.write_text(text, encoding="utf-8")
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    route = next(
        item for item in configured_routes("doctor-agent", "repair-proposal") if item.provider == "openrouter"
    )
    assert route.application == "doctor-agent"
    assert route.application_name == "Subactor Doctor"
    assert route.extra_headers == {
        "HTTP-Referer": "https://subactor.com/doctor",
        "X-OpenRouter-Title": "Subactor Doctor",
    }


@pytest.mark.parametrize(
    ("old", "new", "message"),
    (
        ('name = "doctor-agent"', 'name = ""', "name must be"),
        (
            'url = "https://github.com/subactor/doctor-agent"',
            'url = "http://localhost/doctor"',
            "public HTTPS URL",
        ),
    ),
)
def test_invalid_application_identity_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    old: str,
    new: str,
    message: str,
) -> None:
    policy = _policy_file(tmp_path / "subllm.toml")
    policy.write_text(policy.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy))

    with pytest.raises(InvalidPolicyError, match=message):
        load_policy_config()


def test_root_subllm_toml_disables_cursor_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[1]
    policy_file = root / "subllm.toml"
    policy = load_policy_config(cwd=root)

    assert policy.providers["cursor"].enabled is False
    assert policy.providers["cursor"].priority == 20
    assert policy.providers["zai"].enabled is True
    assert policy.providers["zai"].priority == 0
    assert policy.providers["openrouter"].enabled is True
    assert policy.providers["openrouter"].priority == 30

    monkeypatch.setenv("SUBLLM_POLICY_FILE", str(policy_file))
    routes = configured_routes("doctor-agent", "repair-proposal")
    providers = [r.provider for r in routes]
    assert "cursor" not in providers
    assert providers[0] == "zai"
    assert providers[-3:] == ["openrouter", "minis", "ollama"]


def test_root_subllm_toml_minis_covers_exactly_the_ollama_routes() -> None:
    root = Path(__file__).resolve().parents[1]
    policy = load_policy_config(cwd=root)
    minis = policy.custom_providers["minis"]
    assert minis.api_base == "http://127.0.0.1:21434/v1"
    assert minis.priority > max(
        settings.priority for name, settings in policy.providers.items() if name != "ollama"
    ) + 100
    assert minis.priority < policy.providers["ollama"].priority
    covered = {
        (application, function)
        for application, function in ROUTES
        if application in minis.routes or f"{application}/{function}" in minis.routes
    }
    with_ollama = {
        key for key, route in ROUTES.items()
        if any(candidate.provider == "ollama" for candidate in route.candidates)
    }
    assert covered == with_ollama


def test_resolve_attempt_timeout_hierarchy() -> None:
    from subllm import normalize_timeout_key_part, resolve_attempt_timeout

    assert normalize_timeout_key_part("gemini-3.8-flash") == "GEMINI_3_8_FLASH"
    assert normalize_timeout_key_part("qwen3-coder:30b") == "QWEN3_CODER_30B"

    # Default fallback
    assert resolve_attempt_timeout("agy", "gemini-3.8-flash", environ={}, default=25.0) == 25.0

    # Input size does not increase a configured timeout.
    assert resolve_attempt_timeout("agy", "gemini-3.8-flash", environ={}, default=12.0, input_chars=2000) == 12.0

    # Global default in env
    env = {"SUBLLM_TIMEOUT_DEFAULT": "40"}
    assert resolve_attempt_timeout("agy", "gemini-3.8-flash", environ=env, default=25.0) == 40.0

    # Provider override
    env = {
        "SUBLLM_TIMEOUT_DEFAULT": "40",
        "SUBLLM_TIMEOUT_AGY": "50",
    }
    assert resolve_attempt_timeout("agy", "gemini-3.8-flash", environ=env) == 50.0
    assert resolve_attempt_timeout("zai", "glm-5.3", environ=env) == 40.0

    # Model override
    env = {
        "SUBLLM_TIMEOUT_DEFAULT": "40",
        "SUBLLM_TIMEOUT_AGY": "50",
        "SUBLLM_TIMEOUT_GEMINI_3_8_FLASH": "60",
    }
    assert resolve_attempt_timeout("agy", "gemini-3.8-flash", environ=env) == 60.0

    # Provider + Model override
    env = {
        "SUBLLM_TIMEOUT_DEFAULT": "40",
        "SUBLLM_TIMEOUT_AGY": "50",
        "SUBLLM_TIMEOUT_GEMINI_3_8_FLASH": "60",
        "SUBLLM_TIMEOUT_AGY_GEMINI_3_8_FLASH": "75",
    }
    assert resolve_attempt_timeout("agy", "gemini-3.8-flash", environ=env) == 75.0


def test_project_scratch_does_not_inherit_a_sibling_policy(tmp_path):
    workspace = tmp_path / "workspace"
    sibling = workspace / "subllm"
    sibling.mkdir(parents=True)
    (sibling / "subllm.toml").write_text('schema_version = "incompatible"\n')
    project = workspace / "onedev-agent"
    (project / ".git").mkdir(parents=True)
    scratch = project / ".subactor" / "cache" / "fixture"
    scratch.mkdir(parents=True)
    assert find_policy_file(environ={}, cwd=scratch) is None
    assert load_policy_config(environ={}, cwd=scratch).source is None


def test_explicit_shared_root_and_operator_binding_have_bounded_provenance(tmp_path):
    import hashlib

    workspace = tmp_path / "workspace"
    child = workspace / "child"
    (child / ".git").mkdir(parents=True)
    policy = workspace / "subllm.toml"
    policy.write_text((Path(__file__).resolve().parents[1] / "subllm.toml").read_text())
    assert find_policy_file(environ={}, cwd=child) is None
    selected = load_policy_config(environ={}, cwd=child, scope_root=workspace)
    assert selected.source == policy
    assert selected.source_role == "declared-shared-scope"
    assert selected.source_sha256 == hashlib.sha256(policy.read_bytes()).hexdigest()
    explicit = load_policy_config(environ={"SUBLLM_POLICY_FILE": str(policy)}, cwd=child)
    assert explicit.source_role == "explicit-operator"
    assert explicit.source_sha256 == selected.source_sha256
    relative = load_policy_config(environ={"SUBLLM_POLICY_FILE": "../subllm.toml"}, cwd=child)
    assert relative.source == policy
    assert relative.source_role == "explicit-operator"
    defaults = load_policy_config(environ={"SUBLLM_POLICY_FILE": str(policy)}, cwd=child, defaults_only=True)
    assert defaults.source is None
    assert defaults.source_role == "packaged-defaults"
    assert len(defaults.source_sha256) == 64


@pytest.mark.parametrize("selector", [" ", "\t \n"])
def test_policy_provenance_normalizes_explicit_operator_selector(tmp_path, selector):
    policy = tmp_path / "subllm.toml"
    policy.write_text((Path(__file__).resolve().parents[1] / "subllm.toml").read_text())
    implicit = load_policy_config(environ={"SUBLLM_POLICY_FILE": selector}, cwd=tmp_path)
    assert implicit.source == policy
    assert implicit.source_role == "project"
    shared = load_policy_config(environ={"SUBLLM_POLICY_FILE": selector}, cwd=tmp_path, scope_root=tmp_path)
    assert shared.source_role == "declared-shared-scope"
    explicit = load_policy_config(environ={"SUBLLM_POLICY_FILE": f" {policy}\n"}, cwd=tmp_path)
    assert explicit.source == policy
    assert explicit.source_role == "explicit-operator"
    assert explicit.source_sha256 == implicit.source_sha256


def test_discovery_rejects_scope_escape_symlinks_and_invalid_operator_policy(tmp_path):
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    outside = tmp_path / "outside.toml"
    outside.write_text('schema_version = "invalid"\n')
    (project / "subllm.toml").symlink_to(outside)
    with pytest.raises(InvalidPolicyError, match="symlink"):
        find_policy_file(environ={}, cwd=project)
    with pytest.raises(InvalidPolicyError, match="scope"):
        find_policy_file(environ={}, cwd=project, scope_root=tmp_path / "other")
    with pytest.raises(InvalidPolicyError):
        load_policy_config(environ={"SUBLLM_POLICY_FILE": str(outside)}, cwd=project)


def test_execution_mode_local_only_blocks_cloud_and_cli_with_zero_remote_calls(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from subllm import CompletionError, UnknownRouteError, client_routes, complete
    from subllm.policy_config import is_local_only_route
    from subllm.runtime_profile import ProfileError, capabilities, ollama_parameter_scope

    with pytest.raises(InvalidPolicyError, match="execution_mode"):
        load_policy_config(environ={"SUBLLM_EXECUTION_MODE": "cloud_magic"}, cwd=tmp_path)

    env = {"SUBLLM_EXECUTION_MODE": "local-only", "ZAI_API_KEY": "id.secret", "OPENROUTER_API_KEY": "placeholder"}
    cfg = load_policy_config(environ=env, cwd=tmp_path)
    assert cfg.execution.execution_mode == "local_only"
    monkeypatch.setenv("SUBLLM_EXECUTION_MODE", "local_only")
    assert capabilities()["execution_mode"] == "local_only"

    with ollama_parameter_scope({"num_ctx": 4096, "top_k": 20, "repeat_penalty": 1.1}):
        pass

    assert is_local_only_route(SimpleNamespace(provider="ollama", transport="openai-compatible", api_base="http://127.0.0.1:11434/v1"))
    assert not is_local_only_route(SimpleNamespace(provider="openrouter", transport="openai-compatible", api_base="http://127.0.0.1:11434/v1"))
    assert not is_local_only_route(SimpleNamespace(provider="custom-lan", transport="openai-compatible", api_base="https://192.168.1.50/v1"))
    local_routes = client_routes._select_local_only_routes(
        "repair-agent", "repair-plan", model=None,
        environ={**env, "OLLAMA_API_KEY": "id.secret"},
        credentials=None, pre_routes=None,
    )
    assert local_routes and all(r.api_key == "" for r in local_routes)

    attempts = []

    def fail_discovery(*_args, **_kwargs):
        raise AssertionError("remote discovery ran")

    monkeypatch.setattr(client_routes, "_invoke_route", lambda *a, **kw: attempts.append(1))
    monkeypatch.setattr(client_routes, "available_routes", fail_discovery)

    with pytest.raises(UnknownRouteError):
        complete("missing-app", "missing-fn", [{"role": "user", "content": "hi"}], environ=env)

    with pytest.raises(CompletionError) as blocked:
        complete("platform", "interactive", [{"role": "user", "content": "hi"}], model="grok-4.5", environ=env)
    assert blocked.value.diagnostic_code == "SUBLLM-LOCAL-ONLY-BLOCKED"

    with pytest.raises(CompletionError) as missing_model:
        complete(
            "repair-agent", "repair-plan", [{"role": "user", "content": "hi"}],
            model="nonexistent:9b", environ=env,
        )
    assert missing_model.value.diagnostic_code == "SUBLLM-LOCAL-MODEL-UNAVAILABLE"
    assert attempts == []

    monkeypatch.delenv("SUBLLM_EXECUTION_MODE", raising=False)
    with pytest.raises(ProfileError, match="Ollama API"), ollama_parameter_scope({"num_ctx": 4096}):
        pass


def test_policy_reads_do_not_invoke_lockerless_when_lockerless_source_enabled(monkeypatch) -> None:
    from subllm import credential_env
    from subllm.policy_config import resolve_attempt_timeout

    def forbidden_lockerless(*_args, **_kwargs):
        raise AssertionError("load_lockerless_environment should not run for policy settings")

    monkeypatch.setattr(credential_env, "load_lockerless_environment", forbidden_lockerless)
    env = {
        "SUBLLM_CREDENTIAL_SOURCE": "lockerless",
        "SUBLLM_EXECUTION_MODE": "local_only",
        "SUBLLM_ATTEMPT_TIMEOUT_SECONDS": "42",
        "SUBLLM_LOCKERLESS_CREDENTIALS_FILE": "/nonexistent/lockerless.json",
    }
    cfg = load_policy_config(environ=env)
    assert cfg.execution.execution_mode == "local_only"
    assert resolve_attempt_timeout("ollama", "d1:3b", environ=env) == 42.0


