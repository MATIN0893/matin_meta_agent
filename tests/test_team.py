import asyncio
import zipfile
import io
import json

import pytest

from core import team
from core.team import (
    Cancelled,
    Mate,
    TeamError,
    TeamRun,
    allowed_for_team,
    chat_allowed,
    extract_files,
    is_against,
    make_zip,
    parse_assignments,
    review_ok,
    run_team_task,
)

PLAN = (
    "[ПЛАН]\nЦель: сайт.\nШаги: 1. верстка.\n"
    "ЗАДАНИЕ forge: сделать index.html и style.css\n"
    "ЗАДАНИЕ agent: проверить форму\n"
    "Нужно от Матина: телефон и адрес"
)
FORGE_OUT = (
    "Сделал.\n\n### FILE: index.html\n```html\n<h1>Сервис</h1> [УКАЖИ_ТЕЛЕФОН]\n```\n\n"
    "### FILE: css/style.css\n```css\nbody{margin:0}\n```\n[СДЕЛАНО]"
)


class FakeBot:
    def __init__(self):
        self.messages = []
        self.documents = []

    async def send_message(self, chat_id, text, **kw):
        self.messages.append(text)

    async def send_document(self, chat_id, document, filename=None, caption=None, **kw):
        self.documents.append((filename, document.read()))


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    # Тесты не пишут в настоящую базу знаний и не ходят в GitHub.
    monkeypatch.setenv("MATIN_KB_PATH", str(tmp_path / "kb.db"))
    monkeypatch.setattr(team.kb_sync, "push", lambda repo=None: True)
    monkeypatch.setenv("TEAM_KEY", "k")
    monkeypatch.delenv("TEAM_AGENT_URL", raising=False)
    team._active.clear()
    team._active_tasks.clear()
    yield
    team._active.clear()
    team._active_tasks.clear()


# ---------- разбор ----------

def test_parse_assignments_splits_roles():
    res = parse_assignments(PLAN, ["forge", "agent"])
    assert res["forge"].startswith("сделать index.html")
    assert res["agent"].startswith("проверить форму")


def test_parse_assignments_fallback_gives_forge_whole_plan():
    res = parse_assignments("просто текст", ["forge"])
    assert res == {"forge": "просто текст"}


def test_is_against_reads_first_line_only():
    assert is_against("[ПРОТИВ]\nнужен другой стек")
    assert not is_against("[СОГЛАСЕН]\nно я бы не был против")
    assert not is_against("")


def test_review_ok():
    assert review_ok("[РЕВЬЮ] ок")
    assert not review_ok("[РЕВЬЮ] ПРОБЛЕМЫ\n1. index.html: битая ссылка")
    assert not review_ok("")


def test_extract_files_rejects_unsafe_paths():
    text = (
        "### FILE: ../evil.sh\n```sh\nx\n```\n"
        "### FILE: /etc/passwd\n```\nx\n```\n"
        "### FILE: C:\\win.txt\n```\nx\n```\n"
        "### FILE: ok/a.txt\n```\nhello\n```\n"
    )
    assert list(extract_files(text)) == ["ok/a.txt"]


def test_zip_roundtrip():
    data = make_zip({"a/b.txt": "привет"})
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert zf.read("a/b.txt").decode() == "привет"


def test_access_rules(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ADMIN_ID", "5079072619")
    monkeypatch.delenv("ALLOWED_USERS", raising=False)
    assert allowed_for_team(5079072619)
    assert not allowed_for_team(1)
    monkeypatch.setenv("ALLOWED_USERS", "1, 2")
    assert allowed_for_team(2)
    monkeypatch.setenv("GROUP_CHAT_ID", "-1003721047183")
    assert chat_allowed(-1003721047183, "supergroup")
    assert not chat_allowed(-100999, "supergroup")
    assert chat_allowed(42, "private")
    monkeypatch.delenv("GROUP_CHAT_ID")
    assert not chat_allowed(-1003721047183, "supergroup")


# ---------- сценарии ----------

def _patch(monkeypatch, llm, mate):
    async def fake_llm(messages, max_tokens=1800, timeout=60.0):
        return llm(messages)

    monkeypatch.setattr(team, "meta_llm", fake_llm)
    monkeypatch.setattr(team, "ask_mate", mate)


def test_happy_path_delivers_zip_and_summary(monkeypatch):
    calls = []

    def llm(messages):
        text = messages[-1]["content"]
        return "[РЕВЬЮ] ок" if "Проверь результат" in text else PLAN

    async def mate(client, run_, m, payload):
        calls.append(payload["kind"])
        return {"review_plan": "[OK]", "knowledge_exchange": "[KNOWLEDGE] Check inputs", "execute": FORGE_OUT}[payload["kind"]]

    _patch(monkeypatch, llm, mate)
    bot = FakeBot()
    run(run_team_task(bot, 1, "сайт для сервиса", 5))

    assert calls == ["review_plan", "knowledge_exchange", "knowledge_exchange", "execute"]
    assert bot.documents and bot.documents[0][0] == "project.zip"
    names = zipfile.ZipFile(io.BytesIO(bot.documents[0][1])).namelist()
    assert set(names) == {"index.html", "css/style.css"}
    final_msg = bot.messages[-1]
    data = json.loads(final_msg)
    assert data["task"] == "сайт для сервиса"
    assert data["files"] == ["index.html", "css/style.css"]
    assert data["need"] == "телефон и адрес"
    assert data["placeholders"] == ["[УКАЖИ_ТЕЛЕФОН]"]
    assert data["verdict"] == "ревью: ок"
    assert [name for name, _ in bot.documents] == ["project.zip", "project.json"]
    bundle = json.loads(bot.documents[1][1].decode("utf-8"))
    assert bundle["files"]["index.html"].startswith("<h1>")
    assert bundle["files"]["css/style.css"].startswith("body")
    assert bundle["plan"].startswith("[ПЛАН]")
    assert 1 not in team._active


def test_objection_triggers_one_revision_then_meta_decides(monkeypatch):
    kinds = []
    llm_calls = []

    def llm(messages):
        text = messages[-1]["content"]
        llm_calls.append(text[:30])
        if "Споры по плану исчерпаны" in text:
            return "[РЕШЕНИЕ] идём по плану Meta"
        if "Проверь результат" in text:
            return "[РЕВЬЮ] ок"
        return PLAN

    async def mate(client, run_, m, payload):
        kinds.append(payload["kind"])
        if payload["kind"] == "review_plan":
            return "[ПРОТИВ]\nнужен другой стек"
        return FORGE_OUT

    _patch(monkeypatch, llm, mate)
    bot = FakeBot()
    run(run_team_task(bot, 2, "сайт", 5))

    assert kinds.count("review_plan") == team.MAX_PLAN_ROUNDS  # не бесконечно
    assert any("[РЕШЕНИЕ]" in m for m in bot.messages)
    assert bot.documents


def test_review_problems_trigger_single_fix_round(monkeypatch):
    kinds = []
    reviews = iter(["[РЕВЬЮ] ПРОБЛЕМЫ\n1. index.html: пусто", "[РЕВЬЮ] ок"])

    def llm(messages):
        text = messages[-1]["content"]
        if "Проверь результат" in text:
            return next(reviews)
        return PLAN

    async def mate(client, run_, m, payload):
        kinds.append(payload["kind"])
        if payload["kind"] == "review_plan":
            return "[СОГЛАСЕН]"
        if payload["kind"] == "knowledge_exchange":
            return "[\u0417\u041d\u0410\u041d\u0418\u0415 \u0414\u041b\u042f \u041a\u041e\u041c\u0410\u041d\u0414\u042b] Check inputs."
        if payload["kind"] == "execute":
            return FORGE_OUT
        return "### FILE: index.html\n```html\n<h1>Исправлено</h1>\n```\n[СДЕЛАНО]"

    _patch(monkeypatch, llm, mate)
    bot = FakeBot()
    run(run_team_task(bot, 3, "сайт", 5))

    assert kinds == ["review_plan", "knowledge_exchange", "knowledge_exchange", "execute", "fix"]
    zf = zipfile.ZipFile(io.BytesIO(bot.documents[0][1]))
    assert "Исправлено" in zf.read("index.html").decode()
    final_msg = bot.messages[-1]
    data = json.loads(final_msg)
    assert data["verdict"] == "ревью после правок: ок"


def test_stop_cancels_before_delivery(monkeypatch):
    def llm(messages):
        return PLAN

    async def mate(client, run_, m, payload):
        team.cancel_team_run(run_.chat_id)
        run_.check()
        return "[СОГЛАСЕН]"

    _patch(monkeypatch, llm, mate)
    bot = FakeBot()
    run(run_team_task(bot, 4, "сайт", 5))

    assert any("Остановлено" in m for m in bot.messages)
    assert not bot.documents
    assert 4 not in team._active


def test_teammate_failure_is_reported_not_fatal(monkeypatch):
    def llm(messages):
        return "[РЕВЬЮ] ок" if "Проверь результат" in messages[-1]["content"] else PLAN

    async def mate(client, run_, m, payload):
        if payload["kind"] == "review_plan":
            raise TeamError("Forge Cloud не отвечает")
        return FORGE_OUT

    _patch(monkeypatch, llm, mate)
    bot = FakeBot()
    run(run_team_task(bot, 5, "сайт", 5))
    assert any("не отвечает" in m for m in bot.messages)
    assert bot.documents


def test_everyone_down_gives_clear_message(monkeypatch):
    async def mate(client, run_, m, payload):
        raise TeamError("Forge Cloud: HTTP 503")

    _patch(monkeypatch, lambda messages: PLAN, mate)
    bot = FakeBot()
    run(run_team_task(bot, 6, "сайт", 5))
    assert any("Работа не выполнена" in m for m in bot.messages)


def test_refuses_without_team_key(monkeypatch):
    monkeypatch.delenv("TEAM_KEY")
    bot = FakeBot()
    run(run_team_task(bot, 7, "сайт", 5))
    assert any("TEAM_KEY" in m for m in bot.messages)


def test_second_task_in_same_chat_is_refused():
    team._active[8] = TeamRun(chat_id=8, task="x", user_id=1)
    bot = FakeBot()
    run(run_team_task(bot, 8, "ещё", 5))
    assert any("Уже работаю" in m for m in bot.messages)


def test_call_limit_per_bot_is_enforced(monkeypatch):
    r = TeamRun(chat_id=9, task="x", user_id=1)
    r.calls["forge"] = team.MAX_CALLS_PER_BOT
    mate_obj = Mate("forge", "Forge Cloud", "p", "http://x")
    with pytest.raises(TeamError):
        run(team.ask_mate(None, r, mate_obj, {"kind": "review_plan"}))


def test_total_timeout_is_enforced(monkeypatch):
    r = TeamRun(chat_id=10, task="x", user_id=1)
    r.started -= team.TOTAL_TIMEOUT + 1
    with pytest.raises(TeamError):
        r.check()


def test_cancelled_run_raises():
    r = TeamRun(chat_id=11, task="x", user_id=1)
    r.cancelled = True
    with pytest.raises(Cancelled):
        r.check()


def test_stop_cancels_inflight_team_task_immediately(monkeypatch):
    import asyncio

    async def blocked_plan(run_, workers, extra=""):
        started.set()
        await asyncio.Event().wait()

    started = asyncio.Event()
    monkeypatch.setattr(team, "_make_plan", blocked_plan)
    bot = FakeBot()

    async def scenario():
        worker = asyncio.create_task(team.run_team_task(bot, 909, "long task", 5))
        await asyncio.wait_for(started.wait(), timeout=1)
        assert team.cancel_team_run(909) is True
        await asyncio.wait_for(worker, timeout=1)
        assert 909 not in team._active
        assert 909 not in team._active_tasks
        assert any("Остановлено" in message for message in bot.messages)

    run(scenario())
