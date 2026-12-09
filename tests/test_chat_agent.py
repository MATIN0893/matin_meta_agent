import asyncio
import os
import sys
import unittest
from unittest.mock import patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core import chat_agent
from core.chat_agent import (
    DEFAULT_CHAT_MODEL,
    build_context_block,
    is_agent_action_intent,
    is_chat_intent,
    maybe_handle,
    parse_agent_action,
)


class TestChatAgent(unittest.TestCase):

    def test_smalltalk_detected(self):
        self.assertTrue(is_chat_intent("Привет!"))
        self.assertTrue(is_chat_intent("как дела?"))
        self.assertTrue(is_chat_intent("Кто ты?"))

    def test_agent_question_detected(self):
        self.assertTrue(is_chat_intent("Что с агентами?"))
        self.assertTrue(is_chat_intent("Расскажи, что сейчас делают боты"))
        self.assertTrue(is_chat_intent("Почему патруль в ошибке?"))

    def test_engineering_requests_not_chat(self):
        self.assertFalse(is_chat_intent("Создай агента для мониторинга ботов"))
        self.assertFalse(is_chat_intent("Обнови README в MATIN0893/matin-agent"))
        self.assertFalse(is_chat_intent("исправь ошибку 429 в app/main.py"))
        self.assertFalse(is_chat_intent("/status"))

    def test_action_intent_parse(self):
        self.assertTrue(is_agent_action_intent("перезапусти matin-forge-cloud"))
        self.assertTrue(is_agent_action_intent("почини агента matin-monitor"))
        self.assertEqual(
            parse_agent_action("перезапусти matin-forge-cloud"),
            ("перезапусти", "matin-forge-cloud"),
        )
        self.assertEqual(
            parse_agent_action("почини агента matin-monitor"),
            ("почини", "matin-monitor"),
        )
        self.assertIsNone(parse_agent_action("создай агента matin-monitor"))

    def test_context_block_has_key_facts(self):
        context = build_context_block()
        self.assertIn("Активная задача", context)
        self.assertIn("Агенты в реестре", context)
        self.assertIn("Патруль", context)

    def test_answer_uses_deepseek_model(self):
        with patch.object(chat_agent, "ask_openrouter", return_value="ок") as mocked:
            reply = asyncio.run(maybe_handle("Что с агентами?"))
        self.assertEqual(reply, "ок")
        self.assertEqual(mocked.call_args.kwargs["model"], DEFAULT_CHAT_MODEL)

    def test_answer_falls_back_to_cascade(self):
        with patch.object(chat_agent, "ask_openrouter", side_effect=RuntimeError("no key")), \
                patch.object(chat_agent, "call_llm", return_value="fallback"):
            reply = asyncio.run(maybe_handle("привет"))
        self.assertEqual(reply, "fallback")

    def test_restart_without_render_key(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RENDER_API_KEY", None)
            reply = asyncio.run(maybe_handle("перезапусти matin-forge-cloud"))
        self.assertIn("RENDER_API_KEY", reply)

    def test_regular_task_not_intercepted(self):
        self.assertIsNone(asyncio.run(maybe_handle("Создай агента для проверки ботов")))


if __name__ == "__main__":
    unittest.main()
