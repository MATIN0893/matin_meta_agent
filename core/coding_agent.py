import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
import time
import uuid

from core.llm_client import call_llm
from services.coding_workspace import CodingWorkspace

logger = logging.getLogger("MATIN.CODING_AGENT")

FIX_INTENT_RE = re.compile(
    r"(?i)\b(исправь|исправить|почини|починить|пофикси|фикс|перепиши|переписать|"
    r"отрефактори|рефактор|доработай|доведи|доделай)\b"
)

BUILD_INTENT_RE = re.compile(
    r"(?i)\b(напиши|написать|создай|создать|сделай|сделать|реализуй|реализовать|"
    r"добавь|добавить|обнови|обновить|улучши|улучшить|проверь|протестируй|"
    r"запусти\s+тест\w*|сгенерируй|задеплой|запусти)\b"
)

CODE_NOUN_RE = re.compile(
    r"(?i)\b(код|программ\w*|скрипт\w*|функци\w*|модул\w*|тест\w*|фич\w*|бот\w*|"
    r"сайт\w*|сервис\w*|проект\w*|приложени\w*|игр\w*|api|cli|парсер\w*|"
    r"репозитори\w*|repo\w*|баг\w*|ошибк\w*|сборк\w*|ci|docker|"
    r"файл\w*|ветк\w*|коммит\w*|readme|телеграм-бот\w*)\b"
)

AGENT_MGMT_RE = re.compile(
    r"(?i)(агент\w*)[^.!?\n]{0,40}\b(создай|создать|сделай|сделать|удали|удалить|"
    r"список|покажи|настрой|переименуй)"
    r"|\b(создай|создать|сделай|сделать|удали|удалить|покажи|настрой)\b[^.!?\n]{0,40}(агент\w*)"
)

DEFAULT_MAX_STEPS = 30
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
{"thought": "краткое рассуждение", "action": "run|write|edit|read|grep|diff|list|finish", "cmd": "shell-команда", "path": "путь относительно репозитория", "find": "точный фрагмент", "replace": "новая версия", "pattern": "regex для поиска", "content": "содержимое файла", "summary": "итог для пользователя"}
Правила:
- Одно действие за шаг.
- run — shell-команда в cmd; write — path + content (полный файл); edit — path + find + replace (замена ровно одного вхождения, правь точечно, не перезаписывай большие файлы); read/list — path; grep — pattern (+ path); diff — без параметров, показывает незакоммиченные изменения; finish — summary.
- Перед edit сначала read файл, чтобы find совпадал символ в символ.
- Пути только относительные, внутри репозитория. Никаких секретов в коде.
- Не используй sudo, не выходи за пределы рабочей директории, не делай force-push.
- Не повторяй одно и то же действие: меняй подход, если оно не помогло.
- Если проверка не прошла — исправляй и проверяй снова."""


def is_coding_intent(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or raw.startswith("/") or len(raw) > 2000:
        return False
    if raw.endswith("?"):
        return False
    if AGENT_MGMT_RE.search(raw):
        return False
    if extract_repo(raw) or FIX_INTENT_RE.search(raw):
        return True
    return bool(BUILD_INTENT_RE.search(raw) and CODE_NOUN_RE.search(raw))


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
    tree = ws.tree(600)
    tree_set = set(tree)
    python = f'"{sys.executable}"'
    outputs = []
    results = []

    def add(name: str, res: dict):
        results.append(res["ok"])
        outputs.append(f"{name}:\n" + _tail(res["output"], 1500))

    has_pytest = any(f.startswith("tests/") and f.endswith(".py") for f in tree) or "pytest.ini" in tree_set
    py_files = [f for f in tree if f.endswith(".py")]
    if has_pytest:
        add("pytest", ws.run(f"{python} -m pytest -q", timeout=300))
    elif py_files:
        add("compileall", ws.run(f"{python} -m compileall -q .", timeout=120))

    if "package.json" in tree_set:
        if "node_modules" not in tree_set and shutil.which("npm"):
            lock = "package-lock.json" if "package-lock.json" in tree_set else ""
            install = "npm ci --no-audit --no-fund" if lock else "npm install --no-audit --no-fund"
            add("npm install", ws.run(install, timeout=420))
        if shutil.which("npm"):
            add("npm test", ws.run("npm run test --if-present", timeout=300))
            add("npm lint", ws.run("npm run lint --if-present", timeout=180))
        else:
            outputs.append("npm: не установлен, пропуск.")

    if "go.mod" in tree_set:
        if shutil.which("go"):
            add("go test", ws.run("go test ./...", timeout=300))
        else:
            outputs.append("go: не установлен, пропуск.")

    if "Cargo.toml" in tree_set:
        if shutil.which("cargo"):
            add("cargo test", ws.run("cargo test --quiet", timeout=420))
        else:
            outputs.append("cargo: не установлен, пропуск.")

    has_ruff_config = any(name in tree_set for name in ("ruff.toml", ".ruff.toml", "pyproject.toml", "setup.cfg"))
    if has_ruff_config and importlib.util.find_spec("ruff") is not None:
        add("ruff", ws.run(f"{python} -m ruff check . --output-format concise", timeout=120))

    if not results:
        outputs.append("Автоматических проверок не найдено (нет pytest/tests, package.json, go.mod, Cargo.toml).")
        return True, "\n".join(outputs)

    return all(results), "\n".join(outputs)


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


def _feature_branch(prompt: str) -> str:
    words = re.findall(r"[a-zA-Z0-9]+", (prompt or "").lower())[:4]
    slug = "-".join(words)[:40].strip("-") or "task"
    return f"matin/{slug}-{uuid.uuid4().hex[:4]}"


def _open_pull_request(repo: str, head: str, base: str, title: str, body: str) -> dict:
    from services.github_service import get_github_client

    gh_repo = get_github_client().get_repo(repo)
    pr = gh_repo.create_pull(title=title[:200], body=body[:6000], head=head, base=base)
    result = {"url": pr.html_url, "merged": False, "merge_error": ""}
    if os.getenv("MATIN_AUTO_MERGE", "1") == "0":
        result["merge_error"] = "авто-мерж отключён (MATIN_AUTO_MERGE=0)"
        return result
    try:
        result["merged"] = bool(pr.merge(merge_method="squash"))
    except Exception as e:
        result["merge_error"] = str(e)[:300]
    return result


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
    base_branch: str = "",
    create_pr: bool = True,
    extra_context: str = "",
) -> str:
    token = os.getenv("GITHUB_TOKEN", "") if token is None else token
    max_steps = int(max_steps or os.getenv("MATIN_CODING_MAX_STEPS", str(DEFAULT_MAX_STEPS)))
    llm_timeout = float(os.getenv("MATIN_CODING_LLM_TIMEOUT", str(DEFAULT_LLM_TIMEOUT)))
    cmd_timeout = int(os.getenv("MATIN_CODING_CMD_TIMEOUT", str(DEFAULT_CMD_TIMEOUT)))

    base_branch = (base_branch or branch or "main").strip() or "main"
    if not repo:
        create_pr = False
    work_branch = _feature_branch(task_prompt) if (repo and create_pr) else base_branch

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
    ws = workspace or CodingWorkspace(name=name, repo=repo, branch=base_branch, token=token)

    try:
        report(f"Готовлю рабочую директорию {ws.path}")
        if repo:
            report(f"Клонирую {repo} ({base_branch})...")
            if not ws.clone():
                return (
                    f"❌ **MATIN CODER: не удалось клонировать `{repo}`**\n\n"
                    f"```\n{_tail(ws.last_clone_error, 1200)}\n```\n"
                    "Проверь GITHUB_TOKEN и доступ к репозиторию."
                )
            if work_branch != base_branch:
                report(f"Создаю рабочую ветку {work_branch}...")
                branch_res = ws.create_branch(work_branch)
                if not branch_res["ok"]:
                    logger.warning(f"[CODING] branch create failed: {branch_res['output'][:300]}")
        else:
            report("Создаю новый git-репозиторий...")
            ws.create_local_repo()

        tree = ws.tree(300)
        tree_text = "\n".join(tree) if tree else "(пусто)"
        context_block = f"\nКОНТЕКСТ ИЗ GITHUB:\n{extra_context}\n" if extra_context else ""
        messages = [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"ЗАДАЧА: {task_prompt}\n"
                f"РЕПОЗИТОРИЙ: {ws.repo or '(новый проект)'} | ветка: {ws.branch}\n"
                f"{context_block}"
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
        repeats: dict = {}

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

            raw = None
            for attempt in range(1, 4):
                if should_cancel and should_cancel():
                    cancelled = True
                    break
                try:
                    raw = llm_call(messages)
                    break
                except Exception as e:
                    report(f"Шаг {step}: сбой LLM ({attempt}/3): {str(e)[:200]}")
                    if attempt == 3:
                        last_check = f"LLM недоступен: {e}"
                        check_failed = True
                        break
                    time.sleep(2 * attempt)
            if cancelled or raw is None:
                break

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

            signature = json.dumps(
                {k: action.get(k) for k in ("action", "cmd", "path", "find", "pattern")},
                ensure_ascii=False,
                sort_keys=True,
            )[:400]
            repeats[signature] = repeats.get(signature, 0) + 1
            if repeats[signature] >= 3:
                messages.append({"role": "user", "content": (
                    "СТОП: ты повторяешь одно и то же действие третий раз. "
                    "Смени подход (прочитай файл, проверь вывод) или сделай finish."
                )})
                continue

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
            elif kind == "edit":
                path = str(action.get("path", ""))
                find = str(action.get("find", ""))
                replace = str(action.get("replace", ""))
                try:
                    from core.security import security_guard
                    has_secret, labels = security_guard.contains_secrets(replace)
                    if has_secret:
                        report(f"⚠️ Security Guard: маскирую секреты в {path} ({','.join(labels)})")
                        replace = security_guard.sanitize_secrets(replace)
                except Exception:
                    pass
                report(f"Шаг {step}: правлю {path}")
                observation = ws.edit(path, find, replace)
            elif kind == "grep":
                pattern = str(action.get("pattern", ""))
                path = str(action.get("path", ".") or ".")
                report(f"Шаг {step}: ищу {pattern[:80]}")
                items = ws.grep(pattern, path)
                observation = "\n".join(items) if items else f"(нет совпадений: {pattern})"
            elif kind == "diff":
                report(f"Шаг {step}: смотрю незакоммиченные изменения")
                observation = ws.diff()
            elif kind == "read":
                report(f"Шаг {step}: читаю {action.get('path', '')}")
                observation = ws.read(str(action.get("path", "")))
            elif kind == "list":
                path = str(action.get("path", "."))
                report(f"Шаг {step}: смотрю {path}")
                items = ws.list_dir(path)
                observation = "\n".join(items) if items else f"(пусто) {path}"
            else:
                observation = f"[ERROR] Неизвестное действие: {kind}. Доступно: run, write, edit, read, grep, diff, list, finish."

            messages.append({"role": "user", "content": "НАБЛЮДЕНИЕ:\n" + _tail(observation, 3000)})

        changed = ws.changed_files() if ws.has_git() else []
        commit_sha = ""
        push_result = ""
        pr_url = ""
        pr_note = ""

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
                        if res["ok"]:
                            push_result = "✅ запушено"
                            if repo and create_pr:
                                report("Открываю Pull Request...")
                                pr_body = (
                                    f"{final_summary or task_prompt}\n\n"
                                    f"Изменённые файлы:\n" + "\n".join(f"- {f}" for f in changed[:30])
                                )
                                try:
                                    pr = _open_pull_request(
                                        ws.repo, ws.branch, base_branch,
                                        f"MATIN: {task_prompt[:60]}", pr_body,
                                    )
                                    pr_url = pr["url"]
                                    if pr["merged"]:
                                        push_result = f"✅ смержено в `{base_branch}`"
                                    else:
                                        pr_note = f"PR открыт, авто-мерж не выполнен: {pr['merge_error'] or 'нужны проверки'}."
                                except Exception as e:
                                    pr_note = f"PR не создан: {str(e)[:200]}"
                        else:
                            push_result = f"❌ ошибка пуша:\n{_tail(res['output'], 800)}"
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
        pr_line = f"\n• **Pull Request:** {pr_note}" if pr_note else ""

        report_block = (
            f"{status_icon} **MATIN CODER — отчёт**\n\n"
            f"• **Задача:** {task_prompt[:300]}\n"
            f"• **Репозиторий:** `{ws.repo or 'локальный проект'}` (`{ws.branch}`)\n"
            f"• **Шагов выполнено:** {steps_done}/{max_steps}\n"
            f"• **Изменённые файлы:**\n{changed_text}\n"
            f"• **Проверка:** {'не пройдена' if check_failed else 'пройдена'}\n"
            f"• **Коммит:** `{commit_sha or '—'}`\n"
            f"• **Пуш:** {push_result or '—'}"
            f"{pr_line}"
            f"{summary_line}"
        )

        if check_failed:
            report_block += "\n\n**Последняя проверка:**\n```\n" + _tail(last_check, 1800) + "\n```"
        if pr_url:
            report_block += f"\n\n🔗 PR: {pr_url}"
        if ws.repo and push_result.startswith("✅"):
            report_block += f"\n🔗 Ветка: https://github.com/{ws.repo}/tree/{ws.branch}"

        return report_block

    except Exception as e:
        logger.exception("[CODING] Сбой агента")
        return f"❌ **MATIN CODER: сбой**\n\n`{e}`"
