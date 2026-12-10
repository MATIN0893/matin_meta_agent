import logging
import os
import re
import subprocess
import tempfile
import time

from core.security import security_guard

logger = logging.getLogger("MATIN.WORKSPACE")

ENV_ALLOW = {
    "PATH", "HOME", "LANG", "LC_ALL", "PYTHONPATH", "PYTHONIOENCODING",
    "TERM", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "WINDIR", "COMSPEC",
    "PATHEXT", "USER", "SHELL", "PWD",
}
ENV_PREFIX_ALLOW = ("LC_", "PYTHON", "PIP_", "SSL_", "REQUESTS_CA", "GIT_")
SECRET_ENV_MARKERS = ("TOKEN", "KEY", "SECRET", "PASSWORD", "CREDENTIAL", "WEBHOOK")

EXTRA_DENY = [
    r"\bsudo\b",
    r"\bsu\s+-",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bkillall\b",
    r"\bchmod\s+(-R\s+)?777\s+/",
    r">\s*/etc/",
    r"\|\s*(?:ba|z|k)?sh\b",
    r"\bgit\s+push\s+.*--force\b",
    r"\brm\s+-[rf]{1,4}\b",
    r"\brm\s+(-[^\s]+\s+)*/(?:\s|$)",
    r"/proc/\d+/environ",
    r"/etc/(?:passwd|shadow)\b",
    r"\b(?:cat|less|head|tail|strings|grep)\b[^\n]*\.ssh\b",
    r"\b(?:cat|less|head|tail|strings|grep)\b[^\n]*id_rsa\b",
    r"\b(?:cat|less|head|tail|strings)\b[^\n]*\.env(?:\s|$)",
    r"\bprintenv\b",
]

OUTPUT_LIMIT = 4000


def workspace_root() -> str:
    return os.getenv("MATIN_WORKSPACE_DIR") or os.path.join(tempfile.gettempdir(), "matin-workspace")


def truncate_output(text: str, limit: int = OUTPUT_LIMIT) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [обрезано {len(text) - limit} символов] ...\n{text[-half:]}"


class CodingWorkspace:
    """Рабочая директория задачи: терминал (subprocess), файлы и git."""

    def __init__(self, name: str, repo: str = "", branch: str = "main", token: str = "", root: str | None = None):
        safe_name = re.sub(r"[^a-zA-Z0-9_.-]+", "-", (name or "task").strip())[:40] or "task"
        self.root = os.path.abspath(root or workspace_root())
        self.path = os.path.join(self.root, safe_name)
        self.repo = (repo or "").strip().strip("/")
        branch_clean = re.sub(r"[^A-Za-z0-9._/-]", "", (branch or "").strip()) or "main"
        self.branch = branch_clean[:120]
        self.token = token or ""
        self.last_clone_error = ""

    # --- paths ---
    def ensure(self) -> str:
        os.makedirs(self.path, exist_ok=True)
        return self.path

    def resolve(self, rel: str) -> str:
        rel = (rel or "").replace("\\", "/").lstrip("/")
        full = os.path.abspath(os.path.join(self.path, rel))
        base = os.path.abspath(self.path)
        if full != base and not full.startswith(base + os.sep):
            raise ValueError(f"Путь вне рабочей директории: {rel}")
        return full

    def exists(self, rel: str = "") -> bool:
        try:
            return os.path.exists(self.resolve(rel))
        except ValueError:
            return False

    # --- env / safety ---
    def _env(self) -> dict:
        env = {}
        for key, value in os.environ.items():
            upper = key.upper()
            if any(marker in upper for marker in SECRET_ENV_MARKERS):
                continue
            if upper in ENV_ALLOW or upper.startswith(ENV_PREFIX_ALLOW):
                env[key] = value
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["PYTHONIOENCODING"] = "utf-8"
        env["MATIN_WORKSPACE"] = "1"
        return env

    def redact(self, text: str) -> str:
        if not text:
            return text
        if self.token:
            text = text.replace(self.token, "[REDACTED_GITHUB_TOKEN]")
        return security_guard.sanitize_secrets(text)

    def check_command(self, cmd: str, trusted: bool = False) -> str:
        if not cmd or not cmd.strip():
            return "Пустая команда."
        if not trusted and self.token and self.token in cmd:
            return "Команда содержит секретный токен — запрещено."
        dangerous, reason = security_guard.is_dangerous_command(cmd)
        if dangerous:
            return reason
        for pattern in EXTRA_DENY:
            if re.search(pattern, cmd, re.IGNORECASE):
                return f"Запрещённая команда (паттерн: {pattern})"
        return ""

    # --- terminal ---
    def run(self, cmd: str, timeout: int = 120, cwd: str = "", trusted: bool = False) -> dict:
        started = time.time()
        blocked = self.check_command(cmd, trusted=trusted)
        if blocked:
            return {"ok": False, "exit_code": -1, "output": f"[BLOCKED] {blocked}", "duration": 0.0}
        try:
            workdir = self.resolve(cwd) if cwd else self.ensure()
        except ValueError as e:
            return {"ok": False, "exit_code": -1, "output": f"[ERROR] {e}", "duration": 0.0}
        if not os.path.isdir(workdir):
            return {"ok": False, "exit_code": -1, "output": f"[ERROR] Нет директории: {cwd}", "duration": 0.0}

        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                check=False,
                cwd=workdir,
                env=self._env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=timeout,
            )
            output = self.redact(truncate_output(proc.stdout or ""))
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "output": output,
                "duration": round(time.time() - started, 2),
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "exit_code": -1,
                "output": f"[TIMEOUT] Команда не завершилась за {timeout}с: {cmd}",
                "duration": round(time.time() - started, 2),
            }
        except Exception as e:
            return {"ok": False, "exit_code": -1, "output": f"[ERROR] {e}", "duration": round(time.time() - started, 2)}

    # --- files ---
    def read(self, rel: str, max_chars: int = 20000) -> str:
        try:
            full = self.resolve(rel)
        except ValueError as e:
            return f"[ERROR] {e}"
        if not os.path.isfile(full):
            return f"[ERROR] Файл не найден: {rel}"
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                data = f.read(max_chars + 1)
        except Exception as e:
            return f"[ERROR] {e}"
        if len(data) > max_chars:
            data = data[:max_chars] + f"\n... [обрезано, всего > {max_chars} символов]"
        return data

    def write(self, rel: str, content: str) -> str:
        try:
            full = self.resolve(rel)
        except ValueError as e:
            return f"[ERROR] {e}"
        if not content:
            return "[ERROR] Пустое содержимое файла."
        os.makedirs(os.path.dirname(full) or self.path, exist_ok=True)
        try:
            with open(full, "w", encoding="utf-8", newline="\n") as f:
                f.write(content)
        except Exception as e:
            return f"[ERROR] {e}"
        return f"Записано {len(content)} символов в {rel}"

    def edit(self, rel: str, find: str, replace: str) -> str:
        try:
            full = self.resolve(rel)
        except ValueError as e:
            return f"[ERROR] {e}"
        if not os.path.isfile(full):
            return f"[ERROR] Файл не найден: {rel}"
        if not find:
            return "[ERROR] Пустая строка поиска для edit."
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                data = f.read()
        except Exception as e:
            return f"[ERROR] {e}"
        count = data.count(find)
        if count == 0:
            return f"[ERROR] Строка не найдена в {rel}. Прочитай файл (read) и повтори edit."
        if count > 1:
            return (
                f"[ERROR] В {rel} найдено {count} вхождений. "
                "Добавь больше контекста в find, чтобы замена была однозначной."
            )
        try:
            with open(full, "w", encoding="utf-8", newline="\n") as f:
                f.write(data.replace(find, replace, 1))
        except Exception as e:
            return f"[ERROR] {e}"
        return f"Заменено 1 вхождение в {rel}"

    def grep(self, pattern: str, rel: str = ".", limit: int = 40) -> list:
        if not pattern:
            return []
        try:
            base = self.resolve(rel)
        except ValueError:
            return []
        try:
            rx = re.compile(pattern)
        except re.error:
            rx = re.compile(re.escape(pattern))
        skip = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache", ".ruff_cache"}
        matches = []
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in sorted(files):
                full = os.path.join(root, name)
                try:
                    if os.path.getsize(full) > 300_000:
                        continue
                    with open(full, "r", encoding="utf-8", errors="replace") as f:
                        for number, line in enumerate(f, 1):
                            if rx.search(line):
                                rel_path = os.path.relpath(full, self.path).replace("\\", "/")
                                matches.append(f"{rel_path}:{number}: {line.strip()[:180]}")
                                if len(matches) >= limit:
                                    matches.append(f"... [обрезано на {limit}]")
                                    return matches
                except (OSError, UnicodeError):
                    continue
        return matches

    def diff(self, max_chars: int = 3000) -> str:
        parts = []
        status = self.git_status().strip()
        if status:
            parts.append(status)
        res = self.git(["diff", "--stat"])
        if res["ok"] and res["output"].strip():
            parts.append(res["output"].strip())
        res = self.git(["diff"])
        if res["ok"] and res["output"].strip():
            parts.append(res["output"].strip())
        return truncate_output("\n".join(parts), max_chars) if parts else "(нет изменений)"

    def list_dir(self, rel: str = ".", limit: int = 200) -> list:
        try:
            full = self.resolve(rel)
        except ValueError:
            return []
        if not os.path.isdir(full):
            return []
        items = []
        for name in sorted(os.listdir(full)):
            items.append(f"{name}/" if os.path.isdir(os.path.join(full, name)) else name)
            if len(items) >= limit:
                items.append(f"... [обрезано на {limit}]")
                break
        return items

    def tree(self, limit: int = 200) -> list:
        skip = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache", ".ruff_cache"}
        result = []
        for root, dirs, files in os.walk(self.path):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in sorted(files):
                rel = os.path.relpath(os.path.join(root, name), self.path).replace("\\", "/")
                result.append(rel)
                if len(result) >= limit:
                    result.append(f"... [обрезано на {limit}]")
                    return result
        return sorted(result)

    # --- git ---
    def has_git(self) -> bool:
        return os.path.isdir(os.path.join(self.path, ".git"))

    def git(self, args: list, timeout: int = 120) -> dict:
        cmd = "git " + " ".join(args)
        return self.run(cmd, timeout=timeout)

    def remote_url(self) -> str:
        if not self.repo:
            return ""
        if self.token:
            return f"https://x-access-token:{self.token}@github.com/{self.repo}.git"
        return f"https://github.com/{self.repo}.git"

    def create_local_repo(self) -> str:
        self.ensure()
        if not self.has_git():
            res = self.git(["init"])
            if not res["ok"]:
                return res["output"]
        self.git(["checkout", "-B", self.branch])
        self.git(["config", "user.name", "MATIN Agent"])
        self.git(["config", "user.email", "matin-agent@users.noreply.github.com"])
        return "git init ok"

    def create_branch(self, name: str) -> dict:
        clean = re.sub(r"[^A-Za-z0-9._/-]", "-", (name or "").strip())[:120]
        if not clean:
            return {"ok": False, "output": "Пустое имя ветки.", "exit_code": -1}
        res = self.git(["checkout", "-B", clean])
        if res["ok"]:
            self.branch = clean
        return res

    def clone(self, depth: int = 1) -> bool:
        self.last_clone_error = ""
        if not self.repo:
            self.last_clone_error = "Не указан репозиторий."
            return False
        self.ensure()
        if self.has_git():
            return True
        url = self.remote_url()
        res = self.run(f'git clone --depth {int(depth)} --branch "{self.branch}" "{url}" .', timeout=180, trusted=True)
        if not res["ok"]:
            res = self.run(f'git clone --depth {int(depth)} "{url}" .', timeout=180, trusted=True)
        if res["ok"]:
            self.git(["config", "user.name", "MATIN Agent"])
            self.git(["config", "user.email", "matin-agent@users.noreply.github.com"])
            current = self.git(["rev-parse", "--abbrev-ref", "HEAD"])
            if current["ok"]:
                actual = current["output"].strip()
                if actual and actual != "HEAD":
                    self.branch = actual
            return True
        self.last_clone_error = res["output"]
        return False

    def git_status(self) -> str:
        res = self.git(["status", "--porcelain"])
        return res["output"] if res["ok"] else ""

    def has_changes(self) -> bool:
        return bool(self.git_status().strip())

    def changed_files(self) -> list:
        return [line[3:].strip() for line in self.git_status().splitlines() if line.strip()]

    def commit_all(self, message: str) -> dict:
        started = time.time()
        self.git(["add", "-A"])
        try:
            proc = subprocess.run(
                [
                    "git",
                    "-c", "user.name=MATIN Agent",
                    "-c", "user.email=matin-agent@users.noreply.github.com",
                    "commit", "-m", (message or "update")[:200],
                ],
                shell=False,
                check=False,
                cwd=self.ensure(),
                env=self._env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=60,
            )
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "output": self.redact(truncate_output(proc.stdout or "")),
                "duration": round(time.time() - started, 2),
            }
        except Exception as e:
            return {"ok": False, "exit_code": -1, "output": f"[ERROR] {e}", "duration": round(time.time() - started, 2)}

    def push(self) -> dict:
        if not self.repo or not self.token:
            return {"ok": False, "output": "Пуш невозможен: нет repo или GITHUB_TOKEN."}
        res = self.run(f'git push -u origin HEAD:"{self.branch}"', timeout=180)
        return res

    def set_remote(self) -> str:
        if not self.repo:
            return "[ERROR] Не указан репозиторий."
        self.git(["remote", "remove", "origin"])
        res = self.run(f'git remote add origin "{self.remote_url()}"', trusted=True)
        return res["output"] or "origin установлен"

    def last_commit(self) -> str:
        res = self.git(["rev-parse", "--short", "HEAD"])
        return res["output"].strip() if res["ok"] else ""
