"""Persist the knowledge base outside Render's ephemeral disk via a kb-data branch."""

import json
import logging
import os

from core import knowledge

logger = logging.getLogger("MATIN.META.KB_SYNC")

KB_BRANCH = os.getenv("MATIN_KB_BRANCH", "kb-data")
KB_PATH = "knowledge.json"
DEFAULT_REPO = "MATIN0893/matin_meta_agent"


def _git_repo():
    from github import Github

    token = os.getenv("GITHUB_TOKEN", "")
    if not token:
        raise RuntimeError("GITHUB_TOKEN не задан")
    return Github(token).get_repo(os.getenv("MATIN_KB_REPO", DEFAULT_REPO))


def export_payload() -> dict:
    entries = knowledge.list_knowledge(limit=2000)
    practices = knowledge.list_practice(limit=2000)
    return {
        "version": 1,
        "knowledge": [
            {k: e[k] for k in (
                "created_at", "category", "title", "summary", "explanation",
                "source_url", "source_title", "version", "status", "level",
                "projects", "next_steps", "practical_idea",
            )}
            for e in entries
        ],
        "practice": [{"task": p["task"], "status": p["status"], "created_at": p["created_at"]} for p in practices],
    }


def import_payload(payload: dict) -> int:
    imported = 0
    for entry in payload.get("knowledge", []):
        before = knowledge.stats()["knowledge"]
        knowledge.add_knowledge(entry)
        if knowledge.stats()["knowledge"] > before:
            imported += 1
    known_tasks = {p["task"] for p in knowledge.list_practice(limit=2000)}
    for practice in payload.get("practice", []):
        task = (practice.get("task") or "").strip()
        if task and task not in known_tasks:
            knowledge.add_practice(None, task)
            known_tasks.add(task)
    return imported


def _ensure_branch(repo) -> None:
    try:
        repo.get_branch(KB_BRANCH)
        return
    except Exception:
        base = repo.get_branch(repo.default_branch)
        repo.create_git_ref(ref=f"refs/heads/{KB_BRANCH}", sha=base.commit.sha)


def push(repo=None) -> bool:
    repo = repo or _git_repo()
    try:
        _ensure_branch(repo)
    except Exception as e:  # noqa: BLE001 - sync failures are logged, never fatal
        logger.warning("Не удалось создать ветку %s: %s", KB_BRANCH, e)
        return False
    payload = json.dumps(export_payload(), ensure_ascii=False, indent=1)
    try:
        current = repo.get_contents(KB_PATH, ref=KB_BRANCH)
        repo.update_file(KB_PATH, "chore(kb): sync knowledge base", payload, current.sha, branch=KB_BRANCH)
        return True
    except Exception as e:  # noqa: BLE001 - file may not exist yet
        logger.info("Создаю файл базы знаний: %s", e)
    try:
        repo.create_file(KB_PATH, "chore(kb): init knowledge base", payload, branch=KB_BRANCH)
        return True
    except Exception as e:  # noqa: BLE001 - sync is best-effort
        logger.warning("Не удалось сохранить базу знаний: %s", e)
        return False


def pull(repo=None) -> int:
    repo = repo or _git_repo()
    try:
        current = repo.get_contents(KB_PATH, ref=KB_BRANCH)
    except Exception:
        return 0
    try:
        payload = json.loads(current.decoded_content.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, AttributeError) as e:
        logger.warning("Повреждённый файл базы знаний: %s", e)
        return 0
    return import_payload(payload)
