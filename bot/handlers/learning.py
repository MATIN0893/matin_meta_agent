"""Owner-only learning commands: /learn, /knowledge, /report."""
import asyncio
import html
import logging
import time

from telegram import Update
from telegram.ext import ContextTypes

from core import kb_sync, knowledge, learning
from core import scheduler
from core.owner import is_owner

logger = logging.getLogger("MATIN.META.LEARNING_CMDS")


async def _is_owner(update: Update) -> bool:
    user = update.effective_user
    return bool(user and is_owner(user.id, user.username))


def _escape(value) -> str:
    return html.escape(str(value or ""), quote=False)


async def learn_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_owner(update):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return
    status_msg = await update.message.reply_text("🧠 Запускаю цикл обучения...")
    try:
        result = await asyncio.to_thread(learning.run_daily_cycle)
        await asyncio.to_thread(kb_sync.push)
        text = learning.format_daily(result)
        delivered = await scheduler.send_to_owner(update.message.bot, text)
        if delivered:
            await status_msg.edit_text("✅ Цикл обучения завершён и отправлен владельцу.", parse_mode="HTML")
        else:
            await status_msg.edit_text("⚠️ Цикл обучения выполнен, но сообщение не отправлено владельцу.", parse_mode="HTML")
    except Exception as e:  # noqa: BLE001 - report exact failure to owner
        await status_msg.edit_text(f"⚠️ Цикл обучения не выполнен: {e}", parse_mode="HTML")


async def knowledge_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_owner(update):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return
    query = " ".join(context.args).strip() if getattr(context, "args", None) else ""
    entries = knowledge.search_knowledge(query, limit=10)
    if not entries:
        await update.message.reply_text("В базе знаний пока нет подходящих записей.")
        return
    lines = ["📚 <b>MATIN META KNOWLEDGE BASE</b>", ""]
    for e in entries:
        lines.append(f"• <b>{_escape(e['title'])}</b> [{_escape(e['category'])}] — {_escape(e['status'])}, уровень {e['level']}")
        lines.append(f"  {_escape(e['summary'][:240])}")
        if e["source_url"]:
            lines.append(f"  { _escape(e['source_url']) }")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _is_owner(update):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return
    bot = update.message.bot
    status_msg = await update.message.reply_text("📊 Формирую еженедельный отчёт...")
    try:
        report = await asyncio.to_thread(learning.weekly_report)
        await asyncio.to_thread(kb_sync.push)
        knowledge.set_meta(
            "last_weekly_report",
            time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
        )
        delivered = await scheduler.send_to_owner(bot, report)
        if delivered:
            await status_msg.edit_text("✅ Еженедневный отчёт отправлен владельцу.", parse_mode="HTML")
        else:
            await status_msg.edit_text("⚠️ Отчёт сформирован, но не отправлен владельцу.", parse_mode="HTML")
    except Exception as e:  # noqa: BLE001 - report exact failure to owner
        await status_msg.edit_text(f"⚠️ Отчёт не сформирован: {e}", parse_mode="HTML")
