import tempfile
import unittest
from pathlib import Path

from backend import LearningBackend
from backend.notes_render import (
    graphviz_executable,
    protect_table_math,
    split_notes_for_display,
    tex_to_html,
)
from backend.pdf_export import pdf_export_unavailable_reason


# 1x1 transparent PNG
_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


class TexToHtmlTests(unittest.TestCase):
    def test_simple_formulas_become_text(self):
        self.assertEqual(tex_to_html(r"\alpha"), "<i>α</i>")
        self.assertEqual(tex_to_html("R^2"), "<i>R</i><sup>2</sup>")
        self.assertIn("log", tex_to_html(r"O(n\log n)"))
        self.assertIn("≥", tex_to_html(r"\text{Recall} \ge 0.9"))

    def test_complex_formulas_need_an_image(self):
        self.assertIsNone(tex_to_html(r"\frac{a}{b}"))
        self.assertIsNone(tex_to_html(r"\sqrt{x}"))
        self.assertIsNone(tex_to_html(r"a & b"))

    def test_table_math_pipes_do_not_split_cells(self):
        notes = "| MaxAbs | $$x/\\max|x|$$ |\nOutside $|x|$ stays"
        protected = protect_table_math(notes)
        self.assertIn(r"$$x/\max\vert x\vert $$", protected)
        self.assertTrue(protected.endswith("Outside $|x|$ stays"))


class DisplaySplitTests(unittest.TestCase):
    def test_graphviz_and_local_images_are_split_out(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "Subject" / "Topic"
            folder.mkdir(parents=True)
            (folder / "chart.png").write_bytes(_PNG)
            notes = (
                "# Topic\n\nIntro\n\n```dot\ndigraph { a -> b }\n```\n\n"
                "![A chart](chart.png)\n\n```python\nprint(1)\n```\n"
            )
            segments = split_notes_for_display(notes, folder, directory)
        kinds = [segment[0] for segment in segments]
        self.assertEqual(kinds, ["markdown", "graphviz", "image", "markdown"])
        self.assertEqual(segments[2][2], "A chart")
        self.assertIn("print(1)", segments[3][1])

    def test_images_outside_the_course_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "Subject"
            folder.mkdir()
            segments = split_notes_for_display("![x](../../etc/passwd.png)", folder, folder)
        self.assertEqual([segment[0] for segment in segments], ["markdown"])


@unittest.skipIf(pdf_export_unavailable_reason(), "PDF libraries are not installed")
class NotesPdfTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.course_path = Path(self.temporary_directory.name)
        subject = self.course_path / "Maths"
        algebra = subject / "Algebra"
        (algebra / "Linear").mkdir(parents=True)
        (subject / "Empty").mkdir()
        (subject / "notes.txt").write_text("# Maths\n\nRoot notes.", encoding="utf-8")
        (algebra / "notes.txt").write_text(
            "# Algebra\n\nSolve $x^2 = 4$ and $\\frac{a}{b}$.\n\n![Plot](plot.png)\n",
            encoding="utf-8",
        )
        (algebra / "plot.png").write_bytes(_PNG)
        (algebra / "Linear" / "notes.txt").write_text("# Linear\n\nLines.", encoding="utf-8")
        self.backend = LearningBackend(course_path=self.course_path, llm_client=object())

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_topics_follow_the_tree_and_skip_empty_folders(self):
        topics = self.backend._pdf_topics("Maths", "", include_subtopics=True)
        self.assertEqual([topic["title"] for topic in topics], ["Maths", "Algebra", "Linear"])
        self.assertEqual([topic["depth"] for topic in topics], [0, 1, 2])
        current = self.backend._pdf_topics("Maths", "Algebra", include_subtopics=False)
        self.assertEqual([topic["title"] for topic in current], ["Algebra"])

    def test_build_returns_a_cached_pdf(self):
        pdf = self.backend.build_notes_pdf("Maths", "Algebra", include_subtopics=True)
        self.assertTrue(pdf.startswith(b"%PDF"))
        cached = list((self.course_path / ".pdf_cache").glob("*.pdf"))
        self.assertEqual(len(cached), 1)
        self.assertEqual(self.backend.build_notes_pdf("Maths", "Algebra", include_subtopics=True), pdf)

    def test_editing_notes_replaces_the_cached_pdf(self):
        self.backend.build_notes_pdf("Maths", "Algebra")
        notes = self.course_path / "Maths" / "Algebra" / "notes.txt"
        notes.write_text("# Algebra\n\nChanged and longer notes.", encoding="utf-8")
        self.backend.build_notes_pdf("Maths", "Algebra")
        self.assertEqual(len(list((self.course_path / ".pdf_cache").glob("*.pdf"))), 1)

    def test_availability_and_file_names(self):
        self.assertTrue(self.backend.has_pdf_notes("Maths", "Algebra"))
        self.assertFalse(self.backend.has_pdf_notes("Maths", "Empty"))
        self.assertFalse(self.backend.has_pdf_notes("Maths", "Empty", include_subtopics=True))
        self.assertEqual(
            self.backend.notes_pdf_filename("Maths", "Algebra", include_subtopics=True),
            "Algebra - full notes.pdf",
        )
        self.assertEqual(self.backend.notes_pdf_filename("Maths"), "Maths - notes.pdf")

    def test_topic_without_notes_cannot_be_exported(self):
        with self.assertRaises(ValueError):
            self.backend.build_notes_pdf("Maths", "Empty")

    @unittest.skipIf(graphviz_executable() is None, "Graphviz is not installed")
    def test_graphviz_blocks_render(self):
        (self.course_path / "Maths" / "Algebra" / "Linear" / "notes.txt").write_text(
            "# Linear\n\n```dot\ndigraph { a -> b }\n```\n", encoding="utf-8"
        )
        pdf = self.backend.build_notes_pdf("Maths", "Algebra/Linear")
        self.assertTrue(pdf.startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
