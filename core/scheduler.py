"""Programmatic scheduler: daily learning cycle and Sunday weekly report."""

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

from core import kb_sync, knowledge, learning
from core.owner import owner_chat_id, owner_username

logger = logging.getLogger("MATIN.META.SCHEDULER")

TICK_SECONDS = int(os.getenv("MATIN_SCHEDULER_TICK", "300"))
DAILY_HOURS = float(os.getenv("MATIN_LEARNING_INTERVAL_HOURS", "20"))


def learning_enabled() -> bool:
    return (os.getenv("MATIN_LEARNING_ENABLED", "1") or "1") != "0"


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def daily_due(now: datetime) -> bool:
    last = _parse_time(knowledge.get_meta("last_daily_run", ""))
    return last is None or now - last >= timedelta(hours=DAILY_HOURS)


def weekly_due(now: datetime) -> bool:
    last = _parse_time(knowledge.get_meta("last_weekly_report", ""))
    if last is None:
        return now.weekday() == 6
    if last.weekday() == 6 and last.date() == now.date():
        return False
    return now - last >= timedelta(days=6, hours=20)


async def _resolve_owner_chat(bot) -> int | None:
    chat_id = owner_chat_id()
    if chat_id:
        return chat_id
    cached = knowledge.get_meta("owner_chat_id", "")
    if cached.lstrip("-").isdigit():
        return int(cached)
    username = owner_username()
    if bot is None or not username:
        return None
    try:
        chat = await bot.get_chat(f"@{username}")
    except Exception:  # noqa: BLE001 - owner may not have started the bot yet
        logger.warning("Не удалось определить чат владельца @%s.", username)
        return None
    knowledge.set_meta("owner_chat_id", str(chat.id))
    return int(chat.id)


async def send_to_owner(bot, text: str) -> bool:
    chat_id = await _resolve_owner_chat(bot)
    if bot is None or not chat_id:
        logger.warning("Владелец не задан: сообщение не отправлено.")
        return False
    chunk = 3800
    for i in range(0, len(text), chunk):
        try:
            await bot.send_message(chat_id, text[i : i + chunk], parse_mode="HTML")
        except Exception:
            logger.exception("Не удалось отправить сообщение владельцу.")
            try:
                await bot.send_message(chat_id, text[i : i + chunk])
            except Exception:
                return False
    return True


async def run_daily_and_notify(bot) -> dict:
    result = await asyncio.to_thread(learning.run_daily_cycle)
    await asyncio.to_thread(kb_sync.push)
    delivered = await send_to_owner(bot, learning.format_daily(result))
    knowledge.set_meta("last_daily_notify", "ok" if delivered else "no_owner")
    return result


async def run_weekly_and_notify(bot) -> str:
    report = await asyncio.to_thread(learning.weekly_report)
    await asyncio.to_thread(kb_sync.push)
    await send_to_owner(bot, report)
    knowledge.set_meta("last_weekly_report", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return report


async def _tick(bot) -> None:
    if not learning_enabled():
        return
    now = datetime.now(timezone.utc)
    if daily_due(now):
        logger.info("Запускаю ежедневный цикл обучения.")
        await run_daily_and_notify(bot)
    if weekly_due(now):
        logger.info("Формирую еженедельный отчёт владельцу.")
        await run_weekly_and_notify(bot)


async def learning_scheduler(bot) -> None:
    try:
        imported = await asyncio.to_thread(kb_sync.pull)
        if imported:
            logger.info("База знаний восстановлена: %s новых записей.", imported)
    except Exception:  # noqa: BLE001 - startup sync must not stop the scheduler
        logger.exception("Не удалось восстановить базу знаний.")
    await asyncio.sleep(45)
    while True:
        try:
            await _tick(bot)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - scheduler must survive transient failures
            logger.exception("Ошибка планировщика обучения.")
        await asyncio.sleep(TICK_SECONDS)
