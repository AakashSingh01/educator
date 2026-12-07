import unittest

from response_parsing import extract_string_field, parse_json_object


class ResponseParsingTests(unittest.TestCase):
    def test_raw_newlines_inside_json_string_parse(self):
        self.assertEqual(
            parse_json_object('{"notes":"# Title\n\nBody"}'),
            {"notes": "# Title\n\nBody"},
        )

    def test_unescaped_quotes_recovered_from_single_field_object(self):
        response = (
            '{"notes":"# Notes\n\n$\\sigma^2$\n\n```python\n'
            'def f():\n    """Docstring."""\n    return 1\n```"}'
        )
        with self.assertRaises(ValueError):
            parse_json_object(response)
        notes = extract_string_field(response, "notes")
        self.assertTrue(notes.startswith("# Notes"))
        self.assertIn('"""Docstring."""', notes)
        self.assertIn("$\\sigma^2$", notes)

    def test_escaped_single_line_string_is_decoded(self):
        self.assertEqual(
            extract_string_field('{"notes":"a\\nb \\"q\\""}', "notes"),
            'a\nb "q"',
        )

    def test_mixed_escaping_recovers_whole_field(self):
        response = (
            '{"notes":"# Notes\\n\\n- $$a \\\\neq b$$ and $$\\nabla f$$\n'
            '```python\nprint({"precision": [1], "recall": [2]})\n```"}'
        )
        # The tolerant parser may grab the nested dict; the field extractor
        # must still return the full notes text.
        notes = extract_string_field(response, "notes")
        self.assertTrue(notes.startswith("# Notes\n\n- "))
        self.assertIn("\\neq", notes)
        self.assertIn("\\nabla", notes)
        self.assertIn('{"precision": [1], "recall": [2]}', notes)

    def test_other_shapes_return_none(self):
        self.assertIsNone(extract_string_field('{"other":"x"}', "notes"))
        self.assertIsNone(extract_string_field("plain text", "notes"))


if __name__ == "__main__":
    unittest.main()
