"""Общая настройка тестов: изолируем состояние в временном каталоге.

Тесты импортируют синглтоны task_engine/memory/agent_registry на этапе
сбора, поэтому пути к их JSON-файлам нужно задать до импорта тестовых
модулей — это делает корневой conftest.py.
"""

import os
import tempfile

_TEST_STATE_DIR = tempfile.mkdtemp(prefix="matin-meta-tests-")

os.environ.setdefault("MATIN_TASKS_FILE", os.path.join(_TEST_STATE_DIR, "tasks.json"))
os.environ.setdefault("MATIN_MEMORY_FILE", os.path.join(_TEST_STATE_DIR, "memory.json"))
os.environ.setdefault("MATIN_AGENT_REGISTRY_FILE", os.path.join(_TEST_STATE_DIR, "registry.json"))
