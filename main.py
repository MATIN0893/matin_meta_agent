import os
import threading
import logging
from dotenv import load_dotenv
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters
from telegram.request import HTTPXRequest

load_dotenv()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
# httpx пишет в INFO полный URL запроса, а в нём токен Telegram-бота. Не даём ему попасть в логи.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

logger = logging.getLogger("MATIN.META")

TG_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TG_BOT_TOKEN")

from bot.handlers.commands import start, repos, status, agents_cmd, help_cmd, stop_cmd, cancel_cmd, chat_cmd, skills_cmd
from bot.handlers.coding import code_cmd, sh_cmd
from bot.handlers.team import team_cmd
from bot.handlers.build_task import handle_message
from bot.handlers.learning import learn_cmd, knowledge_cmd, report_cmd
from services.health_service import run_health_server
from services.patrol_supervisor import start_supervised_patrol
from services.keepalive_pinger import start_keepalive
from core.task_engine import task_engine
from multiverse_bot.worker import start_multiverse_bot


def build_revision() -> str:
    return (os.getenv("RENDER_GIT_COMMIT") or os.getenv("GIT_COMMIT") or "dev")[:8]


async def notify_startup(application):
    admin_id = os.getenv("TELEGRAM_ADMIN_ID") or os.getenv("ADMIN_ID")
    if not admin_id:
        logger.warning("TELEGRAM_ADMIN_ID не задан — стартовое сообщение пропущено.")
        return
    try:
        await application.bot.send_message(
            chat_id=int(admin_id),
            text=f"✅ <b>MATIN META</b> запущен и отвечает.\n"
                 f"🎨 Оформление: HTML-блоки\n"
                 f"🧩 Ревизия: <code>{build_revision()}</code>",
            parse_mode="HTML",
        )
        logger.info("Стартовое сообщение отправлено администратору.")
    except Exception as e:
        logger.warning(f"Не удалось отправить стартовое сообщение: {e}")


def start_learning_scheduler(bot):
    from core import scheduler
    import asyncio
    import threading
    import time
    from datetime import datetime, timezone

    def loop():
        while True:
            now = datetime.now(timezone.utc)
            if scheduler.learning_enabled():
                if scheduler.daily_due(now):
                    asyncio.run(scheduler.run_daily_and_notify(bot))
                if scheduler.weekly_due(now):
                    asyncio.run(scheduler.run_weekly_and_notify(bot))
            time.sleep(scheduler.TICK_SECONDS)

    threading.Thread(target=loop, daemon=True).start()


def main():
    threading.Thread(target=run_health_server, daemon=True, name="Health-Server").start()
    start_keepalive()

    try:
        recovered = task_engine.recover_interrupted_tasks()
        if recovered:
            logger.info(f"Обнаружено и восстановлено {len(recovered)} прерванных задач.")
    except Exception as e:
        logger.error(f"Ошибка при восстановлении задач: {e}")

    if not TG_BOT_TOKEN:
        logger.critical("TELEGRAM_BOT_TOKEN не задан! Бот не сможет запуститься.")
        while True:
            import time
            time.sleep(60)

    request = HTTPXRequest(connect_timeout=60, read_timeout=60)
    app = ApplicationBuilder().token(TG_BOT_TOKEN).request(request).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("repos", repos))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("stop", stop_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CommandHandler("agents", agents_cmd))
    app.add_handler(CommandHandler("skills", skills_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("chat", chat_cmd))
    app.add_handler(CommandHandler("code", code_cmd))
    app.add_handler(CommandHandler("sh", sh_cmd))
    app.add_handler(CommandHandler("team", team_cmd))
    app.add_handler(CommandHandler("learn", learn_cmd))
    app.add_handler(CommandHandler("knowledge", knowledge_cmd))
    app.add_handler(CommandHandler("report", report_cmd))

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message
        )
    )

    app.post_init = notify_startup

    start_supervised_patrol(app.bot)
    start_learning_scheduler(app.bot)

    # The second Telegram bot has its own asyncio loop/thread and handlers.
    # META's Application and existing handlers are deliberately untouched.
    start_multiverse_bot()

    logger.info("🤖 MATIN META Engineering OS запущена (SRE Patrol активен)")
    print("🤖 Meta Agent запущен (SRE Patrol активен)")

    app.run_polling(timeout=30, drop_pending_updates=True)


if __name__ == "__main__":
    main()
