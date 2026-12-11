"""Командный режим: Meta Agent ведёт задачу вместе с другими ботами команды.

Схема. Боты в Telegram не видят сообщения друг друга, поэтому общаются по HTTP
(POST {mate}/team/turn с общим секретом TEAM_KEY). Каждый коллега отвечает своим
LLM и сам публикует реплику в группе своим токеном — в чате виден живой диалог.
Meta Agent ведёт протокол: [ПЛАН] -> согласование -> [СДЕЛАНО] -> [РЕВЬЮ] -> [ИТОГ].

Зацикливание исключено конструктивно: порядок реплик задаёт оркестратор, число
вызовов каждого бота ограничено, общее время ограничено, /stop обрывает работу.
"""

import asyncio
import io
import json
import logging
import os
import posixpath
import re
import time
import zipfile
from dataclasses import dataclass, field
from typing import Optional

import httpx

from core import kb_sync, knowledge, team_journal, team_prompts as P
from core.llm_client import call_llm

logger = logging.getLogger("MATIN.TEAM")

MAX_PLAN_ROUNDS = 2          # согласование плана: исходный + одна правка
MAX_CALLS_PER_BOT = 6        # жёсткий предел вызовов одного коллеги за задачу
TOTAL_TIMEOUT = float(os.getenv("TEAM_TOTAL_TIMEOUT", "900"))
MATE_TIMEOUT = float(os.getenv("TEAM_MATE_TIMEOUT", "170"))
WAKE_TIMEOUT = float(os.getenv("TEAM_WAKE_TIMEOUT", "80"))
POST_LIMIT = 3800
MAX_FILES = 60
MAX_FILE_BYTES = 400_000
TEAM_KNOWLEDGE_LIMIT = 30

FILE_BLOCK_RE = re.compile(
    r"^###\s*FILE:\s*(?P<path>[^\n]+?)\s*\n```[^\n]*\n(?P<body>.*?)\n```",
    re.DOTALL | re.MULTILINE,
)
ASSIGN_RE = re.compile(
    r"^[ \t]*ЗАДАНИЕ[ \t]+(?P<role>forge|agent)[ \t]*:[ \t]*(?P<text>.+?)"
    r"(?=^[ \t]*ЗАДАНИЕ[ \t]+(?:forge|agent)[ \t]*:|\Z)",
    re.DOTALL | re.MULTILINE | re.IGNORECASE,
)
PLACEHOLDER_RE = re.compile(r"\[УКАЖИ[_A-ZА-Я0-9]*\]")
NEED_RE = re.compile(r"^Нужно от Матина:\s*(.+)$", re.MULTILINE | re.IGNORECASE)


class TeamError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass
class Mate:
    role: str
    name: str
    prefix: str
    url: str


@dataclass
class TeamRun:
    chat_id: int
    task: str
    user_id: int
    started: float = field(default_factory=time.time)
    cancelled: bool = False
    stage: str = "старт"
    calls: dict = field(default_factory=dict)
    awake: set = field(default_factory=set)
    transcript: list = field(default_factory=list)
    plan: str = ""
    files: dict = field(default_factory=dict)
    verdict: str = ""
    outcome: str = ""
    decisions: list = field(default_factory=list)
    journal_digest: str = ""

    def check(self) -> None:
        if self.cancelled:
            raise Cancelled()
        if time.time() - self.started > TOTAL_TIMEOUT:
            raise TeamError(f"Превышено общее время задачи ({int(TOTAL_TIMEOUT)} с).")


_active: dict[int, TeamRun] = {}
_active_tasks: dict[int, asyncio.Task] = {}


def active_run(chat_id: int) -> Optional[TeamRun]:
    return _active.get(chat_id)


def cancel_team_run(chat_id: int) -> bool:
    run = _active.get(chat_id)
    if not run:
        return False
    run.cancelled = True
    task = _active_tasks.get(chat_id)
    try:
        current = asyncio.current_task()
    except RuntimeError:
        current = None
    # If called from the run itself (e.g. an internal stop checkpoint), the
    # cancellation flag is enough. /stop runs in another update task and
    # cancels the in-flight HTTP/LLM await immediately.
    if task is not None and task is not current and not task.done():
        task.cancel()
    return True


def load_team_knowledge() -> list[dict]:
    """Read prior peer-exchange notes from the existing persistent knowledge base."""
    try:
        entries = knowledge.search_knowledge("team_exchange", limit=30)
    except Exception:  # noqa: BLE001 - knowledge retrieval must not block team work
        logger.exception("Could not load team exchange knowledge")
        return []
    return [
        {"role": str(item.get("source_title") or item.get("title") or "team")[:40],
         "text": str(item.get("summary") or item.get("explanation") or "")[:1200]}
        for item in entries
        if item.get("category") == "team_exchange" and (item.get("summary") or item.get("explanation"))
    ]


def save_team_knowledge(entries: list[dict]) -> None:
    """Store new peer notes in SQLite and sync the existing GitHub kb-data branch."""
    saved = 0
    for item in entries:
        role = str(item.get("role", "team"))[:40]
        note = str(item.get("text", "")).strip()[:1200]
        if not note:
            continue
        stamp = str(time.time_ns())
        knowledge.add_knowledge({
            "category": "team_exchange",
            "title": f"Team exchange {role} {stamp}",
            "summary": note,
            "explanation": f"Peer exchange contribution from {role}.",
            "source_url": f"team://exchange/{role}/{stamp}",
            "source_title": role,
            "status": "peer_exchange",
            "level": 2,
            "projects": "MATIN BRAIN CORE",
            "practical_idea": "Apply only after checking relevance to the current task.",
        })
        saved += 1
    if saved:
        try:
            if not kb_sync.push():
                logger.warning("Team knowledge saved locally; GitHub kb-data sync was not confirmed")
        except Exception:  # noqa: BLE001 - sync is best-effort, local DB remains authoritative
            logger.exception("Team knowledge GitHub sync failed")


def team_key() -> str:
    return os.getenv("TEAM_KEY", "").strip()


def configured_mates() -> list[Mate]:
    mates = [
        Mate(
            "forge",
            "Forge Cloud",
            "⚒️ Forge Cloud",
            os.getenv("TEAM_FORGE_URL", "https://matin-forge-cloud.onrender.com").rstrip("/"),
        )
    ]
    agent_url = os.getenv("TEAM_AGENT_URL", "").strip()
    if agent_url:
        mates.append(Mate("agent", "Matin Agent", "🤖 Matin Agent", agent_url.rstrip("/")))
    return mates


def allowed_for_team(user_id: int) -> bool:
    """Командой управляет только хозяин: ADMIN_ID или явный список ALLOWED_USERS."""
    ids = set()
    admin = os.getenv("TELEGRAM_ADMIN_ID") or os.getenv("ADMIN_ID") or ""
    if admin.strip().isdigit():
        ids.add(int(admin.strip()))
    for chunk in (os.getenv("ALLOWED_USERS") or "").split(","):
        if chunk.strip().isdigit():
            ids.add(int(chunk.strip()))
    return user_id in ids


def chat_allowed(chat_id: int, chat_type: str) -> bool:
    if chat_type == "private":
        return True
    group = (os.getenv("GROUP_CHAT_ID") or "").strip()
    return bool(group) and str(chat_id) == group


# ---------- разбор текста ----------

def parse_assignments(plan: str, roles: list[str]) -> dict[str, str]:
    found = {m.group("role").lower(): m.group("text").strip() for m in ASSIGN_RE.finditer(plan)}
    result = {r: found[r] for r in roles if r in found}
    if "forge" in roles and "forge" not in result:
        result["forge"] = plan.strip()
    return result


def is_against(text: str) -> bool:
    for line in (text or "").splitlines():
        if line.strip():
            return "ПРОТИВ" in line.upper()
    return False


def review_ok(text: str) -> bool:
    for line in (text or "").splitlines():
        if line.strip():
            up = line.upper()
            return "ПРОБЛЕМ" not in up and re.search(r"\bОК\b", up) is not None
    return False


CHAT_PREVIEW = 600


def _preview(text: str, limit: int = CHAT_PREVIEW) -> str:
    """Короткая версия для чата: участники задачи получают полный текст."""
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n… (сокращено для чата, полный текст у участников)"


def _safe_path(raw: str) -> Optional[str]:
    path = raw.strip().strip("`").replace("\\", "/")
    path = posixpath.normpath(path)
    if not path or path.startswith("/") or path.startswith("..") or "/../" in path or ":" in path:
        return None
    return path


def extract_files(text: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for m in FILE_BLOCK_RE.finditer(text or ""):
        path = _safe_path(m.group("path"))
        body = m.group("body")
        if path is None or len(body.encode("utf-8")) > MAX_FILE_BYTES:
            continue
        files[path] = body
        if len(files) >= MAX_FILES:
            break
    return files


def serialize_files(files: dict[str, str]) -> str:
    return "\n\n".join(f"### FILE: {p}\n```\n{b}\n```" for p, b in files.items())


def make_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, body in files.items():
            zf.writestr(path, body)
    return buf.getvalue()


# ---------- обмен с Telegram и коллегами ----------

def _chunks(text: str, size: int = POST_LIMIT) -> list[str]:
    text = text or ""
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


async def say(bot, chat_id: int, text: str, prefix: bool = True) -> None:
    body = f"🧠 Meta Agent:\n{text}" if prefix else text
    for chunk in _chunks(body):
        try:
            await bot.send_message(chat_id=chat_id, text=chunk)
        except Exception:  # noqa: BLE001 - сбой отправки не должен ронять задачу
            logger.exception("Не удалось отправить сообщение в чат %s", chat_id)


async def meta_llm(messages: list[dict], max_tokens: int = 1800, timeout: float = 60.0) -> str:
    return await asyncio.to_thread(call_llm, messages, 0.3, max_tokens, timeout)


def meta_system() -> str:
    return P.TEAM_COMMON + "\n" + P.META_ROLE


async def _wake(client: httpx.AsyncClient, run: TeamRun, mate: Mate) -> None:
    """Бесплатный Render засыпает: будим коллегу и ждём его /health."""
    if mate.role in run.awake:
        return
    deadline = time.time() + WAKE_TIMEOUT
    while time.time() < deadline:
        run.check()
        try:
            r = await client.get(f"{mate.url}/health", timeout=15.0)
            if r.status_code == 200:
                run.awake.add(mate.role)
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(4)
    raise TeamError(f"{mate.name} не отвечает (не проснулся за {int(WAKE_TIMEOUT)} с).")


async def ask_mate(client: httpx.AsyncClient, run: TeamRun, mate: Mate, payload: dict) -> str:
    run.check()
    run.calls[mate.role] = run.calls.get(mate.role, 0) + 1
    if run.calls[mate.role] > MAX_CALLS_PER_BOT:
        raise TeamError(f"{mate.name}: превышен лимит реплик ({MAX_CALLS_PER_BOT}).")
    await _wake(client, run, mate)
    task_text = run.task[:5500]
    if run.journal_digest:
        task_text += "\n\nИЗ ЖУРНАЛА КОМАНДЫ (прошлые задачи, для контекста):\n" + run.journal_digest
    payload = {**payload, "task": task_text, "transcript": run.transcript[-30:]}
    try:
        r = await client.post(
            f"{mate.url}/team/turn",
            json=payload,
            headers={"X-Team-Key": team_key()},
            timeout=MATE_TIMEOUT,
        )
    except httpx.HTTPError as e:
        raise TeamError(f"{mate.name}: сбой связи ({e.__class__.__name__}).") from e
    run.check()
    if r.status_code != 200:
        detail = ""
        try:
            detail = r.json().get("detail", "")
        except Exception:  # noqa: BLE001
            detail = r.text[:120]
        raise TeamError(f"{mate.name}: HTTP {r.status_code} {detail}".strip())
    text = (r.json().get("text") or "").strip()
    if not text:
        raise TeamError(f"{mate.name}: пустой ответ.")
    run.transcript.append(f"{mate.name}: {text[:700]}")
    return text


# ---------- основной сценарий ----------

async def _make_plan(run: TeamRun, workers: list[Mate], extra: str = "") -> str:
    names = ", ".join(m.role for m in workers)
    prompt = P.PLAN_INSTRUCTIONS.format(workers=names) + (("\n" + extra) if extra else "")
    return await meta_llm(
        [
            {"role": "system", "content": meta_system()},
            {
                "role": "user",
                "content": f"ЗАДАЧА МАТИНА:\n{run.task}\n\n"
                + (f"ЖУРНАЛ КОМАНДЫ (прошлые задачи и решения, учти если относится к делу):\n{run.journal_digest}\n\n" if run.journal_digest else "")
                + prompt,
            },
        ],
        max_tokens=1800,
    )


async def _agree_plan(bot, client, run: TeamRun, mates: list[Mate], plan: str) -> str:
    """Согласование плана: максимум MAX_PLAN_ROUNDS кругов, затем решает Meta."""
    for round_no in range(1, MAX_PLAN_ROUNDS + 1):
        run.stage = f"согласование плана (круг {round_no})"
        objections = []
        for mate in mates:
            try:
                reply = await ask_mate(
                    client, run, mate, {"kind": "review_plan", "plan": plan, "announce": True}
                )
            except TeamError as e:
                await say(bot, run.chat_id, f"⚠️ {e} Продолжаю без его оценки плана.")
                continue
            if is_against(reply):
                objections.append(f"{mate.name}: {reply}")
        if not objections:
            return plan
        joined = "\n\n".join(objections)
        if round_no == MAX_PLAN_ROUNDS:
            decision = await meta_llm(
                [
                    {"role": "system", "content": meta_system()},
                    {"role": "user", "content": P.DECIDE_INSTRUCTIONS.format(objections=joined)},
                ],
                max_tokens=600,
            )
            run.transcript.append(f"Meta: {decision[:500]}")
            run.decisions.append(decision)
            await say(bot, run.chat_id, decision)
            return plan
        run.check()
        plan = await _make_plan(
            run,
            mates,
            extra=P.REVISE_INSTRUCTIONS.format(objections=joined) + f"\n\nПРЕДЫДУЩИЙ ПЛАН:\n{plan}",
        )
        run.transcript.append(f"Meta: {plan[:500]}")
        await say(bot, run.chat_id, "Учёл возражения.\n\n" + _preview(plan))
    return plan


async def _review(bot, client, run: TeamRun, mates: list[Mate], files: dict[str, str]) -> str:
    run.stage = "ревью"
    artifact = serialize_files(files)
    reviewer = next((m for m in mates if m.role == "agent"), None)
    if reviewer is not None:
        try:
            return await ask_mate(
                client, run, reviewer, {"kind": "review_result", "artifact": artifact}
            )
        except TeamError as e:
            await say(bot, run.chat_id, f"⚠️ {e} Ревью делаю сам.")
    text = await meta_llm(
        [
            {"role": "system", "content": meta_system()},
            {
                "role": "user",
                "content": f"ЗАДАЧА МАТИНА:\n{run.task}\n\nРЕЗУЛЬТАТ:\n{artifact[:24000]}\n\n"
                + P.REVIEW_INSTRUCTIONS,
            },
        ],
        max_tokens=900,
        timeout=60.0,
    )
    await say(bot, run.chat_id, _preview(text))
    return text


async def run_team_task(bot, chat_id: int, task: str, user_id: int = 0) -> None:
    if chat_id in _active:
        await say(bot, chat_id, "Уже работаю над задачей. Дождись итога или напиши /stop.")
        return
    if not team_key():
        await say(bot, chat_id, "Командный режим выключен: не задан TEAM_KEY.")
        return

    run = TeamRun(chat_id=chat_id, task=task.strip(), user_id=user_id)
    _active[chat_id] = run
    current_task = asyncio.current_task()
    if current_task is not None:
        _active_tasks[chat_id] = current_task
    mates = configured_mates()
    try:
        async with httpx.AsyncClient() as client:
            names = ", ".join(["Meta Agent"] + [m.name for m in mates])
            await say(bot, chat_id, f"Принял задачу. В команде: {names}. Начинаю с плана.")
            run.transcript.append(f"Матин: {run.task[:700]}")
            run.journal_digest = await asyncio.to_thread(team_journal.digest)

            run.stage = "план"
            plan = await _make_plan(run, mates)
            run.transcript.append(f"Meta: {plan[:500]}")
            await say(bot, chat_id, _preview(plan))
            run.check()

            plan = await _agree_plan(bot, client, run, mates, plan)
            run.plan = plan

            # Two bounded rounds create an actual cross-review: in round two,
            # each agent has already received the other agent's first insights.
            run.stage = "\u043e\u0431\u043c\u0435\u043d \u043e\u043f\u044b\u0442\u043e\u043c"
            learned = load_team_knowledge()
            new_learnings: list[dict] = []
            for exchange_round in range(1, 3):
                for mate in mates:
                    try:
                        insight = await ask_mate(
                            client, run, mate,
                            {"kind": "knowledge_exchange", "plan": plan,
                             "assignment": f"\u041a\u0440\u0443\u0433 \u043e\u0431\u043c\u0435\u043d\u0430 \u043e\u043f\u044b\u0442\u043e\u043c {exchange_round}/2. \u0418\u0437\u0443\u0447\u0438 transcript \u0438 \u0434\u043e\u043f\u043e\u043b\u043d\u0438 \u0437\u043d\u0430\u043d\u0438\u044f \u043a\u043e\u043b\u043b\u0435\u0433.",},
                        )
                    except TeamError as e:
                        await say(bot, chat_id, f"\u26a0\ufe0f \u041e\u0431\u043c\u0435\u043d \u043e\u043f\u044b\u0442\u043e\u043c: {e}")
                        continue
                    marker = "[\u0417\u041d\u0410\u041d\u0418\u0415 \u0414\u041b\u042f \u041a\u041e\u041c\u0410\u041d\u0414\u042b]"
                    note = insight.split(marker, 1)[-1].strip() if marker in insight else insight.strip()
                    if note:
                        entry = {"role": mate.name, "text": note[:1200]}
                        learned.append(entry)
                        learned = learned[-TEAM_KNOWLEDGE_LIMIT:]
                        new_learnings.append(entry)
            if new_learnings:
                save_team_knowledge(new_learnings)
            assignments = parse_assignments(plan, [m.role for m in mates])

            files: dict[str, str] = {}
            plain_results: list[str] = []
            for mate in mates:
                if mate.role not in assignments:
                    continue
                run.stage = f"работа: {mate.name}"
                try:
                    out = await ask_mate(
                        client,
                        run,
                        mate,
                        {"kind": "execute", "plan": plan, "assignment": assignments[mate.role]},
                    )
                except TeamError as e:
                    await say(bot, chat_id, f"⚠️ {e}")
                    continue
                got = extract_files(out)
                if got:
                    files.update(got)
                else:
                    plain_results.append(f"{mate.name}:\n{out}")

            if not files and not plain_results:
                run.outcome = team_journal.OUTCOME_EMPTY
                await say(bot, chat_id, "[ИТОГ] Работа не выполнена: исполнители не ответили. Попробуй позже.")
                return

            verdict = "ревью не проводилось (нет файлов)"
            if files:
                review = await _review(bot, client, run, mates, files)
                verdict = "ревью: ок" if review_ok(review) else "ревью: есть замечания"
                forge = next((m for m in mates if m.role == "forge"), None)
                while not review_ok(review) and forge is not None:
                    run.stage = "правки по ревью"
                    try:
                        out = await ask_mate(
                            client,
                            run,
                            forge,
                            {
                                "kind": "fix",
                                "plan": plan,
                                "artifact": serialize_files(files),
                                "assignment": f"ЗАМЕЧАНИЯ РЕВЬЮЕРА:\n{review}",
                            },
                        )
                    except TeamError as e:
                        await say(bot, chat_id, f"⚠️ {e} Отдаю как есть.")
                        break
                    files.update(extract_files(out))
                    review = await _review(bot, client, run, mates, files)
                    verdict = "ревью после правок: ок" if review_ok(review) else "после правок остались замечания"

            run.files = files
            run.verdict = verdict
            run.outcome = team_journal.OUTCOME_DONE
            await _deliver(bot, run, plan, files, plain_results, verdict)
    except asyncio.CancelledError:
        run.cancelled = True
        run.outcome = team_journal.OUTCOME_STOPPED
        try:
            await say(bot, chat_id, "🛑 Остановлено по команде.")
        except Exception:
            logger.exception("Не удалось отправить уведомление об остановке.")
    except Cancelled:
        run.outcome = team_journal.OUTCOME_STOPPED
        await say(bot, chat_id, "🛑 Остановлено по команде.")
    except TeamError as e:
        run.outcome = team_journal.OUTCOME_FAILED
        await say(bot, chat_id, f"🛑 Задача прервана: {e}")
    except Exception as e:  # noqa: BLE001
        run.outcome = team_journal.OUTCOME_FAILED
        logger.exception("Сбой командной задачи")
        await say(bot, chat_id, f"🛑 Внутренняя ошибка: {e.__class__.__name__}: {str(e)[:200]}")
    finally:
        await _write_journal(run)
        _active.pop(chat_id, None)
        if _active_tasks.get(chat_id) is current_task:
            _active_tasks.pop(chat_id, None)


async def _deliver(bot, run: TeamRun, plan: str, files: dict, plain: list, verdict: str) -> None:
    run.stage = "итог"
    placeholders = sorted({ph for body in files.values() for ph in PLACEHOLDER_RE.findall(body)})
    need = NEED_RE.search(plan)
    need_text = need.group(1).strip() if need else None
    messages = [item[:1200] for item in plain if item.strip()]

    summary: dict = {
        "task": run.task,
        "verdict": verdict,
        "files": list(files.keys()),
    }
    if placeholders:
        summary["placeholders"] = placeholders
    if need_text:
        summary["need"] = need_text
    await say(bot, run.chat_id, json.dumps(summary, ensure_ascii=False, indent=2), prefix=False)

    if files:
        bundle = {
            "task": run.task,
            "plan": plan,
            "verdict": verdict,
            "files": files,
            "placeholders": placeholders,
            "need": need_text,
            "messages": messages,
        }
        try:
            await bot.send_document(
                chat_id=run.chat_id,
                document=io.BytesIO(make_zip(files)),
                filename="project.zip",
                caption="Проект целиком",
            )
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось отправить zip")
            await say(bot, run.chat_id, "⚠️ Не удалось отправить zip с файлами.")
        try:
            await bot.send_document(
                chat_id=run.chat_id,
                document=io.BytesIO(json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")),
                filename="project.json",
                caption="Проект в формате JSON",
            )
        except Exception:
            logger.exception("Не удалось отправить project.json")
            await say(bot, run.chat_id, "⚠️ Не удалось отправить project.json.")


async def _write_journal(run: TeamRun) -> None:
    """Записать итог задачи в журнал. Любой сбой журнала не должен влиять на ответ команды."""
    if not run.outcome:
        return
    try:
        team_journal.record_run(run, run.outcome)
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось записать журнал")
        return
    try:
        await asyncio.shield(asyncio.to_thread(team_journal.push_journal))
    except BaseException:  # noqa: BLE001 - в т.ч. повторная отмена: локальная запись уже сделана
        logger.warning("Отправка журнала в GitHub прервана; запись сохранена локально")
