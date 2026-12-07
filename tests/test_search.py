import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from backend import LearningBackend
from backend.search import split_notes_sections

try:
    import numpy  # noqa: F401
except ImportError:  # pragma: no cover - numpy ships with streamlit
    numpy = None


class FakeEmbedder:
    """Bag-of-words hashing vectors: deterministic, offline and fast."""

    model_name = "fake-embedder"
    dimensions = 64

    def __init__(self):
        self.embedded = 0

    def _vector(self, text):
        vector = [0.0] * self.dimensions
        for word in re.findall(r"\w+", text.casefold()):
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dimensions] += 1.0
        return vector

    def embed_passages(self, texts):
        texts = list(texts)
        self.embedded += len(texts)
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)


def _bank(item_type, difficulty, items):
    return {"version": 1, "type": item_type, "difficulty": difficulty, "items": items}


class SplitNotesTests(unittest.TestCase):
    def test_sections_follow_headings_but_not_code_comments(self):
        notes = "# Topic\n\nIntro text\n\n## Usage\n\n```python\n# not a heading\nx = 1\n```\n\n## Pitfalls\n\nLeaks"
        sections = split_notes_sections(notes, "Topic")
        self.assertEqual([heading for heading, _ in sections], ["Topic", "Usage", "Pitfalls"])
        self.assertIn("# not a heading", sections[1][1])

    def test_long_sections_are_split(self):
        notes = "## Long\n\n" + "\n\n".join("Paragraph " + "word " * 60 for _ in range(10))
        sections = split_notes_sections(notes, "Topic")
        self.assertGreater(len(sections), 1)
        self.assertTrue(all(heading == "Long" for heading, _ in sections))


@unittest.skipIf(numpy is None, "numpy is not installed")
class SearchIndexTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.course_path = Path(self.temporary_directory.name)
        subject = self.course_path / "ML"
        imbalance = subject / "Imbalanced Data"
        adasyn = imbalance / "ADASYN"
        scaling = subject / "Scaling"
        for folder in (adasyn, scaling):
            folder.mkdir(parents=True)
        (imbalance / "notes.txt").write_text(
            "# Imbalanced Data\n\nWhen one class is rare the model ignores the minority class.\n\n"
            "## Fixes\n\nResample the training data or use class_weight balanced.",
            encoding="utf-8",
        )
        (adasyn / "notes.txt").write_text(
            "# ADASYN\n\nADASYN generates synthetic minority samples where they are hardest to learn.",
            encoding="utf-8",
        )
        (scaling / "notes.txt").write_text(
            "# Scaling\n\nStandardization rescales features to zero mean and unit variance.",
            encoding="utf-8",
        )
        (imbalance / "objective_easy.json").write_text(json.dumps(_bank("mcq", "easy", [{
            "question": "Which metric suits imbalanced data?",
            "options": ["Accuracy", "PR-AUC", "MSE", "R squared"],
            "correct_option": "PR-AUC",
            "explanation": "Precision-recall focuses on the minority class.",
        }])), encoding="utf-8")
        (scaling / "theory_hard.json").write_text(json.dumps(_bank("theory", "hard", [{
            "title": "Scaler leakage",
            "content": "Fit the scaler on training data only to avoid leakage.",
        }])), encoding="utf-8")
        self.backend = LearningBackend(course_path=self.course_path, llm_client=object())
        self.embedder = FakeEmbedder()
        self.backend.search_embedder = self.embedder

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_status_before_and_after_building(self):
        self.assertFalse(self.backend.search_index_status("ML")["exists"])
        result = self.backend.build_search_index("ML")
        status = self.backend.search_index_status("ML")
        self.assertTrue(status["exists"])
        self.assertFalse(status["outdated"])
        self.assertEqual(status["entries"], result["total"])
        self.assertEqual(result["total"], 6)  # 4 note sections + 2 questions

    def test_exact_terms_rank_first(self):
        self.backend.build_search_index("ML")
        results = self.backend.search_course("ML", "ADASYN")
        self.assertEqual(results[0]["topic"], "Imbalanced Data/ADASYN")
        self.assertIn("keywords", results[0]["matched"])

    def test_filters_by_kind_difficulty_and_scope(self):
        self.backend.build_search_index("ML")
        questions = self.backend.search_course("ML", "imbalanced minority", kinds=["mcq"])
        self.assertEqual({result["kind"] for result in questions}, {"mcq"})
        self.assertEqual(questions[0]["payload"]["correct_option"], "PR-AUC")

        hard_only = self.backend.search_course("ML", "leakage scaler", kinds=["mcq", "theory"], difficulties=["hard"])
        self.assertEqual([result["title"] for result in hard_only], ["Scaler leakage"])

        scoped = self.backend.search_course("ML", "minority samples", scope="Imbalanced Data")
        self.assertTrue(scoped)
        self.assertTrue(all(result["topic"].startswith("Imbalanced Data") for result in scoped))

        notes_only = self.backend.search_course("ML", "scaler leakage", difficulties=[])
        self.assertTrue(all(result["kind"] == "notes" for result in notes_only))

    def test_updates_only_embed_changes(self):
        self.backend.build_search_index("ML")
        first_run = self.embedder.embedded
        unchanged = self.backend.build_search_index("ML")
        self.assertEqual(unchanged["added"], 0)
        self.assertEqual(self.embedder.embedded, first_run)

        notes = self.course_path / "ML" / "Scaling" / "notes.txt"
        notes.write_text("# Scaling\n\nRobust scaling uses the median and IQR.", encoding="utf-8")
        self.assertTrue(self.backend.search_index_status("ML")["outdated"])
        changed = self.backend.build_search_index("ML")
        self.assertEqual((changed["added"], changed["removed"]), (1, 1))
        self.assertEqual(self.backend.search_course("ML", "median IQR")[0]["topic"], "Scaling")

        (self.course_path / "ML" / "Scaling" / "theory_hard.json").unlink()
        removed = self.backend.build_search_index("ML")
        self.assertEqual(removed["removed"], 1)
        self.assertEqual(removed["total"], 5)

    def test_index_file_is_not_a_topic(self):
        self.backend.build_search_index("ML")
        self.assertEqual(self.backend.get_reader_topic("ML")["children"], ["Imbalanced Data", "Scaling"])
        self.assertNotIn(".search_index.db", "".join(self.backend.get_learning_scopes("ML")))

    def test_empty_query_or_missing_index_returns_nothing(self):
        self.assertEqual(self.backend.search_course("ML", "anything"), [])
        self.backend.build_search_index("ML")
        self.assertEqual(self.backend.search_course("ML", "   "), [])


if __name__ == "__main__":
    unittest.main()
