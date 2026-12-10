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
            "Почини matin-forge-cloud",
            "Почини баг в checkout",
            "Перепиши README",
        ]:
            self.assertTrue(coding_agent.is_coding_intent(text), text)

    def test_negative(self):
        for text in [
            "привет",
            "что с агентами?",
            "как написать код на python?",
            "/code напиши скрипт",
            "создай агента для мониторинга",
            "покажи список агентов",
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

    def test_edit_and_grep_actions(self):
        llm = scripted_llm(
            {"action": "write", "path": "calc.py", "content": "def mul(a, b):\n    return a + b\n"},
            {"action": "grep", "pattern": "def mul"},
            {"action": "edit", "path": "calc.py", "find": "a + b", "replace": "a * b"},
            {"action": "finish", "summary": "готово"},
        )
        result = coding_agent.run_coding_task(
            "исправь функцию умножения", llm_call=llm, workspace=self._workspace(),
            allow_push=False, max_steps=8,
        )
        self.assertIn("пройдена", result)
        self.assertIn("a * b", self._workspace().read("calc.py"))

    def test_llm_failure_is_retried(self):
        from unittest import mock

        state = {"calls": 0}

        def flaky(messages):
            state["calls"] += 1
            if state["calls"] == 1:
                raise RuntimeError("429 rate limited")
            return json.dumps({"action": "finish", "summary": "ок"})

        with mock.patch.object(coding_agent.time, "sleep", return_value=None):
            result = coding_agent.run_coding_task(
                "напиши скрипт", llm_call=flaky, workspace=self._workspace(),
                allow_push=False, max_steps=4,
            )
        self.assertIn("MATIN CODER", result)
        self.assertNotIn("сбой", result)
        self.assertEqual(state["calls"], 2)

    def test_repeated_action_guard(self):
        same = {"action": "write", "path": "loop.py", "content": "print(1)\n"}
        llm = scripted_llm(same, same, same, same, {"action": "finish", "summary": "ok"})
        result = coding_agent.run_coding_task(
            "напиши скрипт", llm_call=llm, workspace=self._workspace(),
            allow_push=False, max_steps=8,
        )
        self.assertIn("MATIN CODER", result)


if __name__ == "__main__":
    unittest.main()
