"""Журнал команды: что за задачи брали, что решили, чем кончилось.

Хранится в общей базе знаний Meta (SQLite) и синхронизируется в GitHub (ветка kb-data)
через core.kb_sync, поэтому переживает перезапуск Render. Босс читает журнал перед
планом, а коллеги получают краткую выжимку вместе с задачей.
"""

import logging
import time
from datetime import datetime, timezone
from typing import Optional

from core import kb_sync, knowledge

logger = logging.getLogger("MATIN.TEAM.JOURNAL")

CATEGORY = "team_journal"
DIGEST_LIMIT = 5
DIGEST_CHARS = 1400

OUTCOME_DONE = "готово"
OUTCOME_STOPPED = "остановлено"
OUTCOME_FAILED = "ошибка"
OUTCOME_EMPTY = "не выполнено"


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def record_run(run, outcome: str) -> int:
    """Записать итог задачи в журнал (локально; отправку на GitHub делает push_journal)."""
    task = _clean(run.task, 400)
    if not task:
        return 0
    files = list(getattr(run, "files", {}) or {})
    decisions = [_clean(d, 300) for d in getattr(run, "decisions", [])]
    parts = [
        f"Итог: {outcome}.",
        f"Файлы: {', '.join(files[:12])}." if files else "Файлов нет.",
    ]
    if getattr(run, "verdict", ""):
        parts.append(f"Проверка: {run.verdict}.")
    if decisions:
        parts.append("Решения: " + " | ".join(decisions[:3]))
    summary = _clean(f"{task} — " + " ".join(parts), 1200)
    explanation = _clean(
        f"План: {getattr(run, 'plan', '')}\nЭтап на момент завершения: {run.stage}.", 2400
    )
    stamp = time.time_ns()
    return knowledge.add_knowledge({
        "category": CATEGORY,
        "title": f"Журнал: {task[:80]}",
        "summary": summary,
        "explanation": explanation,
        "source_url": f"team://journal/{run.chat_id}/{stamp}",
        "source_title": outcome,
        "status": "journal",
        "level": 2,
        "projects": "MATIN BRAIN CORE",
        "practical_idea": "Учитывать прошлые задачи и решения при планировании.",
    })


def push_journal() -> bool:
    """Отправить базу в GitHub (ветка kb-data). Вызывать в потоке, ошибки не фатальны."""
    try:
        return bool(kb_sync.push())
    except Exception:  # noqa: BLE001 - журнал остаётся локально
        logger.exception("Не удалось отправить журнал в GitHub")
        return False


def recent(limit: int = DIGEST_LIMIT) -> list[dict]:
    try:
        rows = knowledge.search_knowledge(CATEGORY, limit=max(limit * 4, 20))
    except Exception:  # noqa: BLE001 - журнал не должен ломать работу команды
        logger.exception("Не удалось прочитать журнал")
        return []
    return [r for r in rows if r.get("category") == CATEGORY][:limit]


def _date(entry: dict) -> str:
    raw = str(entry.get("created_at") or "")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%d.%m")
    except ValueError:
        return raw[:5]


def digest(entries: Optional[list[dict]] = None, max_chars: int = DIGEST_CHARS) -> str:
    """Компактная выжимка для промпта: самые свежие записи первыми, без обрезки посреди записи."""
    entries = recent() if entries is None else entries
    lines, total = [], 0
    for e in entries:
        line = f"• {_date(e)}: {_clean(e.get('summary', ''), 260)}"
        if total + len(line) > max_chars:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines)


def format_for_chat(entries: list[dict]) -> str:
    if not entries:
        return "Журнал пока пуст: команда ещё не выполняла задач."
    out = ["📒 Журнал команды (последние задачи):"]
    for e in entries:
        out.append(f"\n{_date(e)} · {e.get('source_title', '')}\n{_clean(e.get('summary', ''), 500)}")
    return "\n".join(out)
