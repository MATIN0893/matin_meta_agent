"""Continuous learning: fetch trusted docs, summarize honestly, store, report."""

import html
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from html import escape

import httpx

from core import knowledge
from core.llm_client import call_llm

logger = logging.getLogger("MATIN.META.LEARNING")


def chat_sync(messages, **kwargs):
    return call_llm(
        messages,
        temperature=kwargs.get("temperature", 0.1),
        max_tokens=kwargs.get("max_tokens", 900),
        timeout=kwargs.get("timeout", 60),
    )


DEFAULT_SOURCES = [
    {
        "url": "https://docs.python.org/3/whatsnew/3.13.html",
        "title": "Python 3.13: What's New",
        "category": "Python",
    },
    {
        "url": "https://fastapi.tiangolo.com/release-notes/",
        "title": "FastAPI release notes",
        "category": "FastAPI",
    },
    {
        "url": "https://aiogram.dev/",
        "title": "aiogram documentation",
        "category": "aiogram",
    },
    {
        "url": "https://owasp.org/www-project-top-ten/",
        "title": "OWASP Top 10",
        "category": "Безопасность",
    },
    {
        "url": "https://github.blog/changelog/",
        "title": "GitHub changelog",
        "category": "GitHub",
    },
    {
        "url": "https://render.com/docs",
        "title": "Render documentation",
        "category": "Render",
    },
]

ALLOWED_STATUS = {"изучено", "требует дальнейшего изучения"}

SUMMARY_PROMPT = (
    "Ты извлекаешь знания строго из предоставленного текста источника. "
    "Не добавляй факты, которых нет в тексте. Если данных мало, поставь статус "
    "\"требует дальнейшего изучения\". Верни только один JSON-объект без markdown: "
    "{\"title\": \"...\", \"category\": \"...\", \"summary\": \"кратко 2-3 предложения\", "
    "\"explanation\": \"объяснение простыми словами\", \"version\": \"версия или пусто\", "
    "\"practical_idea\": \"конкретное упражнение или пусто\", "
    "\"status\": \"изучено|требует дальнейшего изучения\", \"next_steps\": \"что изучить дальше\"}"
)


def _strip_html(raw: str) -> str:
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def fetch_page(url: str, timeout: float = 15.0) -> str:
    response = httpx.get(
        url,
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": "MATIN-FORGE-CLOUD/2.0 (learning; +https://github.com/MATIN0893)"},
    )
    response.raise_for_status()
    return _strip_html(response.text)[:6000]


def _parse_json(text: str) -> dict:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def summarize(source: dict, text: str, chat=None) -> dict:
    chat = chat or chat_sync
    prompt = (
        f"Источник: {source.get('title', '')} ({source.get('url', '')})\n"
        f"Категория источника: {source.get('category', 'общее')}\n\n"
        f"Текст источника:\n{text[:5500]}"
    )
    messages = [
        {"role": "system", "content": SUMMARY_PROMPT},
        {"role": "user", "content": prompt},
    ]
    raw = chat(messages, temperature=0.1, max_tokens=900, timeout=60)
    data = _parse_json(raw or "")
    title = str(data.get("title", "")).strip()
    summary = str(data.get("summary", "")).strip()
    if not title or not summary:
        return {}
    status = str(data.get("status", "")).strip()
    if status not in ALLOWED_STATUS:
        status = "изучено"
    return {
        "title": title[:200],
        "category": str(data.get("category") or source.get("category", "общее"))[:80],
        "summary": summary[:1200],
        "explanation": str(data.get("explanation", "")).strip()[:2500],
        "version": str(data.get("version", "")).strip()[:80],
        "practical_idea": str(data.get("practical_idea", "")).strip()[:500],
        "status": status,
        "next_steps": str(data.get("next_steps", "")).strip()[:500],
        "source_url": source.get("url", ""),
        "source_title": source.get("title", ""),
        "level": 2,
    }


def _sources() -> list[dict]:
    raw = (os.getenv("MATIN_LEARNING_SOURCES") or "").strip()
    if not raw:
        return DEFAULT_SOURCES
    sources = []
    for url in raw.split(","):
        url = url.strip()
        if url:
            sources.append({"url": url, "title": url, "category": "внешний источник"})
    return sources or DEFAULT_SOURCES


def _next_batch(sources: list[dict], size: int) -> list[dict]:
    if not sources:
        return []
    cursor = int(knowledge.get_meta("source_cursor", "0") or 0) % len(sources)
    batch = [sources[(cursor + i) % len(sources)] for i in range(min(size, len(sources)))]
    knowledge.set_meta("source_cursor", str((cursor + len(batch)) % len(sources)))
    return batch


def run_daily_cycle(
    max_sources: int = 3,
    fetch=None,
    chat=None,
    sources: list[dict] | None = None,
) -> dict:
    fetch = fetch or fetch_page
    chat = chat or chat_sync
    batch = _next_batch(sources if sources is not None else _sources(), max_sources)
    studied: list[dict] = []
    skipped: list[dict] = []
    for source in batch:
        try:
            text = fetch(source["url"])
        except Exception as e:  # noqa: BLE001 - one bad source must not stop learning
            skipped.append({"url": source["url"], "reason": f"fetch: {e}"[:200]})
            continue
        if len(text) < 200:
            skipped.append({"url": source["url"], "reason": "слишком мало текста"})
            continue
        try:
            entry = summarize(source, text, chat=chat)
        except Exception as e:  # noqa: BLE001 - LLM failure is reported, not hidden
            skipped.append({"url": source["url"], "reason": f"llm: {e}"[:200]})
            continue
        if not entry:
            skipped.append({"url": source["url"], "reason": "не удалось разобрать ответ"})
            continue
        entry["id"] = knowledge.add_knowledge(entry)
        studied.append(entry)
        if entry.get("practical_idea") and not knowledge.has_practice(entry["id"]):
            knowledge.add_practice(entry["id"], entry["practical_idea"])
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    knowledge.set_meta("last_daily_run", now)
    return {"studied": studied, "skipped": skipped, "at": now}


def _e(value) -> str:
    return escape(str(value or ""), quote=False)


def format_daily(result: dict) -> str:
    studied = result.get("studied") or []
    skipped = result.get("skipped") or []
    lines = ["🧠 <b>MATIN META AGENT · цикл обучения</b>", ""]
    if not studied:
        lines.append("Честно: новых знаний не сохранено — источники недоступны или ответ не разобран.")
    for item in studied:
        lines.append(f"• <b>{_e(item['title'])}</b> [{_e(item['category'])}] — {_e(item['status'])}")
        lines.append(f"  {_e(item['summary'][:300])}")
        if item.get("source_url"):
            lines.append(f"  Источник: {_e(item['source_url'])}")
    if skipped:
        lines.append("")
        lines.append("Пропущено: " + _e(", ".join(s["url"] for s in skipped[:5])))
    stats = knowledge.stats()
    lines.append("")
    lines.append(f"В базе знаний: {stats['knowledge']} записей, практик: {stats['practice']}.")
    return "\n".join(lines)


def weekly_report(days: int = 7) -> str:
    since_dt = datetime.now(timezone.utc) - timedelta(days=days)
    since = since_dt.isoformat(timespec="seconds")
    entries = knowledge.list_knowledge(since=since, limit=100)
    practices = [p for p in knowledge.list_practice(limit=100) if p["created_at"] >= since]
    categories = sorted({e["category"] for e in entries})
    required = [e for e in entries if e["status"] != "изучено"]
    next_steps = [e["next_steps"] for e in entries if e["next_steps"]]
    next_topics = []
    for step in next_steps:
        if step not in next_topics:
            next_topics.append(step)

    lines = [
        "📊 <b>MATIN META AGENT — WEEKLY INTELLIGENCE REPORT</b>",
        f"Период: {since_dt.date().isoformat()} — {datetime.now(timezone.utc).date().isoformat()}",
        "",
        f"<b>1. Изучено за неделю:</b> {len(entries)} записей.",
    ]
    for e in entries[:15]:
        lines.append(f"• {_e(e['title'])} ({_e(e['category'])}, {e['created_at'][:10]}) — {_e(e['status'])}")
    if not entries:
        lines.append("Честно: за этот период новых знаний в базе нет.")

    lines += ["", "<b>2. Технологии и инструменты:</b> " + _e(", ".join(categories) if categories else "нет данных")]
    lines += ["", "<b>3. Новые навыки:</b> " + _e(", ".join(categories) if categories else "не зафиксированы")]
    lines += ["", f"<b>4. Практические задачи:</b> {len(practices)} запланировано."]
    for p in practices[:10]:
        lines.append(f"• {_e(p['task'][:160])} — {_e(p['status'])}")
    if not practices:
        lines.append("Практических задач не создано.")
    lines += [
        "",
        "<b>5. Тесты и проверки:</b> автоматическая проверка практик не проводилась; "
        "статус «проверено на практике» без доказательств не присваивается.",
        "",
        "<b>6. Проекты улучшены:</b> " + _e(", ".join(sorted({e['projects'] for e in entries if e['projects']})) or "не отмечены"),
        "",
        "<b>7. Уязвимости и риски:</b> отдельный аудит безопасности за период не запускался; "
        "данные не подтверждены — не выдаю их за проверку.",
        "",
        f"<b>8. Требуют дополнительной практики:</b> {len(required)}",
    ]
    for e in required[:10]:
        lines.append(f"• {_e(e['title'])}")
    lines += ["", "<b>9. Что изучить дальше:</b>"]
    lines.extend(f"• {_e(t)}" for t in next_topics[:10])
    if not next_topics:
        lines.append("• Продолжить цикл обучения по приоритетным технологиям.")
    lines += ["", "<b>10. План на следующую неделю:</b>"]
    plan = sorted({e["category"] for e in entries})[:5]
    lines.extend(f"• Практика и документация: {_e(c)}" for c in plan)
    lines.append("• Один практический инструмент + тесты, с записью результата.")
    lines.append("")
    lines.append("Источники указаны в записях базы знаний: /knowledge")
    return "\n".join(lines)
