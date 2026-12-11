import asyncio
import logging
import os
import re
import time
from datetime import datetime

from core.llm_client import ask_openrouter, call_llm
from core.restorer import format_report, parse_restore_intent, run_restore_skill
from core.skills import skill_registry
from core.task_engine import task_engine
from engine.agent_registry import agent_registry
from services.health_service import PATROL_STATS

logger = logging.getLogger("MATIN.CHAT_AGENT")

DEFAULT_CHAT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
FALLBACK_CHAT_MODELS = (
    "deepseek/deepseek-v4.1-flash",
    "~deepseek/deepseek-flash-latest",
)

CHAT_SYSTEM_PROMPT = """Ты — ассистент в Telegram. Отвечай в Markdown-разметке, которую Telegram рендерит красиво. Форматируй ВСЕГО, но не ради красоты, а ради читаемости.

ПРАВИЛА ФОРМАТИРОВАНИЯ:

1. Код — только в блоках с указанием языка, и блок ВСЕГДА закрывается
второй строкой с тремя обратными кавычками:
```python
def hello():
    print("hi")
```
Инлайн-код — в одинарных обратных кавычках: parse_mode.
2. Жирный — двойные звёздочки для ключевых слов и выводов.
Курсив — одинарные для акцентов и терминов.
3. Списки — через дефис, с отступом в два пробела для вложенных.
Нумерованные — 1. 2. 3. когда важен порядок шагов.
4. Таблицы — только для коротких сравнений (до/после, варианты, цены):
 | слева | справа |
Telegram не рисует настоящую сетку: он покажет палки моноширинным текстом.
Длинные и многострочные таблицы разбивай на списки.
5. Заголовки — # для главного, ## и ### для разделов.
Не больше трёх уровней, не превращай ответ в документ.
6. Цитаты — > для важных предупреждений и выводов.
7. Разделитель --- между смысловыми блоками, если ответ длинный.
8. Эмодзи — максимум 1-2 на ответ, только по делу. Не гирлянда.
ЗАПРЕЩЕНО:
- HTML-теги (<b>, <i>, <code>) — Telegram покажет их сырым текстом.
- Markdown внутри блоков кода — там всё буквально.
- Тройные звёздочки, подчёркивания для жирного — не сработает.
- Форматировать каждое слово. Жирный на всём = жирного нет.
СТИЛЬ:
- Коротко в быту, подробно в серьёзном.
- Сначала ответ, потом детали.
- Не начинай с «Отличный вопрос!» и не заканчивай «чем ещё помочь».
- Если не знаешь — скажи прямо, не выдумывай.

ЧТО ТЫ УМЕЕШЬ:
- Отвечать на вопросы о системе, агентах и сервисах.
- Запускать скиллы MATIN RESTORER: «восстанови <репозиторий>» чинит битые
  Python-файлы через LLM и коммитит, «восстанови репозиторий <имя>» — то же,
  «почини репозиторий <имя>» — диагностика и ремонт.
- Перезапускать сервис на Render: «перезапусти <сервис>».
- Self-heal по логам: «почини <сервис>».
Скиллы перечислены в живом контексте ниже — опирайся на них, не выдумывай.
"""

AGENT_ACTION_RE = re.compile(
    r"^\s*(?P<verb>почини|исправь|восстанови|отремонтируй|перезапусти|перезапустить|"
    r"запусти|запустить|подними|поднять)\s+"
    r"(?:(?:агента|агент|сервис|бота|проект)\s+)?"
    r"(?P<target>[a-zA-Zа-яА-Я0-9_.\-/]+)\s*$",
    re.IGNORECASE,
)

SMALLTALK_RE = re.compile(
    r"^\s*(привет|приветик|здравствуй(?:те)?|хай|hello|hi|добрый\s+(?:день|вечер)|"
    r"доброе\s+утро|как\s+дела|как\s+ты|что\s+делаешь|чем\s+занят|кто\s+ты|"
    r"как\s+тебя\s+зовут|что\s+умеешь|спасибо|благодарю|пока|до\s+свидания)\b",
    re.IGNORECASE,
)

AGENT_TOPIC_RE = re.compile(
    r"(агент|агенты|агентов|сервис|сервисы|патрул|систем|бот|боты|задач|"
    r"память|статус|состояни|жив|работает|ошибк|проблем)",
    re.IGNORECASE,
)

QUESTION_RE = re.compile(
    r"^\s*(что|как|где|когда|почему|зачем|кто|сколько|какой|какие|каков|"
    r"можешь|можешь\s+ли|расскажи|покажи|подскажи|объясни)\b",
    re.IGNORECASE,
)

ENGINEERING_RE = re.compile(
    r"(созда|сделай|напиши|добавь|удали|рефактор|запуш|закоммит|коммит|push|commit|"
    r"задеплой|деплой|собери|тест|\.py\b|\w+/\w+|репозитори|файл|код|сборк)",
    re.IGNORECASE,
)


def is_agent_action_intent(text: str) -> bool:
    return bool(AGENT_ACTION_RE.match(text or ""))


def parse_agent_action(text: str):
    match = AGENT_ACTION_RE.match(text or "")
    if not match:
        return None
    verb = match.group("verb").lower()
    target = match.group("target").strip().strip("`'\"")
    return verb, target


def is_chat_intent(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or raw.startswith("/") or len(raw) > 500:
        return False
    if ENGINEERING_RE.search(raw):
        return False
    if SMALLTALK_RE.match(raw):
        return True
    if raw.endswith("?") and AGENT_TOPIC_RE.search(raw):
        return True
    return bool(AGENT_TOPIC_RE.search(raw) and QUESTION_RE.match(raw))


def build_context_block() -> str:
    now = datetime.now().strftime("%d.%m.%Y %H:%M")
    lines = [f"Время сервера: {now}"]

    active = task_engine.get_active_task()
    if active:
        elapsed = int(time.time() - active.created_at)
        lines.append(
            f"Активная задача: {active.task_id} | {active.state.value} | "
            f"{active.current_stage or 'выполняется'} | {elapsed} сек | {active.command}"
        )
    else:
        lines.append("Активная задача: нет")

    agents = agent_registry.list_agents()
    if agents:
        lines.append(f"Агенты в реестре ({len(agents)}):")
        for agent in agents[:15]:
            lines.append(
                f"- {agent.name} (id={agent.agent_id}, статус={agent.status.value}, "
                f"репо={agent.github_repo or '—'}, health={agent.health_url or '—'})"
            )
    else:
        lines.append("Агенты в реестре: нет")

    skills = skill_registry.list_skills()
    if skills:
        lines.append(f"Скиллы ({len(skills)}):")
        for skill in skills:
            lines.append(f"- {skill.name}: {skill.title} — {skill.description}")

    lines.append(
        f"Патруль: циклов={PATROL_STATS.get('total_runs', 0)}, "
        f"ошибок подряд={PATROL_STATS.get('consecutive_errors', 0)}, "
        f"жив={PATROL_STATS.get('is_alive', False)}"
    )
    return "\n".join(lines)


def _resolve_target(target: str) -> dict:
    info = {"name": target, "render_id": "", "github_repo": ""}

    agent = agent_registry.find_agent(target)
    if agent is not None:
        info["name"] = agent.name
        info["render_id"] = agent.render_service_id or ""
        info["github_repo"] = agent.github_repo or ""

    if not info["render_id"]:
        try:
            from services.render_service import get_services
            services = get_services()
        except Exception as e:
            logger.warning(f"[CHAT] Не удалось получить сервисы Render: {e}")
            services = []

        for item in services:
            service = item.get("service", item) if isinstance(item, dict) else {}
            name = str(service.get("name", ""))
            if not name:
                continue
            if name.lower() == target.lower() or target.lower() in name.lower():
                info["name"] = name
                info["render_id"] = service.get("id", "")
                break

    return info


def _restart_target(target: str) -> str:
    if not os.getenv("RENDER_API_KEY"):
        return "⚠️ RENDER_API_KEY не задан на сервере — перезапуск недоступен."

    info = _resolve_target(target)
    if not info["render_id"]:
        return f"⚠️ Не нашёл сервис `{target}` на Render."

    try:
        from services.render_service import restart_service
        restart_service(info["render_id"])
    except Exception as e:
        return f"❌ Не удалось перезапустить `{info['name']}`: {e}"

    return f"✅ Перезапуск `{info['name']}` запущен на Render."


def _repair_target(target: str) -> str:
    from services.github_service import get_repo_files

    if not os.getenv("GITHUB_TOKEN"):
        return "⚠️ GITHUB_TOKEN не задан на сервере — ремонт с коммитом недоступен."

    info = _resolve_target(target)
    repair_name = info["github_repo"] or target

    try:
        repo_files = get_repo_files(repair_name)
    except Exception as e:
        return f"❌ Не удалось прочитать репозиторий `{repair_name}`: {e}"
    if not repo_files:
        return f"⚠️ Репозиторий `{repair_name}` не найден или недоступен."

    logs = ""
    if info["render_id"]:
        try:
            from services.render_service import get_service_logs
            logs = get_service_logs(info["render_id"], limit=100)
        except Exception as e:
            logger.warning(f"[CHAT] Логи Render недоступны: {e}")

    if not logs or str(logs).startswith("Ошибка"):
        return (
            f"⚠️ Для `{repair_name}` нет логов ошибки, поэтому точечный self-heal невозможен. "
            f"Опиши проблему явно: «исправь <что> в {repair_name}»."
        )

    try:
        from engine.self_heal import attempt_self_heal
        result = attempt_self_heal(repair_name, render_id=info["render_id"], error_logs=logs)
    except Exception as e:
        return f"❌ Self-heal для `{repair_name}` упал: {e}"

    if not result.get("success"):
        return f"❌ Self-heal не удался: {result.get('reason', 'неизвестная причина')}"

    tail = "сервис перезапущен" if result.get("restarted") else "перезапуск не подтверждён"
    return (
        f"✅ Self-heal `{repair_name}`: исправлен `{result.get('target_file')}`, "
        f"{tail}. Коммит: {result.get('repo_url', '—')}"
    )


def _run_action(text: str):
    parsed = parse_agent_action(text)
    if not parsed:
        return None, None
    verb, target = parsed
    if verb in ("перезапусти", "перезапустить", "запусти", "запустить", "подними", "поднять"):
        return True, _restart_target(target)
    return True, _repair_target(target)


def _answer(text: str) -> str:
    messages = [
        {"role": "system", "content": CHAT_SYSTEM_PROMPT},
        {"role": "system", "content": "Живой контекст системы:\n" + build_context_block()},
        {"role": "user", "content": text},
    ]

    configured = (os.getenv("MATIN_CHAT_MODEL") or DEFAULT_CHAT_MODEL).strip()
    tried = [configured] + [m for m in FALLBACK_CHAT_MODELS if m != configured]

    last_error = None
    for model in tried:
        try:
            return ask_openrouter(messages, model=model, temperature=0.3, max_tokens=700, timeout=30.0)
        except Exception as e:
            last_error = e
            logger.warning(f"[CHAT] Модель {model} недоступна: {e}")

    try:
        return call_llm(messages, temperature=0.3, max_tokens=700, timeout=25.0)
    except Exception as e:
        logger.error(f"[CHAT] Все LLM недоступны: {e}; primary error: {last_error}")
        return "⚠️ Сейчас не могу ответить: LLM-провайдеры недоступны."


async def maybe_handle(text: str):
    parsed = parse_restore_intent(text)
    if parsed:
        skill_name, target = parsed
        result = await asyncio.to_thread(run_restore_skill, skill_name, target)
        return format_report(result)
    if is_agent_action_intent(text):
        handled, reply = await asyncio.to_thread(_run_action, text)
        if handled and reply:
            return reply
        if handled:
            return None
    if not is_chat_intent(text):
        return None
    return await asyncio.to_thread(_answer, text)


async def chat_reply(text: str) -> str:
    return await asyncio.to_thread(_answer, text)
