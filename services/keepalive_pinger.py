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


def ping_targets(targets: "list | None" = None, timeout: float = 65.0) -> dict:
    results = {}
    for url in targets if targets is not None else get_targets():
        try:
            resp = requests.get(
                url,
                timeout=timeout,
                headers={"User-Agent": "MATIN-Keepalive/1.0"},
            )
            results[url] = resp.status_code
        except Exception as e:
            results[url] = f"error: {e}"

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
