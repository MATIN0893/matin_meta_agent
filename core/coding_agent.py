import hashlib
import json
import logging
import os
import re
import sys
import uuid

from core.llm_client import call_llm
from services.coding_workspace import CodingWorkspace

logger = logging.getLogger("MATIN.CODING_AGENT")

CODING_INTENT_RE = re.compile(
    r"(?i)\b(напиши|написать|создай|создать|сделай|сделать|реализуй|реализовать|"
    r"исправь|исправить|добавь|добавить|отрефактори|перепиши|переписать|"
    r"напиши\s+с\s+нуля|сгенерируй)\b[^.!?\n]{0,120}\b"
    r"(код|программ\w*|скрипт\w*|функци\w*|модул\w*|тест\w*|фич\w*|бот\w*|"
    r"сайт\w*|сервис\w*|проект\w*|игр\w*|api|cli|парсер\w*)\b"
)

PROFESSIONAL_TOOLS_RE = re.compile(
    r"(?i)\b(терминал|shell|bash|python|git|pytest|vim|visual\s*studio|vscode|дебаг|debug)\b"
)

DEFAULT_MAX_STEPS = 18
DEFAULT_LLM_TIMEOUT = 60.0
DEFAULT_CMD_TIMEOUT = 180

AGENT_SYSTEM_PROMPT = """Ты — MATIN SENIOR CODER, профессиональный инженер-программист в облачной среде.
У тебя есть настоящий терминал (shell), файловая система и git в рабочей директории репозитория.
Ты работаешь автономно и обязан довести задачу до проверенного результата:
1. Осмотри проект (list, read) перед изменениями.
2. Пиши полный, рабочий код без заглушек и TODO.
3. Проверяй себя: запускай тесты (pytest) или compileall, исправляй ошибки.
4. Когда всё готово и проверки проходят — заверши работу.

ФОРМАТ ОТВЕТА: строго один JSON-объект без markdown и без текста вокруг:
{"thought": "краткое рассуждение", "action": "run|write|read|list|finish", "cmd": "shell-команда", "path": "путь относительно репозитория", "content": "содержимое файла", "summary": "итог для пользователя"}
Правила:
- Одно действие за шаг. Для run заполняй cmd. Для write — path и content (полный файл). Для read/list — path. Для finish — summary.
- Пути только относительные, внутри репозитория. Никаких секретов в коде.
- Не используй sudo, не выходи за пределы рабочей директории, не делай force-push.
- Если проверка не прошла — исправляй и проверяй снова."""


def is_coding_intent(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or raw.startswith("/") or len(raw) > 2000:
        return False
    if raw.endswith("?"):
        return False
    return bool(CODING_INTENT_RE.search(raw))


def extract_repo(text: str) -> str:
    match = re.search(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b", text or "")
    return match.group(1) if match else ""


def project_name_from_prompt(prompt: str) -> str:
    words = re.findall(r"[a-zA-Z0-9]+", prompt.lower())
    meaningful = [w for w in words if w not in {"напиши", "создай", "сделай", "проект", "код", "python", "на", "для"}]
    slug = "-".join(meaningful[:3])[:24].strip("-")
    if not slug:
        slug = hashlib.sha1((prompt or "task").encode("utf-8")).hexdigest()[:8]
    return f"matin-{slug}"


def parse_action(raw: str) -> dict:
    if not raw or not isinstance(raw, str):
        return {}
    cleaned = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()

    candidates = [cleaned]
    start = cleaned.find("{")
    if start > 0:
        candidates.append(cleaned[start:])

    for candidate in candidates:
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        try:
            data, _ = json.JSONDecoder().raw_decode(candidate)
            if isinstance(data, dict):
                return data
        except Exception:
            pass

    try:
        from json_repair import repair_json
        data = repair_json(cleaned, return_objects=True)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _tail(text: str, limit: int = 1500) -> str:
    text = text or ""
    return text[-limit:] if len(text) > limit else text


def _checks(ws: CodingWorkspace) -> tuple:
    tree = ws.tree(500)
    has_pytest = any(f.startswith("tests/") and f.endswith(".py") for f in tree) or "pytest.ini" in tree
    py_files = [f for f in tree if f.endswith(".py")]
    python = f'"{sys.executable}"'
    if has_pytest:
        res = ws.run(f"{python} -m pytest -q", timeout=240)
        return res["ok"], "pytest:\n" + _tail(res["output"])
    if py_files:
        res = ws.run(f"{python} -m compileall -q .", timeout=120)
        return res["ok"], "compileall:\n" + _tail(res["output"])
    return True, "Проверок нет (нет Python-файлов)."


def _create_remote_repo(name: str) -> str:
    from services.github_service import get_github_client
    gh = get_github_client()
    user = gh.get_user()
    repo = user.create_repo(name, private=True)
    return repo.full_name


def _publish_new_repo(ws: CodingWorkspace, prompt: str) -> str:
    slug = project_name_from_prompt(prompt)
    try:
        full_name = _create_remote_repo(slug)
    except Exception:
        suffix = hashlib.sha1((prompt or "").encode("utf-8")).hexdigest()[:4]
        full_name = _create_remote_repo(f"{slug}-{suffix}")
    ws.repo = full_name
    ws.set_remote()
    return full_name


def run_coding_task(
    task_prompt: str,
    repo: str = "",
    branch: str = "main",
    notify=None,
    max_steps: int | None = None,
    llm_call=None,
    workspace: CodingWorkspace = None,
    token: str | None = None,
    allow_push: bool = True,
    should_cancel=None,
) -> str:
    token = os.getenv("GITHUB_TOKEN", "") if token is None else token
    max_steps = int(max_steps or os.getenv("MATIN_CODING_MAX_STEPS", str(DEFAULT_MAX_STEPS)))
    llm_timeout = float(os.getenv("MATIN_CODING_LLM_TIMEOUT", str(DEFAULT_LLM_TIMEOUT)))
    cmd_timeout = int(os.getenv("MATIN_CODING_CMD_TIMEOUT", str(DEFAULT_CMD_TIMEOUT)))

    def report(msg: str):
        if notify:
            try:
                notify(msg)
            except Exception as e:
                logger.warning(f"[CODING] notify error: {e}")

    if llm_call is None:
        def llm_call(messages):
            return call_llm(messages, temperature=0.2, max_tokens=4096, timeout=llm_timeout)

    name = "task-" + hashlib.sha1((task_prompt or "task").encode("utf-8")).hexdigest()[:8]
    name += "-" + uuid.uuid4().hex[:6]
    ws = workspace or CodingWorkspace(name=name, repo=repo, branch=branch, token=token)

    try:
        report(f"Готовлю рабочую директорию {ws.path}")
        if repo:
            report(f"Клонирую {repo} ({branch})...")
            if not ws.clone():
                return (
                    f"❌ **MATIN CODER: не удалось клонировать `{repo}`**\n\n"
                    f"```\n{_tail(ws.last_clone_error, 1200)}\n```\n"
                    "Проверь GITHUB_TOKEN и доступ к репозиторию."
                )
        else:
            report("Создаю новый git-репозиторий...")
            ws.create_local_repo()

        tree = ws.tree(300)
        tree_text = "\n".join(tree) if tree else "(пусто)"
        messages = [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"ЗАДАЧА: {task_prompt}\n"
                f"РЕПОЗИТОРИЙ: {ws.repo or '(новый проект)'} | ветка: {ws.branch}\n"
                f"ФАЙЛЫ В РАБОЧЕЙ ДИРЕКТОРИИ:\n{tree_text}\n\n"
                "Начни работу. Отвечай только JSON-действием."
            )},
        ]

        finished = False
        steps_done = 0
        last_check = "не запускались"
        check_failed = False
        verified_ok = False
        final_summary = ""
        cancelled = False

        for step in range(1, max_steps + 1):
            if should_cancel and should_cancel():
                cancelled = True
                break
            steps_done = step

            if len(messages) > 14:
                messages = [messages[0], messages[1]] + messages[-10:]

            if finished:
                report(f"Шаг {step}: проверяю проект...")
                ok, check_output = _checks(ws)
                last_check = check_output
                if ok:
                    check_failed = False
                    verified_ok = True
                    break
                check_failed = True
                messages.append({"role": "user", "content": (
                    "ПРОВЕРКА НЕ ПРОЙДЕНА. Исправь ошибки и проверь снова.\n" + _tail(check_output, 3000)
                )})
                finished = False
                continue

            raw = llm_call(messages)
            action = parse_action(raw)
            kind = str(action.get("action", "")).lower()

            if not kind:
                messages.append({"role": "assistant", "content": raw[:4000]})
                messages.append({"role": "user", "content": "ОТВЕТ НЕ РАСПОЗНАН. Верни строго один JSON-объект действия."})
                continue

            if kind in ("finish", "done", "complete"):
                final_summary = str(action.get("summary", "")).strip()
                finished = True
                continue

            messages.append({"role": "assistant", "content": json.dumps(action, ensure_ascii=False)[:4000]})

            if kind == "run":
                cmd = str(action.get("cmd", ""))
                report(f"Шаг {step}: $ {cmd[:120]}")
                res = ws.run(cmd, timeout=cmd_timeout, cwd=str(action.get("cwd", "")))
                observation = f"exit={res['exit_code']}\n{res['output']}"
            elif kind == "write":
                path = str(action.get("path", ""))
                content = str(action.get("content", ""))
                has_secret, labels = (False, [])
                try:
                    from core.security import security_guard
                    has_secret, labels = security_guard.contains_secrets(content)
                except Exception:
                    pass
                if has_secret:
                    report(f"⚠️ Security Guard: маскирую секреты в {path} ({','.join(labels)})")
                    from core.security import security_guard
                    content = security_guard.sanitize_secrets(content)
                report(f"Шаг {step}: пишу {path}")
                observation = ws.write(path, content)
            elif kind == "read":
                report(f"Шаг {step}: читаю {action.get('path', '')}")
                observation = ws.read(str(action.get("path", "")))
            elif kind == "list":
                path = str(action.get("path", "."))
                report(f"Шаг {step}: смотрю {path}")
                items = ws.list_dir(path)
                observation = "\n".join(items) if items else f"(пусто) {path}"
            else:
                observation = f"[ERROR] Неизвестное действие: {kind}. Доступно: run, write, read, list, finish."

            messages.append({"role": "user", "content": "НАБЛЮДЕНИЕ:\n" + _tail(observation, 3000)})

        changed = ws.changed_files() if ws.has_git() else []
        commit_sha = ""
        push_result = ""

        if cancelled:
            return (
                "🛑 **MATIN CODER остановлен**\n\n"
                f"Задача: {task_prompt[:300]}\n"
                f"Шагов до остановки: {steps_done}\n"
                "Изменения остались только в рабочей директории (без коммита и пуша)."
            )

        if not verified_ok:
            report("Финальная проверка перед коммитом...")
            ok, check_output = _checks(ws)
            last_check = check_output
            if not ok:
                check_failed = True

        if changed:
            report(f"Коммичу {len(changed)} файл(ов)...")
            commit = ws.commit_all(f"feat: {task_prompt[:80]}")
            if commit["ok"]:
                commit_sha = ws.last_commit()
            else:
                push_result = "коммит не создан"

            if not check_failed and allow_push:
                if ws.repo and not ws.token:
                    push_result = "пуш пропущен: GITHUB_TOKEN не задан"
                else:
                    try:
                        if not ws.repo:
                            report("Создаю репозиторий на GitHub...")
                            _publish_new_repo(ws, task_prompt)
                        report("Пушу в GitHub...")
                        res = ws.push()
                        push_result = "✅ запушено" if res["ok"] else f"❌ ошибка пуша:\n{_tail(res['output'], 800)}"
                    except Exception as e:
                        push_result = f"❌ ошибка публикации: {e}"
            elif check_failed:
                push_result = "пуш пропущен: проверки не прошли"
            elif not allow_push:
                push_result = "пуш отключён"

        if check_failed:
            status_icon = "❌"
        elif changed and push_result.startswith("✅"):
            status_icon = "✅"
        else:
            status_icon = "⚠️"

        changed_text = "\n".join(f"• `{f}`" for f in changed[:20]) if changed else "• (изменений нет)"
        summary_line = f"\n\n**Итог агента:** {final_summary[:600]}" if final_summary else ""

        report_block = (
            f"{status_icon} **MATIN CODER — отчёт**\n\n"
            f"• **Задача:** {task_prompt[:300]}\n"
            f"• **Репозиторий:** `{ws.repo or 'локальный проект'}` (`{ws.branch}`)\n"
            f"• **Шагов выполнено:** {steps_done}/{max_steps}\n"
            f"• **Изменённые файлы:**\n{changed_text}\n"
            f"• **Проверка:** {'не пройдена' if check_failed else 'пройдена'}\n"
            f"• **Коммит:** `{commit_sha or '—'}`\n"
            f"• **Пуш:** {push_result or '—'}"
            f"{summary_line}"
        )

        if check_failed:
            report_block += "\n\n**Последняя проверка:**\n```\n" + _tail(last_check, 1800) + "\n```"
        if ws.repo and push_result.startswith("✅"):
            report_block += f"\n\n🔗 https://github.com/{ws.repo}"

        return report_block

    except Exception as e:
        logger.exception("[CODING] Сбой агента")
        return f"❌ **MATIN CODER: сбой**\n\n`{e}`"
