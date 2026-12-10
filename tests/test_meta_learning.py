import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from core import knowledge, kb_sync, learning

SOURCE = {"url": "https://example.com/doc", "title": "Example docs", "category": "Python"}
TEXT = "Python 3.13 adds a new interactive interpreter. " * 20
GOOD_JSON = (
    '{"title": "Python 3.13 REPL", "category": "Python", "summary": "Новый REPL.", '
    '"explanation": "Интерактивный режим обновлён.", "version": "3.13", '
    '"practical_idea": "Запусти python и проверь REPL.", "status": "изучено", '
    '"next_steps": "Изучить free-threading"}'
)


class TestMetaLearning(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"MATIN_KB_PATH": os.path.join(self.tmp.name, "kb.db")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_daily_cycle_stores_knowledge_and_practice(self):
        result = learning.run_daily_cycle(
            max_sources=1,
            sources=[SOURCE],
            fetch=lambda url: TEXT,
            chat=lambda messages, **kwargs: GOOD_JSON,
        )
        self.assertEqual(len(result["studied"]), 1)
        self.assertEqual(knowledge.stats()["knowledge"], 1)
        self.assertEqual(knowledge.stats()["practice"], 1)

        again = learning.run_daily_cycle(
            max_sources=1,
            sources=[SOURCE],
            fetch=lambda url: TEXT,
            chat=lambda messages, **kwargs: GOOD_JSON,
        )
        self.assertEqual(len(again["studied"]), 1)
        self.assertEqual(knowledge.stats()["knowledge"], 1)
        self.assertEqual(knowledge.stats()["practice"], 1)

    def test_bad_llm_json_is_reported_not_invented(self):
        result = learning.run_daily_cycle(
            max_sources=1,
            sources=[SOURCE],
            fetch=lambda url: TEXT,
            chat=lambda messages, **kwargs: "не json",
        )
        self.assertEqual(result["studied"], [])
        self.assertEqual(len(result["skipped"]), 1)
        self.assertEqual(knowledge.stats()["knowledge"], 0)

    def test_weekly_report_has_all_sections_and_is_honest(self):
        empty = learning.weekly_report()
        for marker in ["1. Изучено", "5. Тесты и проверки", "10. План", "Честно"]:
            self.assertIn(marker, empty)

        knowledge.add_knowledge(
            {
                "title": "OWASP API security",
                "category": "Безопасность",
                "summary": "Защита API.",
                "source_url": "https://owasp.org/",
                "status": "требует дальнейшего изучения",
                "next_steps": "Изучить rate limiting",
            }
        )
        report = learning.weekly_report()
        self.assertIn("OWASP API security", report)
        self.assertIn("rate limiting", report)
        self.assertIn("не проводилась", report)

    def test_format_daily_escapes_html(self):
        result = {
            "studied": [
                {
                    "title": "<script>",
                    "category": "x&y",
                    "summary": "a<b",
                    "status": "изучено",
                    "source_url": "",
                }
            ],
            "skipped": [],
        }
        text = learning.format_daily(result)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)


if __name__ == "__main__":
    unittest.main()
