import unittest

from backend.notes import NotesPreparationMixin


class NotesResponseTests(unittest.TestCase):
    def parse(self, response):
        return NotesPreparationMixin._notes_from_response(response)

    def test_plain_markdown_is_returned_as_is(self):
        text = '# Title\n\n$\\sigma^2$\n\n```python\ndef f():\n    """Doc."""\n```\n'
        self.assertEqual(self.parse(text), text.strip())

    def test_whole_response_fence_is_removed_but_inner_fences_kept(self):
        text = "```markdown\n# Title\n\n```python\nx = 1\n```\n```"
        self.assertEqual(self.parse(text), "# Title\n\n```python\nx = 1\n```")

    def test_legacy_json_response_still_works(self):
        self.assertEqual(self.parse('{"notes":"# Title\\n\\nBody"}'), "# Title\n\nBody")

    def test_empty_response_returns_empty(self):
        self.assertEqual(self.parse("   "), "")


if __name__ == "__main__":
    unittest.main()
