"""Independent Telegram polling runtime for the MATIN MULTIVERSE ChatGPT bot.

Runs in its own asyncio loop on a daemon thread so the existing META bot keeps
its current Application.run_polling() lifecycle unchanged.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from collections import defaultdict, deque
from typing import Deque

import httpx
from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logger = logging.getLogger("MATIN.MULTIVERSE")
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_MODEL = "gpt-4.1-mini"
SYSTEM_PROMPT = (
    "Ты ChatGPT, отдельный участник группы MATIN MULTIVERSE. "
    "Отвечай полезно, точно и естественно на языке собеседника. "
    "Если данных недостаточно, прямо обозначай неопределённость. "
    "Не утверждай, что выполнял действия вне чата."
)
_history: dict[str, Deque[dict[str, str]]] = defaultdict(lambda: deque(maxlen=12))


def should_answer_in_group(
    text: str,
    *,
    chat_type: str,
    bot_username: str,
    is_reply_to_bot: bool,
) -> bool:
    """Private chats accept text; groups require a mention or reply to this bot."""
    if chat_type == "private":
        return True
    username = bot_username.lstrip("@").lower()
    mention = bool(username and re.search(rf"@{re.escape(username)}\\b", text, re.I))
    return is_reply_to_bot or mention


def clean_prompt(text: str, bot_username: str) -> str:
    if bot_username:
        text = re.sub(rf"@{re.escape(bot_username.lstrip('@'))}\\b", "", text, flags=re.I)
    return text.strip()


async def _openai_reply(prompt: str, history: Deque[dict[str, str]]) -> str:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured")
    model = os.getenv("MULTIVERSE_OPENAI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *list(history), {"role": "user", "content": prompt}]
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        response = await client.post(
            OPENAI_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model, "messages": messages, "temperature": 0.7},
        )
        response.raise_for_status()
        payload = response.json()
    answer = payload["choices"][0]["message"]["content"]
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("OpenAI returned an empty response")
    return answer.strip()


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(
            "Я ChatGPT из MATIN MULTIVERSE. Напиши /ask и вопрос, "
            "или упомяни меня в группе либо ответь на моё сообщение."
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(
            "Команды: /start, /help, /ask <вопрос>. В группе отвечаю на упоминание "
            "или ответ на моё сообщение."
        )


async def ask_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    prompt = " ".join(context.args).strip()
    if not prompt:
        await update.effective_message.reply_text("Использование: /ask твой вопрос")
        return
    await answer_message(update, context, prompt_override=prompt)


async def answer_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    prompt_override: str | None = None,
) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not user or not chat:
        return
    prompt = prompt_override or (message.text or "")
    prompt = clean_prompt(prompt, context.bot.username or "")
    if not prompt:
        return
    key = f"{chat.id}:{user.id}"
    history = _history[key]
    try:
        await context.bot.send_chat_action(chat_id=chat.id, action="typing")
        answer = await _openai_reply(prompt, history)
        history.append({"role": "user", "content": prompt})
        history.append({"role": "assistant", "content": answer})
        # Telegram messages have a 4096-character limit.
        for offset in range(0, len(answer), 4000):
            await message.reply_text(answer[offset:offset + 4000])
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        logger.warning("OpenAI request failed with HTTP %s", status)
        if status == 401:
            notice = "OpenAI отклонил API-ключ (401). Проверь OPENAI_API_KEY в Render."
        elif status == 429:
            notice = "OpenAI вернул 429: проверь лимит или биллинг API."
        else:
            notice = f"Ошибка OpenAI API: HTTP {status}."
        await message.reply_text(notice)
    except Exception:
        logger.exception("ChatGPT bot request failed")
        await message.reply_text("Не удалось получить ответ от ChatGPT. Проверь настройки API и повтори.")


async def text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat or not message.text:
        return
    bot_id = context.bot.id
    is_reply = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and message.reply_to_message.from_user.id == bot_id
    )
    if not should_answer_in_group(
        message.text,
        chat_type=chat.type,
        bot_username=context.bot.username or "",
        is_reply_to_bot=is_reply,
    ):
        return
    await answer_message(update, context)


async def _run_polling() -> None:
    token = os.getenv("MULTIVERSE_BOT_TOKEN", "").strip()
    if not token:
        logger.warning("MULTIVERSE_BOT_TOKEN is not configured; secondary bot disabled")
        return
    app: Application = ApplicationBuilder().token(token).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("ask", ask_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message))
    await app.initialize()
    try:
        await app.start()
        if app.updater is None:
            raise RuntimeError("Telegram updater is unavailable")
        await app.updater.start_polling(drop_pending_updates=True)
        me = await app.bot.get_me()
        logger.info("MATIN MULTIVERSE ChatGPT bot started as @%s", me.username)
        await asyncio.Event().wait()
    finally:
        if app.updater and app.updater.running:
            await app.updater.stop()
        if app.running:
            await app.stop()
        await app.shutdown()


def _thread_main() -> None:
    try:
        asyncio.run(_run_polling())
    except Exception:
        logger.exception("MATIN MULTIVERSE bot runtime stopped unexpectedly")


def start_multiverse_bot() -> threading.Thread | None:
    """Start the secondary bot without changing META's polling event loop."""
    if not os.getenv("MULTIVERSE_BOT_TOKEN", "").strip():
        logger.info("MULTIVERSE_BOT_TOKEN absent; secondary bot not started")
        return None
    thread = threading.Thread(
        target=_thread_main,
        name="MATIN-MULTIVERSE-Bot",
        daemon=True,
    )
    thread.start()
    return thread
