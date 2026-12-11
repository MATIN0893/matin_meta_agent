import asyncio
from unittest.mock import patch

from core.restorer import (
    diagnose_repo,
    format_report,
    parse_restore_intent,
    run_restore_skill,
    skill_diagnose,
    skill_restore,
    skill_status,
)
from core.skills import SkillResult

BROKEN_REPORT = {
    "success": True,
    "repo": "MATIN0893/matin-agent",
    "branch": "main",
    "files": 3,
    "py_checked": 1,
    "problems": [
        {"kind": "syntax", "path": "main.py", "line": 1, "error": "invalid syntax"}
    ],
    "empty_files": [],
    "description": "",
    "html_url": "",
}

CLEAN_REPORT = {**BROKEN_REPORT, "problems": [], "empty_files": []}


def test_owner_repo_keeps_full_name():
    from core.restorer import _owner_repo

    assert _owner_repo("MATIN0893/matin-agent") == "MATIN0893/matin-agent"


def test_owner_repo_adds_owner():
    from core.restorer import _owner_repo

    with patch("config.settings.GITHUB_USERNAME", "MATIN0893"):
        assert _owner_repo("matin-agent") == "MATIN0893/matin-agent"


def test_owner_repo_reads_github_url():
    from core.restorer import _owner_repo

    assert (
        _owner_repo("https://github.com/MATIN0893/matin-agent")
        == "MATIN0893/matin-agent"
    )


def test_parse_restore_intent_forms():
    assert parse_restore_intent("восстанови matin-agent") == (
        "repo_restore",
        "matin-agent",
    )
    assert parse_restore_intent("восстанови репозиторий matin-agent") == (
        "repo_restore",
        "matin-agent",
    )
    assert parse_restore_intent("Восстанови репозиторий MATIN0893/matin-agent") == (
        "repo_restore",
        "MATIN0893/matin-agent",
    )
    assert parse_restore_intent("почини репозиторий matin-agent") == (
        "repo_restore",
        "matin-agent",
    )
    assert parse_restore_intent("пересобери репо matin-agent") == (
        "repo_restore",
        "matin-agent",
    )
    assert parse_restore_intent(
        "восстанови https://github.com/MATIN0893/matin-agent"
    ) == ("repo_restore", "MATIN0893/matin-agent")


def test_parse_restore_intent_ignores_everyday_phrases():
    assert parse_restore_intent("Привет!") is None
    assert parse_restore_intent("исправь ошибку 429 в app/main.py") is None
    assert parse_restore_intent("почини matin-forge-cloud") is None
    assert parse_restore_intent("перезапусти matin-forge-cloud") is None
    assert parse_restore_intent("восстанови") is None
    assert parse_restore_intent("/skills") is None
    assert parse_restore_intent("") is None


def test_diagnose_repo_finds_syntax_error():
    with (
        patch("core.restorer.check_repo_exists", return_value={"exists": True}),
        patch(
            "core.restorer.get_repo_metadata",
            return_value={
                "success": True,
                "default_branch": "main",
                "description": "",
                "html_url": "",
            },
        ),
        patch(
            "core.restorer.get_repo_files_list",
            return_value=["main.py", "README.md"],
        ),
        patch(
            "core.restorer.get_repo_file_content",
            return_value={"success": True, "content": "def f(:\n"},
        ),
    ):
        report = diagnose_repo("matin-agent")

    assert report["success"] is True
    assert report["branch"] == "main"
    assert report["files"] == 2
    assert report["problems"][0]["kind"] == "syntax"
    assert report["problems"][0]["path"] == "main.py"


def test_diagnose_repo_reports_missing_repo():
    with patch(
        "core.restorer.check_repo_exists",
        return_value={"exists": False, "message": "Not Found"},
    ):
        report = diagnose_repo("нет-такого")

    assert report["success"] is False
    assert report["not_found"] is True
    assert "Not Found" in report["reason"]


def test_skill_status_ok():
    with (
        patch("core.restorer.check_repo_exists", return_value={"exists": True}),
        patch(
            "core.restorer.get_repo_metadata",
            return_value={"success": True, "default_branch": "main"},
        ),
        patch("core.restorer.get_repo_files_list", return_value=["a.py"]),
    ):
        result = skill_status("matin-agent")

    assert result.success is True
    assert result.target == "MATIN0893/matin-agent"
    assert result.data["files"] == 1


def test_skill_diagnose_flags_problems():
    with patch("core.restorer.diagnose_repo", return_value=BROKEN_REPORT):
        result = skill_diagnose("matin-agent")

    assert result.success is False
    assert "1" in result.summary


def test_skill_restore_fixes_and_pushes():
    with (
        patch(
            "core.restorer.diagnose_repo",
            side_effect=[BROKEN_REPORT, CLEAN_REPORT],
        ),
        patch(
            "core.restorer.get_repo_file_content",
            return_value={"success": True, "content": "def f(:\n"},
        ),
        patch(
            "core.restorer._fix_file",
            return_value={"success": True, "fixed_code": "def f():\n    pass\n"},
        ),
        patch(
            "core.restorer.push_project",
            return_value="https://github.com/MATIN0893/matin-agent/commit/abc",
        ) as push,
    ):
        result = skill_restore("matin-agent")

    assert result.success is True
    push.assert_called_once()
    assert "main.py" in result.summary
    assert result.data["commit_url"].endswith("/commit/abc")
    assert result.data["remaining"] == []


def test_skill_restore_fails_when_repo_missing():
    missing = {
        "success": False,
        "not_found": True,
        "repo": "MATIN0893/nope",
        "reason": "репозиторий не найден",
        "problems": [],
    }
    with patch("core.restorer.diagnose_repo", return_value=missing):
        result = skill_restore("nope")

    assert result.success is False
    assert "не найден" in result.summary


def test_skill_restore_stops_when_nothing_to_fix():
    with patch("core.restorer.diagnose_repo", return_value=CLEAN_REPORT):
        result = skill_restore("matin-agent")

    assert result.success is True
    assert "восстанавливать нечего" in result.summary


def test_skill_restore_reports_unfixable_file():
    with (
        patch("core.restorer.diagnose_repo", return_value=BROKEN_REPORT),
        patch(
            "core.restorer.get_repo_file_content",
            return_value={"success": True, "content": "def f(:\n"},
        ),
        patch(
            "core.restorer._fix_file",
            return_value={"success": False, "reason": "LLM недоступен"},
        ),
    ):
        result = skill_restore("matin-agent")

    assert result.success is False
    assert "починить не удалось" in result.summary
    assert result.data["failed"][0]["reason"] == "LLM недоступен"


def test_run_restore_skill_uses_registry():
    expected = SkillResult("repo_restore", True, "ok")
    with patch(
        "core.restorer.skill_registry.run", return_value=expected
    ) as run:
        result = run_restore_skill("repo_restore", "matin-agent")

    run.assert_called_once_with("repo_restore", target="matin-agent")
    assert result is expected


def test_format_report_hides_problem_details():
    result = SkillResult(
        "repo_diagnose",
        False,
        "найдено проблем — 1",
        target="MATIN0893/matin-agent",
        data={"problems": BROKEN_REPORT["problems"]},
    )

    text = format_report(result)

    assert "MATIN RESTORER" in text
    assert "`main.py`, строка 1" in text
    assert "invalid syntax" in text


def test_format_report_hints_when_repo_missing():
    result = SkillResult(
        "repo_status",
        False,
        "Репозиторий `x` не найден",
        target="x",
        data={"exists": False},
    )

    text = format_report(result)

    assert "восстанови matin-agent" in text


def test_maybe_handle_routes_restore_intent():
    from core.chat_agent import maybe_handle

    expected = SkillResult("repo_restore", True, "всё хорошо")
    with (
        patch("core.chat_agent.run_restore_skill", return_value=expected) as run,
        patch("core.chat_agent.format_report", return_value="ОТЧЁТ") as fmt,
    ):
        reply = asyncio.run(maybe_handle("восстанови matin-agent"))

    run.assert_called_once_with("repo_restore", "matin-agent")
    fmt.assert_called_once_with(expected)
    assert reply == "ОТЧЁТ"


def test_maybe_handle_leaves_restart_intent_alone():
    import os

    from core.chat_agent import maybe_handle

    with patch("core.chat_agent.run_restore_skill") as run, patch.dict(
        os.environ, {}, clear=False
    ):
        os.environ.pop("RENDER_API_KEY", None)
        reply = asyncio.run(maybe_handle("перезапусти matin-forge-cloud"))

    run.assert_not_called()
    assert "RENDER_API_KEY" in reply
