"""Hebrew evaluation: normalization, critical-term scoring and the synthetic scenario data.

No Whisper model and no TTS is run. Sentences in the unit tests are synthetic; the data tests read
data/sample_audio/hebrew_synthetic read-only (synthetic scenarios, not recordings of real people).
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import evaluate as ev  # noqa: E402
from tests.local_data import require  # noqa: E402
from hebrew_normalization import NEGATION_WORDS, normalize_hebrew  # noqa: E402
from text_normalization import DEFAULT_CONFIG, normalize_arabic, normalize_english, normalize_text  # noqa: E402

HE_ROOT = ROOT / "data" / "sample_audio" / "hebrew_synthetic"
SCENARIOS = tuple(f"scenario_0{i}" for i in range(1, 6))


class HebrewNormalizationTests(unittest.TestCase):
    def test_numbers_and_compound_numbers(self):
        cases = {
            "מאה חמישים ושתיים על תשעים ושש": "152 על 96",
            "מאה ושמונה עשרה לדקה": "118 לדקה",
            "ארבעה עשר קילו": "14 קילו",
            "אחד עשר מיליליטר": "11 מיליליטר",
            "שתים עשרה שעות": "12 שעות",
            "עשרים וארבע שעות": "24 שעות",
            "מאתיים חמישים": "250",
            "שמונה מאות שבעים וחמישה": "875",
            "אלף מיליגרם": "1000 מיליגרם",
            "מאה ואחת": "101",
        }
        for spoken, expected in cases.items():
            with self.subTest(spoken):
                self.assertEqual(normalize_hebrew(spoken), expected)

    def test_decimals_and_halves(self):
        self.assertEqual(normalize_hebrew("שלושים ותשע נקודה ארבע"), "39.4")
        self.assertEqual(normalize_hebrew("שמונה נקודה שתיים"), "8.2")
        self.assertEqual(normalize_hebrew("39.4 מעלות"), "39.4 מעלות")
        self.assertEqual(normalize_hebrew("שתיים וחצי מיליגרם"), "2.5 מיליגרם")

    def test_dosages_units_and_prefixes(self):
        self.assertEqual(normalize_hebrew("אוגמנטין שמונה מאות שבעים וחמישה מיליגרם פעמיים ביום"),
                         "אוגמנטין 875 מיליגרם פעמיים ביום")
        self.assertEqual(normalize_hebrew("5 מ״ג"), normalize_hebrew("חמישה מיליגרם"))
        self.assertEqual(normalize_hebrew('14 ק"ג'), "14 קילו")
        self.assertEqual(normalize_hebrew("6 מ״ל"), normalize_hebrew("שישה מיליליטר"))
        self.assertEqual(normalize_hebrew("מחמישה מיליגרם לעשרה מיליגרם"), "מ 5 מיליגרם ל 10 מיליגרם")
        self.assertEqual(normalize_hebrew("מ-5 מיליגרם ל10 מיליגרם"), "מ 5 מיליגרם ל 10 מיליגרם")
        self.assertEqual(normalize_hebrew("בין מאה שישים למאה שמונים"), "בין 160 ל 180")

    def test_numbers_are_not_joined_across_a_comma_or_between_units(self):
        self.assertEqual(normalize_hebrew("שתיים, שלוש ימים"), "2 3 ימים")
        self.assertEqual(normalize_hebrew("פעמיים, שלוש בשבוע"), "פעמיים 3 בשבוע")
        self.assertEqual(normalize_hebrew("עשר שתיים"), "10 2")

    def test_negations_are_never_removed(self):
        for sentence in ("לא היה לי קוצר נשימה", "אין לי אלרגיות לתרופות", "בלי הקאות", "אף פעם לא היה לי שבץ",
                         "ללא חום", "שום תרופה קבועה", "ולא לקחת אדוויל"):
            with self.subTest(sentence):
                self.assertEqual(normalize_hebrew(sentence), sentence)
        self.assertIn("לא", NEGATION_WORDS)
        self.assertIn("אין", NEGATION_WORDS)

    def test_niqqud_geresh_maqaf_punctuation_fillers(self):
        self.assertEqual(normalize_hebrew("אִין לִי"), "אין לי")
        self.assertEqual(normalize_hebrew("אק״ג, מד״א"), "אקג מדא")
        self.assertEqual(normalize_hebrew("ג׳רדיאנס"), "גרדיאנס")
        self.assertEqual(normalize_hebrew("לא־סדיר"), "לא סדיר")
        self.assertEqual(normalize_hebrew("אה, אממ, יש לי כאב."), "יש לי כאב")
        self.assertEqual(normalize_hebrew("Eliquis, אליקוויס"), "eliquis אליקוויס")

    def test_final_letters_and_word_prefixes_are_kept(self):
        self.assertEqual(normalize_hebrew("כאבים בחזה"), "כאבים בחזה")
        self.assertEqual(normalize_hebrew("שכואב לו באוזן"), "שכואב לו באוזן")

    def test_dispatch_and_other_languages_unchanged(self):
        self.assertEqual(normalize_text("שלושים ותשע", "he"), "39")
        arabic = "عندي ألم في الظهر، من أسبوعين."
        self.assertEqual(normalize_text(arabic, "ar", DEFAULT_CONFIG), normalize_arabic(arabic, DEFAULT_CONFIG))
        self.assertEqual(normalize_text("two, three days", "en"), normalize_english("two, three days"))
        self.assertEqual(ev.negation_words({}, "he"), NEGATION_WORDS)


class HebrewTermScoringTests(unittest.TestCase):
    REF = "יש לך כאבים בחזה? לא, אין לי כאבים בחזה. אני לוקח אספירין מאה מיליגרם כל בוקר. יש לי אלרגיה לסולפה."
    TERMS = [
        {"id": "neg_cp", "category": "negation", "reference": "אין לי כאבים בחזה", "polarity": "negative",
         "meaning_flip_patterns": ["כן יש לי כאבים בחזה"]},
        {"id": "dose", "category": "dosage", "reference": "אספירין מאה מיליגרם", "variants": ["אספירין 100 מג"],
         "meaning_flip_patterns": ["אספירין 10 מיליגרם"]},
        {"id": "sulfa", "category": "allergy", "reference": "יש לי אלרגיה לסולפה", "meaning_flip_patterns": ["אין לי אלרגיה לסולפה"]},
    ]

    def score(self, hyp: str) -> dict:
        ref = normalize_hebrew(self.REF)
        return {r["id"]: r["status"] for r in ev.evaluate_terms(self.TERMS, normalize_hebrew(hyp), DEFAULT_CONFIG, ref, "he")}

    def test_exact_and_digit_forms(self):
        self.assertEqual(self.score(self.REF), {"neg_cp": "exact", "dose": "exact", "sulfa": "exact"})
        s = self.score("יש לך כאבים בחזה? לא, אין לי כאבים בחזה. אני לוקח אספירין 100 מ״ג כל בוקר. יש לי אלרגיה לסולפה.")
        self.assertIn(s["dose"], ("exact", "variant"))

    def test_wrong_dose_and_flipped_allergy(self):
        s = self.score(self.REF.replace("מאה מיליגרם", "עשרה מיליגרם").replace("יש לי אלרגיה", "אין לי אלרגיה"))
        self.assertEqual((s["dose"], s["sulfa"]), ("meaning_changed", "meaning_changed"))

    def test_lost_negation(self):
        s = self.score("יש לך כאבים בחזה? כן, יש לי כאבים בחזה. אני לוקח אספירין מאה מיליגרם כל בוקר. יש לי אלרגיה לסולפה.")
        self.assertEqual(s["neg_cp"], "meaning_changed")


class HebrewScenarioDataTests(unittest.TestCase):
    """The synthetic scenarios: annotations agree with the script under the Hebrew normalizer.

    The scenario text is generated data and is not in git. Rebuild it (text only, no audio) with
    `python transcription/prepare_hebrew_scenarios.py`; see transcription/CHECKPOINT_NOTES.md, 'Local datasets'.
    """

    @classmethod
    def setUpClass(cls):
        require("hebrew_scenarios")

    def test_scenarios(self):
        for name in SCENARIOS:
            with self.subTest(name):
                folder = HE_ROOT / name
                meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
                self.assertEqual((meta["language"], meta["data_classification"]), ("he", "synthetic"))
                script = json.loads((folder / "script.json").read_text(encoding="utf-8"))
                lines = (folder / "ground_truth.txt").read_text(encoding="utf-8").split("\n")
                self.assertEqual(lines, [t["text"] for t in script])
                ref = normalize_hebrew(" ".join(lines))
                terms = json.loads((folder / "critical_terms.json").read_text(encoding="utf-8"))["terms"]
                self.assertEqual(ev.validate_terms(terms, ref, DEFAULT_CONFIG, "he"), [])
                scored = ev.evaluate_terms(terms, ref, DEFAULT_CONFIG, ref, "he")
                self.assertTrue(all(t["status"] == "exact" for t in scored), [t for t in scored if t["status"] != "exact"])
                for t in terms:
                    turn = normalize_hebrew(script[t["utterance"]]["text"]).split()
                    self.assertTrue(ev.contains_phrase(turn, normalize_hebrew(t["reference"])), t["id"])
                    self.assertEqual(script[t["utterance"]]["speaker"], t["speaker"], t["id"])
                    for v in t.get("variants", []):
                        self.assertTrue(normalize_hebrew(v), (t["id"], v))
                flips = [f for t in terms for f in t.get("meaning_flip_patterns", [])
                         if ev.contains_phrase(ref.split(), normalize_hebrew(f))]
                self.assertEqual(flips, [])


if __name__ == "__main__":
    unittest.main()
