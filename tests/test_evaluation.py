"""Unit tests for the transcription evaluation utilities.

Run with:  .venv/bin/python -m unittest tests.test_evaluation -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "transcription"))

from evaluate import compute_metrics, evaluate_terms, validate_terms  # noqa: E402
from text_normalization import (  # noqa: E402
    DEFAULT_CONFIG,
    NormalizationConfig,
    normalize_arabic,
)


class NormalizationTests(unittest.TestCase):
    def test_removes_diacritics_tatweel_punctuation(self):
        self.assertEqual(normalize_arabic("أهلاً، شـــو مالِك؟"), "اهلا شو مالك")

    def test_keeps_negation_words(self):
        self.assertEqual(normalize_arabic("لا، ما عندي حرارة."), "لا ما عندي حرارة")

    def test_keeps_numbers_and_decimals(self):
        self.assertEqual(normalize_arabic("٥ مليغرام، 2.5 ملغ"), "5 مليغرام 2.5 ملغ")

    def test_alef_variants(self):
        self.assertEqual(normalize_arabic("أ إ آ ٱ"), "ا ا ا ا")
        no_alef = NormalizationConfig(normalize_alef=False)
        self.assertEqual(normalize_arabic("أملوديبين", no_alef), "أملوديبين")

    def test_teh_marbuta_and_alef_maqsura_kept_by_default(self):
        self.assertEqual(normalize_arabic("الرئة على"), "الرئة على")

    def test_does_not_drop_words(self):
        text = "آه باخد دوا اسمه أملوديبين خمسة مليغرام"
        self.assertEqual(len(normalize_arabic(text).split()), len(text.split()))


class MetricTests(unittest.TestCase):
    def test_counts(self):
        m = compute_metrics("ما عندي حرارة", "عندي حرارة كثير")
        self.assertEqual((m["substitutions"], m["deletions"], m["insertions"], m["hits"]),
                         (0, 1, 1, 2))


class MedicalTermTests(unittest.TestCase):
    TERMS = [{"id": "neg", "category": "negation", "reference": "ما عندي حرارة",
              "variants": ["ما في حرارة"], "meaning_flip_patterns": ["عندي حرارة"]},
             {"id": "dose", "category": "dosage", "reference": "خمسة مليغرام",
              "parts": [["خمسة", "5"], ["مليغرام", "ملغ"]]}]

    def status(self, hyp):
        res = evaluate_terms(self.TERMS, normalize_arabic(hyp), DEFAULT_CONFIG)
        return {r["id"]: r["status"] for r in res}

    def test_exact_and_variant(self):
        self.assertEqual(self.status("ما عندي حرارة باخد 5 ملغ"),
                         {"neg": "exact", "dose": "variant"})

    def test_negation_lost_is_flagged(self):
        self.assertEqual(self.status("لا عندي حرارة")["neg"], "meaning_changed")

    def test_missing(self):
        self.assertEqual(self.status("كلام آخر")["dose"], "missing")

    def test_positive_finding_negated_is_meaning_changed(self):
        terms = [{"id": "nausea", "category": "symptom", "reference": "غثيان",
                  "polarity": "positive"}]
        neg = evaluate_terms(terms, normalize_arabic("وما معي غثيان"), DEFAULT_CONFIG)[0]
        pos = evaluate_terms(terms, normalize_arabic("ومعي غثيان"), DEFAULT_CONFIG)[0]
        self.assertEqual(neg["status"], "meaning_changed")
        self.assertEqual(pos["status"], "exact")

    def test_positive_finding_counts_if_any_occurrence_not_negated(self):
        terms = [{"id": "nausea", "category": "symptom", "reference": "غثيان",
                  "polarity": "positive"}]
        hyp = normalize_arabic("ما في غثيان امبارح بس اليوم معي غثيان")
        self.assertEqual(evaluate_terms(terms, hyp, DEFAULT_CONFIG)[0]["status"], "exact")

    def test_no_polarity_field_keeps_old_behaviour(self):
        terms = [{"id": "nausea", "category": "symptom", "reference": "غثيان"}]
        hyp = normalize_arabic("وما معي غثيان")
        self.assertEqual(evaluate_terms(terms, hyp, DEFAULT_CONFIG)[0]["status"], "exact")

    def test_validate_terms_flags_term_absent_from_reference(self):
        ref = normalize_arabic("وبحس بوجع بصدري")
        ok = {"id": "a", "category": "x", "reference": "بوجع بصدري"}
        bad = {"id": "b", "category": "x", "reference": "وجع بصدري"}
        problems = validate_terms([ok, bad], ref, DEFAULT_CONFIG)
        self.assertEqual(len(problems), 1)
        self.assertIn("'b'", problems[0])


if __name__ == "__main__":
    unittest.main()
