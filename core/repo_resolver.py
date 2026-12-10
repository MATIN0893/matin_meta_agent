import json
import logging
import re
import time

logger = logging.getLogger("MATIN.REPO_RESOLVER")

REPO_REF_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:\.git)?(?:/(?:issues|pull)/(\d+))?", re.IGNORECASE)
SLUG_RE = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b")

_CACHE = {"at": 0.0, "repos": []}
CACHE_SECONDS = 300


def _load_repos() -> list:
    now = time.time()
    if _CACHE["repos"] and now - _CACHE["at"] < CACHE_SECONDS:
        return _CACHE["repos"]
    try:
        from services.github_service import get_github_client

        user = get_github_client().get_user()
        repos = []
        for repo in user.get_repos(sort="pushed", direction="desc"):
            repos.append(
                {
                    "full_name": repo.full_name,
                    "name": repo.name,
                    "description": repo.description or "",
                    "language": repo.language or "",
                    "default_branch": repo.default_branch or "main",
                }
            )
        _CACHE.update({"at": now, "repos": repos})
        return repos
    except Exception as e:
        logger.warning(f"[REPO] list failed: {e}")
        return _CACHE["repos"]


def _issue_context(repo: str, number: int) -> str:
    try:
        from services.github_service import get_github_client

        issue = get_github_client().get_repo(repo).get_issue(int(number))
        body = (issue.body or "")[:2500]
        labels = ", ".join(label.name for label in issue.labels)
        return (
            f"GitHub issue #{number}: {issue.title}\n"
            f"Метки: {labels or '—'}\n"
            f"Описание:\n{body}"
        )
    except Exception as e:
        logger.warning(f"[REPO] issue {repo}#{number}: {e}")
        return f"GitHub issue #{number} (не удалось прочитать: {e})"


def _match_by_text(text: str, repos: list) -> dict:
    lowered = text.lower()
    best = None
    best_length = 0
    for repo in repos:
        for token in (repo["name"].lower(), repo["full_name"].lower()):
            if len(token) >= 3 and token in lowered and len(token) > best_length:
                best = repo
                best_length = len(token)
    return best or {}


def _choose_with_llm(text: str, repos: list) -> str:
    if not repos:
        return "new"
    from core.llm_client import call_llm

    catalog = "\n".join(
        f"- {r['full_name']} ({r['language'] or '?'}): {(r['description'] or '')[:120]}"
        for r in repos[:30]
    )
    prompt = (
        "Выбери один GitHub-репозиторий, с которым нужно выполнить задачу. "
        "Если подходящего нет, верни new.\n"
        f"ЗАДАЧА: {text[:1200]}\n"
        f"РЕПОЗИТОРИИ:\n{catalog}\n\n"
        'Ответ строго JSON: {"repo": "owner/name" или "new"}'
    )
    raw = call_llm(
        [
            {"role": "system", "content": "Ты выбираешь репозиторий. Отвечай только JSON."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.0,
        max_tokens=200,
        timeout=30,
    )
    match = re.search(r"\{.*?\}", raw or "", re.DOTALL)
    if not match:
        return "new"
    try:
        value = str(json.loads(match.group(0)).get("repo", "")).strip()
    except Exception:
        return "new"
    if value.lower() == "new":
        return "new"
    for repo in repos:
        if repo["full_name"].lower() == value.lower():
            return repo["full_name"]
    return "new"


def resolve_repo(task_text: str, allow_llm: bool = True) -> dict:
    """Выбирает репозиторий для задачи. Никогда не бросает исключений."""
    text = task_text or ""
    repos = _load_repos()
    by_name = {r["full_name"].lower(): r for r in repos}

    url = REPO_REF_RE.search(text)
    if url:
        full_name = url.group(1)
        repo = by_name.get(full_name.lower(), {"full_name": full_name, "default_branch": "main"})
        result = {
            "repo": repo["full_name"],
            "base_branch": repo.get("default_branch", "main"),
            "context": "",
            "source": "url",
        }
        if url.group(2):
            result["context"] = _issue_context(result["repo"], int(url.group(2)))
            result["issue"] = int(url.group(2))
        return result

    slug = SLUG_RE.search(text)
    if slug:
        candidate = slug.group(1)
        repo = by_name.get(candidate.lower())
        if repo:
            return {
                "repo": repo["full_name"],
                "base_branch": repo["default_branch"],
                "context": "",
                "source": "explicit",
            }

    matched = _match_by_text(text, repos)
    if matched:
        return {
            "repo": matched["full_name"],
            "base_branch": matched["default_branch"],
            "context": "",
            "source": "match",
        }

    if allow_llm:
        chosen = _choose_with_llm(text, repos)
        if chosen != "new" and chosen.lower() in by_name:
            repo = by_name[chosen.lower()]
            return {
                "repo": repo["full_name"],
                "base_branch": repo["default_branch"],
                "context": "",
                "source": "llm",
            }

    return {"repo": "", "base_branch": "main", "context": "", "source": "new"}
