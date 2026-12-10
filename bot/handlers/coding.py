import asyncio
import logging
import os
import re

from config.settings import is_user_allowed
from core.coding_agent import run_coding_task
from core.task_engine import TaskState, task_engine
from services.coding_workspace import CodingWorkspace

logger = logging.getLogger("MATIN.CODING_HANDLER")

CODING_TIMEOUT = float(os.getenv("MATIN_CODING_TIMEOUT", "900"))

WANTS_PUBLISH_RE = re.compile(
    r"(?i)\b(запуш\w*|пуш|push|закоммит\w*|коммит\w*|commit|репозитор\w*|"
    r"github|задеплой\w*|деплой\w*|deploy|опубликуй\w*)\b"
)

try:
    from telegram import Update
    from telegram.ext import ContextTypes
except ImportError:
    class Update:
        pass
    class ContextTypes:
        DEFAULT_TYPE = None


async def _deliver(update, progress_msg, text: str):
    from bot.handlers.build_task import safe_deliver_result
    await safe_deliver_result(update, progress_msg, text)


def _parse_repo_arg(text: str) -> tuple:
    text = (text or "").strip()
    match = re.match(r"^(?:-r\s+)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\s+(.+)$", text, re.DOTALL)
    if match:
        return match.group(1), match.group(2).strip()
    return "", text


async def run_coding_flow(update, context, task_text: str, repo: str = "", branch: str = "main", publish=None):
    user_id = update.effective_user.id
    if not is_user_allowed(user_id):
        return

    task_text = (task_text or "").strip()
    if not task_text:
        await update.message.reply_text(
            "Использование:\n`/code <задача>` — новый проект на GitHub\n"
            "`/code owner/repo <задача>` — работа в существующем репозитории",
            parse_mode="Markdown",
        )
        return

    if task_engine.is_locked():
        active = task_engine.get_active_task()
        await update.message.reply_text(
            f"⚠️ Уже выполняется задача `{active.task_id if active else '?'}`. "
            "Дождись завершения или отправь `СТОП`.",
            parse_mode="Markdown",
        )
        return

    repo = (repo or "").strip() or task_engine.get_last_target_repo()
    branch = (branch or os.getenv("MATIN_CODING_BRANCH", "main")).strip() or "main"
    if publish is None:
        publish = bool(WANTS_PUBLISH_RE.search(task_text))
    allow_push = bool(repo) or bool(publish)

    task = task_engine.create_task(user_id=user_id, command=task_text)
    if repo:
        task_engine.set_last_target_repo(repo, branch)

    target = f"`{repo}` ({branch})" if repo else "новый проект"
    msg = await update.message.reply_text(
        f"🧠 **MATIN CODER**\nЦель: {target}\nЗадача: _{task_text[:400]}_\n\nЗапускаю агента...",
        parse_mode="Markdown",
    )

    def notify(step: str):
        try:
            context.application.create_task(msg.edit_text(f"⚙️ {step[:900]}"))
        except Exception as e:
            logger.debug(f"[CODING] notify: {e}")

    runner = asyncio.create_task(
        asyncio.to_thread(
            run_coding_task,
            task_text,
            repo=repo,
            branch=branch,
            notify=notify,
            allow_push=allow_push,
            should_cancel=lambda: task.state == TaskState.CANCELLED,
        )
    )
    task_engine.acquire_lock(task, runner)
    task_engine.update_state(task.task_id, TaskState.EXECUTING, current_stage="CODING")

    async def finish():
        try:
            result = await asyncio.wait_for(runner, timeout=CODING_TIMEOUT)
            if task.state == TaskState.CANCELLED:
                return
            if result.startswith("❌"):
                task_engine.update_state(task.task_id, TaskState.FAILED, error=result[:500])
            else:
                task_engine.update_state(task.task_id, TaskState.COMPLETED, result=result[:1000])
        except TimeoutError:
            task_engine.cancel_current_task(reason=f"Кодинг-агент превысил таймаут ({CODING_TIMEOUT}s)")
            task_engine.update_state(
                task.task_id, TaskState.TIMEOUT,
                error=f"Превышен таймаут {CODING_TIMEOUT}s",
            )
            result = f"⏱ Кодинг-агент не уложился в {int(CODING_TIMEOUT)} сек и был остановлен."
        except asyncio.CancelledError:
            if task.state != TaskState.CANCELLED:
                task_engine.cancel_current_task(reason="Остановлено пользователем")
            return
        except Exception as e:
            logger.exception("[CODING] Сбой хендлера")
            task_engine.update_state(task.task_id, TaskState.FAILED, error=str(e)[:500])
            result = f"❌ Сбой кодинг-агента: {e}"
        await _deliver(update, msg, result)

    context.application.create_task(finish())


async def code_cmd(update, context):
    args = " ".join(context.args or [])
    repo, task_text = _parse_repo_arg(args)
    await run_coding_flow(update, context, task_text, repo=repo, publish=True)


async def sh_cmd(update, context):
    user_id = update.effective_user.id
    if not is_user_allowed(user_id):
        return

    cmd = " ".join(context.args or []).strip()
    if not cmd:
        await update.message.reply_text(
            "Использование: `/sh <shell-команда>`\nПример: `/sh python -V`",
            parse_mode="Markdown",
        )
        return

    ws = CodingWorkspace(
        name=os.getenv("MATIN_SHELL_WORKSPACE", "shell"),
        repo="",
        token=os.getenv("GITHUB_TOKEN", ""),
    )
    ws.ensure()
    note = await update.message.reply_text(f"🖥 $ `{cmd[:300]}`", parse_mode="Markdown")

    res = await asyncio.to_thread(ws.run, cmd, 180)
    header = f"$ {cmd}\nexit={res['exit_code']} ({res['duration']}s)\n"
    text = header + "\n" + (res["output"] or "(пустой вывод)")
    if len(text) > 3900:
        text = text[:3900] + "\n... [обрезано]"
    try:
        await note.edit_text(text)
    except Exception:
        await update.message.reply_text(text)
