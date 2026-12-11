from core.skills import Skill, SkillRegistry, SkillResult, skill_registry


def _ok(target="", **_kwargs):
    return SkillResult("", True, "pong", target=target)


def test_registry_has_restorer_skills():
    names = set(skill_registry.names())
    assert {"repo_status", "repo_diagnose", "repo_restore"} <= names


def test_register_get_and_find():
    reg = SkillRegistry()
    skill = Skill(
        name="ping",
        title="Ping",
        description="отвечает понгом",
        handler=_ok,
        target_required=False,
    )
    reg.register(skill)

    assert reg.get("ping") is skill
    assert reg.names() == ["ping"]
    assert reg.find("ping") is skill
    assert reg.find("понгом") is skill
    assert reg.find("нет такого") is None
    assert reg.find("") is None


def test_register_requires_name():
    reg = SkillRegistry()
    try:
        reg.register(Skill(name="", title="t", description="d", handler=_ok))
    except ValueError:
        passed = True
    else:
        passed = False
    assert passed


def test_run_wraps_result_and_target():
    reg = SkillRegistry()
    reg.register(
        Skill(
            name="ping",
            title="Ping",
            description="d",
            handler=_ok,
            target_required=False,
        )
    )

    result = reg.run("ping", target="repo-x")

    assert result.success is True
    assert result.summary == "pong"
    assert result.skill == "ping"
    assert result.target == "repo-x"
    assert result.elapsed >= 0.0


def test_run_coerces_plain_return_value():
    reg = SkillRegistry()
    reg.register(
        Skill(
            name="plain",
            title="Plain",
            description="d",
            handler=lambda target="", **_kw: "готово",
            target_required=False,
        )
    )

    result = reg.run("plain")

    assert result.success is True
    assert result.summary == "готово"
    assert result.skill == "plain"


def test_run_requires_target_when_declared():
    reg = SkillRegistry()
    reg.register(Skill(name="repo_status", title="t", description="d", handler=_ok))

    result = reg.run("repo_status")

    assert result.success is False
    assert "нужен репозиторий" in result.summary


def test_run_unknown_skill_is_not_an_error():
    reg = SkillRegistry()

    result = reg.run("missing-skill", target="x")

    assert result.success is False
    assert "нет в реестре" in result.summary


def test_run_swallows_handler_exception():
    def boom(target="", **_kwargs):
        raise RuntimeError("взрыв")

    reg = SkillRegistry()
    reg.register(
        Skill(name="boom", title="Boom", description="d", handler=boom, target_required=False)
    )

    result = reg.run("boom")

    assert result.success is False
    assert "упал" in result.summary
    assert "взрыв" in result.summary


def test_result_to_dict():
    result = SkillResult("s", True, "ok", target="x", data={"a": 1}, elapsed=0.5)

    payload = result.to_dict()

    assert payload["skill"] == "s"
    assert payload["target"] == "x"
    assert payload["data"] == {"a": 1}
    assert payload["elapsed"] == 0.5
