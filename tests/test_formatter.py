import unittest

from formatter import close_code_blocks, escape_mdv2, split_message


class TestCloseCodeBlocks(unittest.TestCase):
    def test_already_closed_is_untouched(self):
        text = "```python\nprint(1)\n```"
        self.assertEqual(close_code_blocks(text), text)

    def test_unclosed_fence_is_closed(self):
        text = "до\n```python\nprint(1)"
        self.assertEqual(close_code_blocks(text), "до\n```python\nprint(1)\n```")

    def test_odd_fence_is_closed(self):
        text = "заголовок\n```\nкод без языка"
        self.assertEqual(close_code_blocks(text), "заголовок\n```\nкод без языка\n```")

    def test_inline_backticks_are_not_a_fence(self):
        text = "одна ``` и хвост"
        self.assertEqual(close_code_blocks(text), text)

    def test_trailing_fence_line_is_closed_even_when_text_ends_with_fence(self):
        text = "```\na\n```\ntext\n```"
        self.assertEqual(close_code_blocks(text), text + "\n```")

    def test_empty_text(self):
        self.assertEqual(close_code_blocks(""), "")
        self.assertEqual(close_code_blocks(None), "")


class TestSplitMessage(unittest.TestCase):
    def test_short_text_is_single_chunk(self):
        self.assertEqual(split_message("коротко"), ["коротко"])

    def test_long_text_is_split_on_line_boundaries(self):
        text = "\n".join(f"строка {i}" for i in range(2000))
        chunks = split_message(text, limit=500)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 500)
        self.assertEqual("\n".join(chunks), text)


class TestEscapeMdV2(unittest.TestCase):
    def test_escapes_specials_outside_code(self):
        self.assertEqual(escape_mdv2("цена 100!"), "цена 100\\!")

    def test_leaves_code_alone(self):
        self.assertEqual(escape_mdv2("`a_b.c`"), "`a_b.c`")

    def test_leaves_fence_alone(self):
        self.assertEqual(escape_mdv2("```a_b.c```"), "```a_b.c```")


if __name__ == "__main__":
    unittest.main()
