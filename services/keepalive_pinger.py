import logging
import os
import threading
import time

import requests

logger = logging.getLogger("MATIN.KEEPALIVE")

DEFAULT_TARGETS = (
    "https://matin-meta-agent.onrender.com/health,"
    "https://matin-forge-cloud.onrender.com/health"
)
DEFAULT_INTERVAL = 300
MAX_ATTEMPTS = 3
RETRY_DELAY = 15.0
RETRY_STATUSES = {429}


def _default_targets() -> str:
    own = (os.getenv("RENDER_EXTERNAL_URL") or "https://matin-meta-agent.onrender.com").rstrip("/")
    return f"{own}/health,https://matin-forge-cloud.onrender.com/health"

STATS = {
    "is_alive": False,
    "last_run": 0.0,
    "total_runs": 0,
    "last_results": {},
}


def get_targets() -> list:
    raw = os.getenv("MATIN_KEEPALIVE_TARGETS") or _default_targets()
    targets = []
    for item in raw.split(","):
        url = item.strip()
        if url and url not in targets:
            targets.append(url)
    return targets


def get_interval() -> int:
    try:
        value = int(os.getenv("MATIN_KEEPALIVE_INTERVAL", str(DEFAULT_INTERVAL)))
    except ValueError:
        return DEFAULT_INTERVAL
    return max(60, value)


def is_enabled() -> bool:
    return os.getenv("MATIN_KEEPALIVE_ENABLED", "1").lower() not in {"0", "false", "no"}


def _ping_one(url: str, timeout: float) -> "int | str":
    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = requests.get(
                url,
                timeout=timeout,
                headers={"User-Agent": "MATIN-Keepalive/1.0"},
            )
            last = resp.status_code
            if resp.status_code < 400 or (400 <= resp.status_code < 500 and resp.status_code not in RETRY_STATUSES):
                return last
        except Exception as e:
            last = f"error: {e}"
        if attempt < MAX_ATTEMPTS:
            logger.info(f"[KEEPALIVE] {url} -> {last}, повтор {attempt + 1}/{MAX_ATTEMPTS} через {RETRY_DELAY:.0f}с")
            time.sleep(RETRY_DELAY)
    return last


def ping_targets(targets: "list | None" = None, timeout: float = 65.0) -> dict:
    results = {}
    for url in targets if targets is not None else get_targets():
        results[url] = _ping_one(url, timeout)

    STATS["last_run"] = time.time()
    STATS["total_runs"] += 1
    STATS["last_results"] = results
    logger.info(f"[KEEPALIVE] Пинг #{STATS['total_runs']}: {results}")
    return results


def run_keepalive_loop(interval: "int | None" = None):
    STATS["is_alive"] = True
    wait = interval or get_interval()
    logger.info(f"[KEEPALIVE] Автопинг каждые {wait} сек: {get_targets()}")
    while True:
        try:
            ping_targets()
        except Exception as e:
            logger.warning(f"[KEEPALIVE] Сбой цикла пинга: {e}")
        time.sleep(wait)


def start_keepalive():
    if not is_enabled():
        logger.info("[KEEPALIVE] Отключён через MATIN_KEEPALIVE_ENABLED.")
        return None
    thread = threading.Thread(target=run_keepalive_loop, daemon=True, name="Keepalive-Pinger")
    thread.start()
    return thread
