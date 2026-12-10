import json
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core import coding_agent
from services.coding_workspace import CodingWorkspace


def scripted_llm(*responses):
    queue = list(responses)

    def _call(messages):
        if queue:
            item = queue.pop(0)
            return item if isinstance(item, str) else json.dumps(item)
        return json.dumps({"action": "finish", "summary": "готово"})

    return _call


class TestCodingIntent(unittest.TestCase):

    def test_positive(self):
        for text in [
            "Напиши python-скрипт для парсинга RSS",
            "Создай телеграм-бота на python и запушь",
            "Исправь баг в модуле и закоммить",
        ]:
            self.assertTrue(coding_agent.is_coding_intent(text), text)

    def test_negative(self):
        for text in [
            "привет",
            "что с агентами?",
            "как написать код на python?",
            "/code напиши скрипт",
            "почини matin-forge-cloud",
            "создай агента для мониторинга",
        ]:
            self.assertFalse(coding_agent.is_coding_intent(text), text)

    def test_extract_repo(self):
        self.assertEqual(coding_agent.extract_repo("добавь тест в MATIN0893/matin-agent"), "MATIN0893/matin-agent")
        self.assertEqual(coding_agent.extract_repo("напиши скрипт"), "")


class TestParseAction(unittest.TestCase):

    def test_plain_json(self):
        self.assertEqual(coding_agent.parse_action('{"action": "run", "cmd": "ls"}')["action"], "run")

    def test_fenced_json(self):
        raw = '```json\n{"action": "write", "path": "a.py", "content": "x"}\n```'
        self.assertEqual(coding_agent.parse_action(raw)["path"], "a.py")

    def test_prose_then_json(self):
        raw = 'Думаю так.\n{"action": "finish", "summary": "ok"}'
        self.assertEqual(coding_agent.parse_action(raw)["action"], "finish")

    def test_garbage(self):
        self.assertEqual(coding_agent.parse_action("не json"), {})


class TestRunCodingTask(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _workspace(self):
        ws = CodingWorkspace(name="agent", root=self.tmp.name, repo="", token="")
        return ws

    def test_write_verify_and_report(self):
        llm = scripted_llm(
            {"action": "write", "path": "hello.py", "content": "print('hi')\n"},
            {"action": "run", "cmd": f'"{sys.executable}" -c "import hello"'},
            {"action": "finish", "summary": "Скрипт готов"},
        )
        result = coding_agent.run_coding_task(
            "напиши скрипт hello", llm_call=llm, workspace=self._workspace(),
            allow_push=False, max_steps=6,
        )
        self.assertIn("MATIN CODER", result)
        self.assertIn("hello.py", result)
        self.assertIn("пройдена", result)
        self.assertIn("Скрипт готов", result)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "agent", "hello.py")))

    def test_failed_check_reports_and_skips_push(self):
        llm = scripted_llm(
            {"action": "write", "path": "broken.py", "content": "def (:\n"},
            {"action": "finish", "summary": "готово"},
            {"action": "finish", "summary": "готово"},
        )
        result = coding_agent.run_coding_task(
            "напиши код с ошибкой", llm_call=llm, workspace=self._workspace(),
            allow_push=False, max_steps=4,
        )
        self.assertIn("не пройдена", result)
        self.assertIn("пуш пропущен", result)

    def test_invalid_action_is_tolerated(self):
        llm = scripted_llm("мусор", {"action": "finish", "summary": "всё"})
        result = coding_agent.run_coding_task(
            "напиши скрипт", llm_call=llm, workspace=self._workspace(),
            allow_push=False, max_steps=4,
        )
        self.assertIn("MATIN CODER", result)
        self.assertIn("изменений нет", result)


if __name__ == "__main__":
    unittest.main()
