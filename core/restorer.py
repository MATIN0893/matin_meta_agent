"""MATIN RESTORER — агент восстановления репозиториев.

Читает репозитории через GitHub API (без клона, работает на Render 24/7),
находит поломки, чинит их через LLM и коммитит обратно.

Скиллы:
- ``repo_status``    — быстрая проверка: существует ли репозиторий и что в нём
- ``repo_diagnose``  — глубокая диагностика: скачивает .py и проверяет синтаксис
- ``repo_restore``   — чинит найденные поломки и коммитит
"""

import ast
import logging
import re
from typing import Any

from core.skills import Skill, SkillResult, skill_registry
from services.github_service import (
    check_repo_exists,
    get_repo_file_content,
    get_repo_files_list,
    get_repo_metadata,
    push_project,
)

logger = logging.getLogger("MATIN.RESTORER")

RESTORER_AGENT_ID = "matin-restorer"
MAX_CHECKED_FILES = 40
RESTORE_VERBS = "восстанови|восстановить|пересобери|пересобрать|отремонтируй"

RESTORE_RE = re.compile(
    rf"^\s*(?:{RESTORE_VERBS})\s+"
    r"(?:(?:репозиторий|репо|проект)\s*:?\s*)?"
    r"(?P<target>[A-Za-z0-9_.\-/]+)\s*$",
    re.IGNORECASE,
)
REPAIR_REPO_RE = re.compile(
    r"^\s*(?:почини|исправь)\s+(?:репозиторий|репо)\s*:?\s*"
    r"(?P<target>[A-Za-z0-9_.\-/]+)\s*$",
    re.IGNORECASE,
)
RESTORE_ANY_RE = re.compile(
    rf"^\s*(?:{RESTORE_VERBS}|почини|исправь)\s+(?P<rest>.+)$",
    re.IGNORECASE,
)
GITHUB_URL_RE = re.compile(
    r"github\.com/([A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+)", re.IGNORECASE
)


def _owner_repo(target: str) -> str:
    """Имя репозитория: URL → owner/repo, иначе добавляет владельца."""
    raw = (target or "").strip().strip("`'\"<>")
    if raw.lower().startswith(("http://", "https://", "www.")):
        match = GITHUB_URL_RE.search(raw)
        if match:
            return match.group(1)
    if "/" in raw:
        return raw
    try:
        from config.settings import GITHUB_USERNAME

        owner = GITHUB_USERNAME or "MATIN0893"
    except Exception:  # noqa: BLE001
        owner = "MATIN0893"
    return f"{owner}/{raw}"


def _syntax_problem(path: str, exc: SyntaxError) -> dict[str, Any]:
    return {
        "kind": "syntax",
        "path": path,
        "line": exc.lineno or 0,
        "error": exc.msg or "SyntaxError",
    }


def diagnose_repo(repo_name: str) -> dict[str, Any]:
    """READ-ONLY: проверяет целостность репозитория через GitHub API."""
    full = _owner_repo(repo_name)
    exists = check_repo_exists(full)
    if not exists.get("exists"):
        return {
            "success": False,
            "not_found": True,
            "repo": full,
            "reason": exists.get("message", "репозиторий не найден"),
            "problems": [],
        }

    meta = get_repo_metadata(full)
    branch = meta.get("default_branch", "main") if meta.get("success") else "main"

    files = get_repo_files_list(full, branch=branch)
    if not files:
        return {
            "success": False,
            "repo": full,
            "branch": branch,
            "reason": "в репозитории нет файлов",
            "problems": [],
        }

    problems: list[dict[str, Any]] = []
    empty_files: list[str] = []
    checked = 0

    for path in files:
        if not path.endswith(".py") or checked >= MAX_CHECKED_FILES:
            continue
        content_res = get_repo_file_content(full, path, branch=branch)
        if not content_res.get("success"):
            continue
        checked += 1
        content = content_res.get("content") or ""
        if not content.strip():
            empty_files.append(path)
            problems.append({"kind": "empty", "path": path})
            continue
        try:
            ast.parse(content)
        except SyntaxError as exc:
            problems.append(_syntax_problem(path, exc))

    return {
        "success": True,
        "repo": full,
        "branch": branch,
        "files": len(files),
        "py_checked": checked,
        "problems": problems,
        "empty_files": empty_files,
        "description": meta.get("description", ""),
        "html_url": meta.get("html_url", ""),
    }


def _fix_file(repo: str, path: str, original: str, problem: dict[str, Any]) -> dict:
    from engine.self_heal import generate_patch

    error_logs = (
        f'File "{path}", line {problem.get("line", 0)}, in <module>\n'
        f'SyntaxError: {problem.get("error", "invalid syntax")}'
    )
    patch = generate_patch(
        repo_name=repo,
        file_path=path,
        original_code=original,
        error_logs=error_logs,
    )
    fixed = (patch or {}).get("fixed_code", "")
    if patch.get("success") and fixed:
        try:
            ast.parse(fixed)
        except SyntaxError as exc:
            return {"success": False, "reason": f"патч не прошёл проверку: {exc.msg}"}
    return patch


def skill_status(target: str = "", **_kwargs: Any) -> SkillResult:
    full = _owner_repo(target)
    exists = check_repo_exists(full)
    if not exists.get("exists"):
        return SkillResult(
            skill="repo_status",
            success=False,
            summary=f"Репозиторий `{full}` не найден: {exists.get('message')}",
            target=full,
            data={"exists": False},
        )

    meta = get_repo_metadata(full)
    branch = meta.get("default_branch", "main") if meta.get("success") else "main"
    files = get_repo_files_list(full, branch=branch)
    data = {
        "exists": True,
        "repo": full,
        "branch": branch,
        "files": len(files),
        "private": meta.get("private", False),
        "html_url": meta.get("html_url", ""),
        "description": meta.get("description", ""),
    }
    return SkillResult(
        skill="repo_status",
        success=True,
        summary=f"`{full}`: ветка `{branch}`, файлов {len(files)}",
        target=full,
        data=data,
    )


def skill_diagnose(target: str = "", **_kwargs: Any) -> SkillResult:
    report = diagnose_repo(target)
    if not report.get("success"):
        return SkillResult(
            skill="repo_diagnose",
            success=False,
            summary=f"`{report.get('repo', target)}`: {report.get('reason')}",
            target=report.get("repo", target),
            data=report,
        )

    problems = report.get("problems") or []
    if not problems:
        summary = (
            f"`{report['repo']}`: поломок не найдено "
            f"(проверено {report.get('py_checked', 0)} Python-файлов)"
        )
    else:
        summary = (
            f"`{report['repo']}`: найдено проблем — {len(problems)} "
            f"(проверено {report.get('py_checked', 0)} Python-файлов)"
        )
    return SkillResult(
        skill="repo_diagnose",
        success=not problems,
        summary=summary,
        target=report["repo"],
        data=report,
    )


def skill_restore(target: str = "", **_kwargs: Any) -> SkillResult:
    report = diagnose_repo(target)
    repo = report.get("repo", target)
    if not report.get("success"):
        return SkillResult(
            skill="repo_restore",
            success=False,
            summary=f"`{repo}`: {report.get('reason')}",
            target=repo,
            data=report,
        )

    problems = report.get("problems") or []
    if not problems:
        return SkillResult(
            skill="repo_restore",
            success=True,
            summary=(
                f"`{repo}`: поломок не найдено, восстанавливать нечего "
                f"(файлов: {report.get('files')})"
            ),
            target=repo,
            data=report,
        )

    branch = report.get("branch", "main")
    fixed: dict[str, str] = {}
    failed: list[dict[str, str]] = []

    for problem in problems:
        path = problem.get("path", "")
        if not path or path in fixed:
            continue
        content_res = get_repo_file_content(repo, path, branch=branch)
        if not content_res.get("success"):
            failed.append({"path": path, "reason": "не удалось прочитать файл"})
            continue
        if problem.get("kind") == "empty":
            failed.append({"path": path, "reason": "файл пустой, нужен контекст"})
            continue
        patch = _fix_file(repo, path, content_res.get("content") or "", problem)
        if not patch.get("success"):
            failed.append({"path": path, "reason": patch.get("reason", "патч не сошёлся")})
            continue
        fixed[path] = patch.get("fixed_code", "")

    if not fixed:
        return SkillResult(
            skill="repo_restore",
            success=False,
            summary=f"`{repo}`: починить не удалось ({len(failed)} из {len(problems)})",
            target=repo,
            data={**report, "fixed": [], "failed": failed},
        )

    try:
        url = push_project(
            repo,
            fixed,
            commit_message=f"fix(restore): auto-repair {len(fixed)} file(s) by matin-restorer",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[RESTORER] push не удался для %s: %s", repo, exc)
        return SkillResult(
            skill="repo_restore",
            success=False,
            summary=f"`{repo}`: коммит не удался — {exc}",
            target=repo,
            data={**report, "fixed": list(fixed), "failed": failed},
        )

    recheck = diagnose_repo(repo)
    remaining = recheck.get("problems") or []
    ok = not remaining
    done = ", ".join(f"`{p}`" for p in fixed)
    if ok:
        summary = f"`{repo}`: восстановлено {len(fixed)} файл(ов) — {done}"
    else:
        summary = (
            f"`{repo}`: исправлено {len(fixed)} файл(ов) — {done}, "
            f"осталось проблем: {len(remaining)}"
        )

    return SkillResult(
        skill="repo_restore",
        success=ok,
        summary=summary,
        target=repo,
        data={
            **report,
            "fixed": list(fixed),
            "failed": failed,
            "remaining": remaining,
            "commit_url": url,
        },
    )


def parse_restore_intent(text: str) -> tuple[str, str] | None:
    """Распознаёт просьбу восстановить репозиторий. ``(skill, target)`` или None."""
    raw = (text or "").strip()
    if not raw or raw.startswith("/"):
        return None

    for pattern in (RESTORE_RE, REPAIR_REPO_RE):
        match = pattern.match(raw)
        if match:
            target = (match.groupdict().get("target") or "").strip().strip("`'\"")
            if target:
                return "repo_restore", target

    loose = RESTORE_ANY_RE.match(raw)
    if loose:
        url_match = GITHUB_URL_RE.search(loose.group("rest") or "")
        if url_match:
            return "repo_restore", url_match.group(1)
    return None


def _problem_lines(data: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for problem in (data.get("problems") or [])[:8]:
        if problem.get("kind") == "syntax":
            lines.append(
                f"- `{problem.get('path')}`, строка {problem.get('line')}: "
                f"{problem.get('error')}"
            )
        else:
            lines.append(f"- `{problem.get('path')}`: файл пустой")
    remaining = len(data.get("problems") or []) - 8
    if remaining > 0:
        lines.append(f"- … и ещё {remaining}")
    return lines


def format_report(result: SkillResult) -> str:
    """Говорит с человеком: короткий отчёт в Markdown для Telegram."""
    head = "🔧 **MATIN RESTORER**" if result.success else "⚠️ **MATIN RESTORER**"
    body = [head, "", result.summary]

    data = result.data or {}
    if data.get("problems"):
        body.extend(["", "**Что было сломано:**", *_problem_lines(data)])

    if data.get("failed"):
        body.extend(["", "**Не починилось:**"])
        for item in data.get("failed", [])[:5]:
            body.append(f"- `{item.get('path')}`: {item.get('reason')}")

    if data.get("commit_url"):
        body.extend(["", f"Коммит: {data['commit_url']}"])

    if not result.success and (data.get("not_found") or data.get("exists") is False):
        body.extend(["", "Напиши имя репозитория так: `восстанови matin-agent`."])

    return "\n".join(body)


def run_restore_skill(skill_name: str, target: str) -> SkillResult:
    return skill_registry.run(skill_name, target=target)


def _register() -> None:
    if skill_registry.get("repo_status"):
        return
    skill_registry.register(
        Skill(
            name="repo_status",
            title="Статус репозитория",
            description="Проверяет, существует ли репозиторий и сколько в нём файлов",
            handler=skill_status,
            permissions=("github.read",),
        )
    )
    skill_registry.register(
        Skill(
            name="repo_diagnose",
            title="Диагностика репозитория",
            description="Скачивает Python-файлы и ищет синтаксические поломки",
            handler=skill_diagnose,
            permissions=("github.read",),
        )
    )
    skill_registry.register(
        Skill(
            name="repo_restore",
            title="Восстановление репозитория",
            description="Чинит найденные поломки через LLM и коммитит обратно",
            handler=skill_restore,
            permissions=("github.read", "github.write"),
        )
    )


_register()
