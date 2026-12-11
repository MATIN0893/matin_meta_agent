"""/team — командная работа ботов над задачей прямо в группе."""

import asyncio
import logging

from core.team import (
    allowed_for_team,
    cancel_team_run,
    chat_allowed,
    run_team_task,
    configured_mates,
)

logger = logging.getLogger("MATIN.TEAM.HANDLER")

USAGE = (
    "Использование: /team <задача>\n"
    "Например: /team сделай одностраничный сайт для моего сервиса ремонта телефонов\n"
    "Остановить: /stop"
)

# Ссылки на фоновые задачи, чтобы их не собрал сборщик мусора.
_tasks: set = set()


async def team_cmd(update, context):
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if msg is None or user is None or chat is None:
        return
    if not allowed_for_team(user.id):
        await msg.reply_text("⛔ Командным режимом управляет только хозяин.")
        return
    if not chat_allowed(chat.id, chat.type):
        await msg.reply_text("⛔ В этом чате командный режим не разрешён.")
        return

    task = " ".join(context.args or []).strip()
    if not task and msg.reply_to_message and msg.reply_to_message.text:
        task = msg.reply_to_message.text.strip()
    if not task:
        names = ", ".join(["Meta Agent"] + [m.name for m in configured_mates()])
        await msg.reply_text(f"{USAGE}\n\nКоманда: {names}")
        return

    job = asyncio.create_task(run_team_task(context.bot, chat.id, task, user.id))
    _tasks.add(job)
    job.add_done_callback(_tasks.discard)


def stop_team_for_chat(chat_id: int) -> bool:
    return cancel_team_run(chat_id)


async def journal_cmd(update, context):
    """/journal — последние задачи команды и чем они кончились (только хозяин, только в разрешённом чате)."""
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if msg is None or user is None or chat is None:
        return
    if not allowed_for_team(user.id) or not chat_allowed(chat.id, chat.type):
        return
    from core import team_journal

    entries = await asyncio.to_thread(team_journal.recent, 8)
    await msg.reply_text(team_journal.format_for_chat(entries)[:3900])
