import asyncio

import pytest

from core import team, team_journal
from core.team import TeamRun


@pytest.fixture(autouse=True)
def _kb(tmp_path, monkeypatch):
    monkeypatch.setenv("MATIN_KB_PATH", str(tmp_path / "kb.db"))
    monkeypatch.setenv("TEAM_KEY", "k")
    monkeypatch.delenv("TEAM_AGENT_URL", raising=False)
    monkeypatch.setattr(team_journal, "push_journal", lambda: True)
    team._active.clear()
    yield
    team._active.clear()


def _run(task="сайт для сервиса", **kw):
    r = TeamRun(chat_id=1, task=task, user_id=5)
    for k, v in kw.items():
        setattr(r, k, v)
    return r


def test_record_and_read_back():
    r = _run(files={"index.html": "x"}, verdict="ревью: ок", plan="[ПЛАН] шапка", decisions=["идём по плану Meta"])
    assert team_journal.record_run(r, team_journal.OUTCOME_DONE) > 0
    entries = team_journal.recent()
    assert len(entries) == 1
    s = entries[0]["summary"]
    assert "сайт для сервиса" in s and "готово" in s and "index.html" in s and "идём по плану" in s


def test_empty_task_is_not_recorded():
    assert team_journal.record_run(_run(task="   "), team_journal.OUTCOME_DONE) == 0
    assert team_journal.recent() == []


def test_digest_is_newest_first_and_bounded():
    for i in range(8):
        team_journal.record_run(_run(task=f"задача номер {i}"), team_journal.OUTCOME_DONE)
    entries = team_journal.recent(5)
    assert "задача номер 7" in entries[0]["summary"]
    text = team_journal.digest(entries, max_chars=300)
    assert len(text) <= 300 + 10 and text.startswith("•")
    assert team_journal.digest([]) == ""


def test_other_knowledge_is_not_mixed_in():
    from core import knowledge

    knowledge.add_knowledge({"category": "team_exchange", "title": "x", "summary": "team_journal упомянут в тексте"})
    assert team_journal.recent() == []


def test_chat_format_handles_empty():
    assert "пуст" in team_journal.format_for_chat([])


# ---------- встраивание в запуск задачи ----------

class FakeBot:
    def __init__(self):
        self.messages, self.documents = [], []

    async def send_message(self, chat_id, text, **kw):
        self.messages.append(text)

    async def send_document(self, chat_id, document, filename=None, caption=None, **kw):
        self.documents.append(filename)


PLAN = "[ПЛАН]\nЗАДАНИЕ forge: сделать index.html"
FORGE = "Сделал.\n### FILE: index.html\n```html\n<h1>x</h1>\n```\n[СДЕЛАНО]"


def _patch(monkeypatch, mate):
    async def fake_llm(messages, max_tokens=1800, timeout=60.0):
        return "[РЕВЬЮ] ок" if "Проверь результат" in messages[-1]["content"] else PLAN

    monkeypatch.setattr(team, "meta_llm", fake_llm)
    monkeypatch.setattr(team, "ask_mate", mate)
    monkeypatch.setattr(team, "load_team_knowledge", lambda: [])
    monkeypatch.setattr(team, "save_team_knowledge", lambda e: None)


def test_finished_task_lands_in_journal(monkeypatch):
    async def mate(client, run_, m, payload):
        return {"review_plan": "[СОГЛАСЕН]", "execute": FORGE}.get(payload["kind"], "[ЗНАНИЕ ДЛЯ КОМАНДЫ] ок")

    _patch(monkeypatch, mate)
    asyncio.run(team.run_team_task(FakeBot(), 1, "сайт для сервиса", 5))
    entries = team_journal.recent()
    assert len(entries) == 1 and "готово" in entries[0]["summary"] and "index.html" in entries[0]["summary"]


def test_stopped_task_is_journaled(monkeypatch):
    async def mate(client, run_, m, payload):
        team.cancel_team_run(run_.chat_id)
        run_.check()
        return "[СОГЛАСЕН]"

    _patch(monkeypatch, mate)
    asyncio.run(team.run_team_task(FakeBot(), 1, "сайт", 5))
    assert "остановлено" in team_journal.recent()[0]["summary"]


def test_next_task_sees_previous_in_plan_and_for_mates(monkeypatch):
    seen = {"plan_prompt": "", "mate_task": ""}

    async def fake_llm(messages, max_tokens=1800, timeout=60.0):
        text = messages[-1]["content"]
        if "Проверь результат" in text:
            return "[РЕВЬЮ] ок"
        seen["plan_prompt"] = text
        return PLAN

    async def mate(client, run_, m, payload):
        # настоящий ask_mate собирает task так же; проверяем сам digest
        seen["mate_task"] = run_.journal_digest
        return {"review_plan": "[СОГЛАСЕН]", "execute": FORGE}.get(payload["kind"], "[ЗНАНИЕ ДЛЯ КОМАНДЫ] ок")

    team_journal.record_run(_run(task="старая задача про прайс"), team_journal.OUTCOME_DONE)
    monkeypatch.setattr(team, "meta_llm", fake_llm)
    monkeypatch.setattr(team, "ask_mate", mate)
    monkeypatch.setattr(team, "load_team_knowledge", lambda: [])
    monkeypatch.setattr(team, "save_team_knowledge", lambda e: None)
    asyncio.run(team.run_team_task(FakeBot(), 1, "новая задача", 5))
    assert "старая задача про прайс" in seen["plan_prompt"]
    assert "старая задача про прайс" in seen["mate_task"]


def test_journal_failure_does_not_break_task(monkeypatch):
    async def mate(client, run_, m, payload):
        return {"review_plan": "[СОГЛАСЕН]", "execute": FORGE}.get(payload["kind"], "[ЗНАНИЕ ДЛЯ КОМАНДЫ] ок")

    _patch(monkeypatch, mate)

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(team_journal, "record_run", boom)
    bot = FakeBot()
    asyncio.run(team.run_team_task(bot, 1, "сайт", 5))
    assert "project.zip" in bot.documents
