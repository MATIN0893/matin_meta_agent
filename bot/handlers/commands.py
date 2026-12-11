import asyncio
import os
import json
import time
from config.settings import is_user_allowed
from bot import ui
from services.github_service import (
    get_user_repositories,
    format_repositories_list,
)
from services.patrol_service import STATE, check_self_brain, ServiceState
from services.health_service import PATROL_STATS, get_full_health_report
from services.render_service import get_services
from engine.agent_registry import agent_registry
from core.task_engine import task_engine, TaskState

try:
    from telegram import Update
    from telegram.ext import ContextTypes
except ImportError:
    class Update:
        pass
    class ContextTypes:
        DEFAULT_TYPE = None


def is_allowed(user_id: int) -> bool:
    return is_user_allowed(user_id)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return

    welcome_text = (
        "🤖 **MATIN META — Autonomous Engineering OS 2.0**\n\n"
        "Автономная операционная система для управления проектами, кодом, облачной инфраструктурой и созданием AI-агентов 24/7.\n\n"
        "⚡ **Возможности системы:**\n"
        "• 🏭 **Agent Factory:** создание новых AI-агентов с нуля по описанию\n"
        "• 📁 **GitHub Engine:** инспекция, нечеткий поиск, коммиты\n"
        "• 📡 **Render Engine:** автодеплой, сбор логов, перезапуск\n"
        "• 🛡 **SRE Patrol 2.0:** непрерывный патруль и self-healing каждые 15 мин\n"
        "• 🔒 **Security Guard:** защита от деструктивных действий и утечек токенов\n\n"
        "📌 **Основные команды:**\n"
        "• /status — Полный рапорт здоровья системы и сервисов\n"
        "• /stop — Немедленно остановить текущую выполняющуюся задачу\n"
        "• /agents — Список созданных AI-агентов в реестре\n"
        "• /repos — Список репозиториев на GitHub\n"
        "• /help — Инструкция по управлению на естественном языке"
    )
    await ui.reply(update, welcome_text)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return

    active_block = ""
    active = task_engine.get_active_task()
    if active:
        elapsed = int(time.time() - active.created_at)
        active_block = (
            "⚙️ **ТЕКУЩАЯ ЗАДАЧА В ПРОЦЕССЕ ВЫПОЛНЕНИЯ:**\n"
            f"• **ID:** `{active.task_id}`\n"
            f"• **Состояние:** `{active.state.value}`\n"
            f"• **Стадия:** {active.current_stage or 'Выполняется...'}\n"
            f"• **Репозиторий:** `{active.target_repo or '—'}` (`{active.target_branch}`)\n"
            f"• **Время работы:** `{elapsed} сек`\n"
            f"• **Команда:** _{active.command}_\n"
            "💡 _Отправь `СТОП` или `/stop` для отмены_\n\n"
            "────────────────────────────────────────\n"
        )

    brain_ok = await asyncio.to_thread(check_self_brain)
    brain_status = "🟢 В норме (LLM Router активен)" if brain_ok else "🔴 Ошибка связи с LLM"

    try:
        render_list = await asyncio.to_thread(get_services)
    except Exception:
        render_list = []

    services_lines = []
    for item in render_list:
        srv = item.get("service", {})
        name = srv.get("name", "unknown")
        runtime = STATE.get(name)

        if not runtime or runtime.state == ServiceState.HEALTHY:
            icon = "🟢"
            state_text = "online"
        elif runtime.state == ServiceState.WAITING_TOKEN:
            icon = "🔐"
            state_text = "waiting token"
        else:
            icon = "🚨"
            state_text = f"degraded ({runtime.last_error[:20]})"

        services_lines.append(f"{icon} `{name}` — {state_text}")

    services_block = "\n".join(services_lines) if services_lines else "• Нет данных"

    patrol_status = "🟢 Активен" if PATROL_STATS.get("is_alive") else "🟡 Ожидает первого цикла"
    patrol_runs = PATROL_STATS.get("total_runs", 0)
    agents_count = len(agent_registry.list_agents())

    status_msg = (
        f"{active_block}"
        "🛡 **SRE CONTROL PLANE: СТАТУС**\n\n"
        f"• 🧠 **Мозг агента:** {brain_status}\n"
        f"• ⏱ **SRE Patrol:** {patrol_status} (циклов: {patrol_runs})\n"
        f"• ☁️ **Облако 24/7:** Независим от ПК (Render Web)\n"
        f"• 🏭 **Зарегистрировано агентов:** {agents_count}\n"
        f"• 📡 **Сервисов под надзором Render:** {len(render_list)}\n\n"
        "**Инфраструктура:**\n"
        f"{services_block}\n\n"
        "🚀 _Автопатруль и Self-Heal активны в фоновом режиме_"
    )
    await ui.reply(update, status_msg)


async def stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return

    from core.team import cancel_team_run

    if cancel_team_run(update.effective_chat.id):
        await ui.reply(update, "🛑 Командная работа останавливается. Итог не будет собран.")
        return

    active = task_engine.get_active_task()
    if active:
        cancelled = task_engine.cancel_current_task(reason="Остановлено по команде /stop")
        cid = cancelled.task_id if cancelled else active.task_id
        cmd = cancelled.command if cancelled else active.command
        resp = (
            "🛑 **Текущая задача успешно остановлена**\n\n"
            f"• **ID:** `{cid}`\n"
            f"• **Команда:** _{cmd}_\n"
            "• **Состояние:** `CANCELLED`\n"
            "• **Task Lock:** Освобожден ✅\n\n"
            "Система разблокирована и готова к приему новых команд."
        )
        await ui.reply(update, resp)
    else:
        await ui.reply(update, "ℹ️ В данный момент нет активных выполняющихся задач.")


async def repos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return

    await update.message.reply_text("🔍 Запрашиваю список репозиториев с GitHub...")
    try:
        repos_data = await asyncio.to_thread(get_user_repositories)
        if not repos_data:
            await update.message.reply_text("📁 У тебя пока нет доступных репозиториев или не настроен токен GitHub.")
            return

        text = format_repositories_list(repos_data)
        if len(text) > 3000:
            for i in range(0, len(text), 3000):
                await ui.reply(update, text[i:i+3000])
        else:
            await ui.reply(update, text)
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка при получении репозиториев: {e}")


async def agents_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return

    agents = agent_registry.list_agents()
    if not agents:
        await update.message.reply_text(
            "📁 В реестре пока нет созданных агентов.\n\n"
            "Чтобы создать нового, напиши например:\n"
            "👉 `Создай нового агента MATIN MONITOR для проверки ботов`"
        )
        return

    lines = ["🏭 **Зарегистрированные AI-агенты:**\n"]
    for a in agents:
        status_icon = "🟢" if a.status.value in ("active", "ready") else "🟡"
        perms = ", ".join(a.permissions) if a.permissions else "standard"
        lines.append(f"{status_icon} **{a.name}** (`{a.agent_id}`) v{a.version}\n   • Статус: `{a.status.value}`\n   • Доступ: `{perms}`\n   • Репо: `{a.github_repo}`\n")

    text = "\n".join(lines)
    await ui.reply(update, text)


async def chat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return

    text = " ".join(context.args).strip() if getattr(context, "args", None) else ""
    if not text:
        await ui.reply(update, "💬 Напиши вопрос: `/chat что с агентами`")
        return

    from core.chat_agent import chat_reply
    reply = await chat_reply(text)
    await ui.reply(update, reply)


async def skills_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        await update.message.reply_text("⛔ Доступ ограничен.")
        return

    from core.skills import skill_registry

    skills = skill_registry.list_skills()
    if not skills:
        await ui.reply(update, "🧩 Скиллы не зарегистрированы.")
        return

    lines = ["🧩 **Скиллы MATIN:**\n"]
    for skill in skills:
        perms = ", ".join(skill.permissions)
        lines.append(
            f"• **{skill.title}** (`{skill.name}`)\n"
            f"   {skill.description}\n"
            f"   Доступ: `{perms}`\n"
        )
    lines.append("Пример: `восстанови matin-agent`")
    await ui.reply(update, "\n".join(lines))


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_allowed(user_id):
        return
    help_text = (
        "📖 **Справка по управлению MATIN META:**\n\n"
        "Ты можешь отправлять любые инженерные задачи обычным текстом:\n\n"
        "• **Чат с ДИПСИК (DeepSeek):**\n"
        "  `привет`, `что с агентами?` — короткий ответ по состоянию системы\n"
        "  `перезапусти matin-forge-cloud` — перезапуск сервиса на Render\n"
        "  `почини matin-forge-cloud` — self-heal с коммитом в GitHub\n"
        "  `восстанови matin-agent` — восстановить репозиторий: диагностика, ремонт, коммит\n"
        "  `восстанови репозиторий matin-agent` — то же самое, явная форма\n"
        "  `/skills` — список доступных скиллов\n"
        "  `/chat <вопрос>` — принудительно обратиться к чат-агенту\n\n"
        "• **Управление активной задачей:**\n"
        "  `СТАТУС` или `STATUS CHECK` — узнать, на какой стадии находится текущая задача\n"
        "  `СТОП` или `STOP CURRENT TASK` — немедленно прервать текущую задачу\n\n"
        "• **Создание агентов:**\n"
        "  `Создай агента MATIN MONITOR`\n"
        "  `Создай агента для мониторинга Telegram-ботов`\n\n"
        "• **Управление агентами:**\n"
        "  `Покажи моих агентов`\n"
        "  `Проверь агента matin-monitor`\n"
        "  `Удали агента matin-monitor` (запросит подтверждение)\n\n"
        "• **Командная работа ботов (в группе):**\n"
        "  `/team сделай сайт для моего сервиса` — Meta, Forge и др. обсуждают, делают и проверяют\n"
        "  `/stop` — остановить командную работу\n\n"
        "• **Кодинг-агент (терминал + git + тесты):**\n"
        "  `/code напиши python-скрипт для парсинга RSS` — новый проект на GitHub\n"
        "  `/code MATIN0893/matin-agent добавь endpoint /metrics` — правки в репозитории\n"
        "  `/sh python -V` — выполнить команду в своём терминале\n"
        "  `напиши функцию сортировки и запушь` — обычным текстом тоже работает\n\n"
        "• **Инфраструктура и проекты:**\n"
        "  `Список репозиториев`\n"
        "  `Проверь matin-agent`\n"
        "  `Найди источник ошибки 429 в MATIN0893/matin-agent`\n"
    )
    await ui.reply(update, help_text)


cancel_cmd = stop_cmd
repos_cmd = repos
status_cmd = status
start_cmd = start
