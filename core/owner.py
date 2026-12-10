"""Owner authorization and destination helpers (code-level, not prompt-level)."""

import os

DEFAULT_OWNER_USERNAME = "MATIN_0893"


def _parse_ids(*names: str) -> list[int]:
    ids: list[int] = []
    for name in names:
        for chunk in (os.getenv(name) or "").split(","):
            chunk = chunk.strip()
            if chunk.lstrip("-").isdigit():
                value = int(chunk)
                if value not in ids:
                    ids.append(value)
    return ids


def allowed_ids() -> set[int]:
    return set(_parse_ids("MATIN_ALLOWED_USER_IDS", "ALLOWED_USER_IDS"))


def owner_ids() -> set[int]:
    explicit = _parse_ids("MATIN_OWNER_ID", "OWNER_ID")
    return set(explicit) if explicit else allowed_ids()


def owner_username() -> str:
    return (os.getenv("MATIN_OWNER_USERNAME", DEFAULT_OWNER_USERNAME) or "").lstrip("@").lower()


def is_owner(user_id: int | None, username: str | None = None) -> bool:
    if user_id is not None and int(user_id) in owner_ids():
        return True
    expected = owner_username()
    return bool(expected and username and username.lstrip("@").lower() == expected)


def is_allowed(user_id: int | None) -> bool:
    ids = allowed_ids() | owner_ids()
    return user_id is not None and int(user_id) in ids


def owner_chat_id() -> int | None:
    explicit = _parse_ids("MATIN_OWNER_ID", "OWNER_ID")
    if explicit:
        return explicit[0]
    ids = _parse_ids("MATIN_ALLOWED_USER_IDS", "ALLOWED_USER_IDS")
    return ids[0] if ids else None
