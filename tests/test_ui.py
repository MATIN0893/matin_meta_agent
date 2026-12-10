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


if __name__ == "__main__":
    unittest.main()
