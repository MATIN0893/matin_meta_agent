import unittest

from bot import ui


class TestRendering(unittest.TestCase):
    def test_bold_and_inline_code(self):
        result = ui.markdown_to_html("**жирный** и `код`")
        self.assertIn("<b>жирный</b>", result)
        self.assertIn("<code>код</code>", result)

    def test_fenced_code_is_pre_and_not_bolded(self):
        result = ui.markdown_to_html("До\n```python\nprint('**hi** <x>')\n```\nПосле")
        self.assertIn("<pre>print('**hi** &lt;x&gt;')</pre>", result)
        self.assertNotIn("<b>hi</b>", result)

    def test_html_injection_is_escaped(self):
        result = ui.markdown_to_html("<script>alert(1)</script>")
        self.assertNotIn("<script>", result)
        self.assertIn("&lt;script&gt;", result)

    def test_link(self):
        result = ui.markdown_to_html("[репо](https://github.com/a/b)")
        self.assertIn('<a href="https://github.com/a/b">репо</a>', result)

    def test_render_wraps_in_blockquote_with_header(self):
        result = ui.render("привет")
        self.assertIn("<blockquote>", result)
        self.assertIn("MATIN", result)
        self.assertTrue(result.endswith("</blockquote>"))

    def test_render_without_brand_has_no_block(self):
        result = ui.render("привет", block=False)
        self.assertNotIn("<blockquote>", result)
        self.assertNotIn("MATIN", result)

    def test_plain_strips_markdown(self):
        result = ui.plain("**жирный** и `код` и [ссылка](https://x.y)")
        self.assertEqual(result, "жирный и код и ссылка (https://x.y)")

    def test_render_closes_unclosed_fence(self):
        result = ui.render("до\n```python\nprint(1)")
        self.assertEqual(result.count("<pre>"), 1)
        self.assertEqual(result.count("</pre>"), 1)
        self.assertNotIn("```", result)

    def test_render_keeps_balanced_fence(self):
        result = ui.render("```python\nprint(1)\n```")
        self.assertEqual(result.count("<pre>"), 1)
        self.assertNotIn("```", result)


class TestSplitForTelegram(unittest.TestCase):
    def test_short_text_stays_whole(self):
        self.assertEqual(ui.split_for_telegram("коротко"), ["коротко"])

    def test_every_chunk_renders_within_limit(self):
        text = "\n".join(
            f"**пункт {i}** — `код_{i}` и немного текста" for i in range(400)
        )
        chunks = ui.split_for_telegram(text, limit=500)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(ui.render(chunk)), 500)

    def test_unclosed_fence_is_closed_before_split(self):
        text = "\n".join(f"строка {i}" for i in range(400)) + "\n```python\nprint(1)"
        chunks = ui.split_for_telegram(text, limit=500)
        for chunk in chunks:
            self.assertEqual(chunk.count("```") % 2, 0)

    def test_single_huge_line_is_cut_to_fit(self):
        text = "x" * 5000
        chunks = ui.split_for_telegram(text, limit=500)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(ui.render(chunk)), 500)

    def test_empty_text(self):
        self.assertEqual(ui.split_for_telegram(""), [""])


class TestDelivery(unittest.TestCase):
    @staticmethod
    def _update():
        from unittest.mock import AsyncMock, MagicMock

        update = MagicMock()
        update.message.reply_text = AsyncMock(return_value=MagicMock())
        return update

    def test_reply_splits_long_answer_under_4096(self):
        import asyncio

        update = self._update()
        text = "\n".join(f"строка {i} с довольно длинным содержимым" for i in range(500))
        asyncio.run(ui.reply(update, text))
        sent = [c.args[0] for c in update.message.reply_text.call_args_list]
        self.assertGreater(len(sent), 1)
        for chunk in sent:
            self.assertLessEqual(len(chunk), 4096)

    def test_edit_keeps_head_and_sends_tail(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock

        message = MagicMock()
        message.edit_text = AsyncMock(return_value=MagicMock())
        message.reply_text = AsyncMock(return_value=MagicMock())
        text = "\n".join(f"строка {i} с довольно длинным содержимым" for i in range(500))
        asyncio.run(ui.edit(message, text))
        self.assertEqual(message.edit_text.call_count, 1)
        self.assertGreater(message.reply_text.call_count, 0)
        self.assertLessEqual(len(message.edit_text.call_args.args[0]), 4096)


if __name__ == "__main__":
    unittest.main()
