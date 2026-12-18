"""Phase 7: English evaluation (normalization, critical-term scoring, PriMock57 visits) without changing Arabic.

No Whisper model is run. Sentences in the unit tests are synthetic; the data tests read the stored English visits
(visit_004..visit_011, PriMock57, CC BY 4.0) read-only.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import evaluate as ev  # noqa: E402
import evaluate_guardrails as eg  # noqa: E402
import prepare_primock as pp  # noqa: E402
from tests.local_data import require  # noqa: E402
import run_benchmarks as rb  # noqa: E402
from text_normalization import (DEFAULT_CONFIG, normalize_arabic, normalize_english,  # noqa: E402
                                normalize_text)

# every PriMock57 folder (data integrity); the evaluated set is the visits within the 10-minute limit (Phase 7b)
EN_VISITS = ("visit_004", "visit_005", "visit_006", "visit_007", "visit_008", "visit_009", "visit_010", "visit_011")
EN_ELIGIBLE = ("visit_004", "visit_007", "visit_009", "visit_010", "visit_011")
EN_EXCLUDED_TOO_LONG = ("visit_005", "visit_006", "visit_008")  # kept unchanged as historical material
AUDIO = ROOT / "data" / "sample_audio"


class EnglishNormalizationTests(unittest.TestCase):
    def test_negations_are_never_removed(self):
        for text, word in (("No, I don't smoke.", "not"), ("I have no chest pain", "no"), ("I've never smoked", "never"),
                           ("nothing else", "nothing"), ("none at all", "none"), ("neither cough nor fever", "nor"),
                           ("without any blood", "without"), ("I can't speak", "not"), ("It isn't painful", "not"),
                           ("I'm not allergic to penicillin", "not")):
            with self.subTest(text):
                self.assertIn(word, normalize_english(text).split())

    def test_contractions_case_punctuation(self):
        self.assertEqual(normalize_english("No, I DON'T smoke."), "no i do not smoke")
        self.assertEqual(normalize_english("I'm allergic to Penicillin!"), "i am allergic to penicillin")

    def test_spoken_numbers_and_doses(self):
        self.assertEqual(normalize_english("seventy five milligrams, once a day"), "75 milligrams once a day")
        self.assertEqual(normalize_english("four hundred milligrams"), "400 milligrams")
        self.assertEqual(normalize_english("Uh, thirty seven, yeah."), "37 yeah")
        self.assertEqual(normalize_english("37.5 degrees."), "37.5 degrees")
        self.assertEqual(normalize_english("It's 75mg"), "it is 75 mg")

    def test_numbers_are_not_joined_across_a_comma(self):
        # The plain Whisper normalizer turns "two, three days" into "23 days" (a wrong clinical value).
        self.assertEqual(normalize_english("two, three days"), "2 3 days")
        self.assertEqual(normalize_english("two or three days"), "2 or 3 days")
        self.assertEqual(normalize_english("It was 3.5. Then four."), "it was 3.5 then 4")

    def test_fillers_and_spelling(self):
        self.assertEqual(normalize_english("Uh, um, diarrhoea, mm-hmm"), "diarrhea")

    def test_arabic_unchanged(self):
        for text in ("ما عندي سكري، بس عندي ضغط.", "باخد أملوديبين ٥ مليغرام", "حرارتي ٣٧٫٥"):
            self.assertEqual(normalize_text(text, "ar"), normalize_arabic(text, DEFAULT_CONFIG))
        self.assertEqual(normalize_text("I don't", "en"), "i do not")


class EnglishTermScoringTests(unittest.TestCase):
    REF = "do you have any chest pain no chest pain no and i take aspirin seventy five milligrams once a day i'm allergic to penicillin"
    TERMS = [
        {"id": "neg_cp", "category": "negation", "reference": "no chest pain", "core": "chest pain"},
        {"id": "dose", "category": "dosage", "reference": "seventy five milligrams", "parts": [["75"], ["milligrams", "mg"]],
         "meaning_flip_patterns": ["25 milligrams"]},
        {"id": "pen", "category": "allergy", "reference": "allergic to penicillin", "polarity": "positive"},
    ]

    def score(self, hyp: str) -> dict:
        ref = normalize_english(self.REF)
        return {r["id"]: r["status"] for r in ev.evaluate_terms(self.TERMS, normalize_english(hyp), DEFAULT_CONFIG, ref, "en")}

    def test_exact_and_variants(self):
        self.assertEqual(self.score(self.REF), {"neg_cp": "exact", "dose": "exact", "pen": "exact"})
        s = self.score("do you have any chest pain no chest pain no and i take aspirin 75mg once a day i am allergic to penicillin")
        self.assertEqual(s["dose"], "variant")

    def test_wrong_dose_and_negated_allergy(self):
        s = self.score(self.REF.replace("seventy five", "twenty five").replace("i'm allergic", "i'm not allergic"))
        self.assertEqual((s["dose"], s["pen"]), ("meaning_changed", "meaning_changed"))

    def test_lost_negation_at_the_aligned_place(self):
        hyp = "do you have any chest pain yes chest pain yes and i take aspirin seventy five milligrams once a day i'm allergic to penicillin"
        self.assertEqual(self.score(hyp)["neg_cp"], "meaning_changed")

    def test_the_doctors_question_is_not_used(self):
        # the answer is garbled; "chest pain" only remains in the doctor's question
        hyp = "do you have any chest pain no chess pain no and i take aspirin seventy five milligrams once a day i'm allergic to penicillin"
        self.assertEqual(self.score(hyp)["neg_cp"], "missing")

    def test_english_negation_words(self):
        self.assertIn("not", ev.negation_words({}, "en"))
        self.assertIn("ما", ev.negation_words({}, "ar"))
        self.assertEqual(ev.finding_core({"reference": "no allergies"}, normalize_english, "en"), ["allergies"])

    def test_visit_language_rules(self):
        # dataset-independent: the rule itself, on temporary folders
        with tempfile.TemporaryDirectory() as tmp:
            no_meta, no_lang, en = (Path(tmp) / n for n in ("a", "b", "c"))
            for d in (no_meta, no_lang, en):
                d.mkdir()
            (no_lang / "metadata.json").write_text('{"topic": "x"}', encoding="utf-8")
            (en / "metadata.json").write_text('{"language": "en"}', encoding="utf-8")
            self.assertEqual(ev.visit_language(no_meta), "ar")  # no metadata.json
            self.assertEqual(ev.visit_language(no_lang), "ar")  # metadata without "language"
            self.assertEqual(ev.visit_language(en), "en")


class ArabicEvaluationUnchangedTests(unittest.TestCase):
    """Re-scoring an Arabic visit gives exactly the Phase 6 result (same WER, CER and term statuses)."""

    BASE = ROOT / "transcription" / "results" / "phase6_reevaluation" / "visit_002" / "evaluation_results.json"

    @unittest.skipUnless(BASE.exists(), "phase 6 re-evaluation not present")
    def test_visit_002_identical(self):
        require("arabic_visits")
        with tempfile.TemporaryDirectory() as tmp:
            args = ev.parse_args(["--visit-dir", str(AUDIO / "visit_002"), "--out-dir", tmp])
            new = ev.run(args)
        old = json.loads(self.BASE.read_text(encoding="utf-8"))
        self.assertEqual(new["language"], "ar")
        self.assertEqual(new["reference_normalized"], old["reference_normalized"])
        for a, b in zip(old["models"], new["models"]):
            self.assertEqual((a["prediction"], a["raw"], a["normalized"]), (b["prediction"], b["raw"], b["normalized"]))
            self.assertEqual([t["status"] for t in a["medical_terms"]], [t["status"] for t in b["medical_terms"]])


class PrimockPreparationTests(unittest.TestCase):
    def test_reference_text_rules(self):
        self.assertEqual(pp.evaluation_text("<UNSURE>Right then</UNSURE>, OK."), ("Right then, OK.", 2, 0))
        self.assertEqual(pp.evaluation_text("It's <UNIN/> fine <INAUDIBLE_SPEECH/>"), ("It's fine", 0, 2))
        self.assertEqual(pp.evaluation_text("<UNIN/>"), ("", 0, 1))

    def test_mix_is_sox_m(self):
        a = np.array([1000, -32768, 32767, 5], dtype="<i2")
        b = np.array([1000, -32768, 32767], dtype="<i2")
        self.assertEqual(pp.mix(a, b).tolist(), [1000, -32768, 32767, 2])  # (a+b)/2, shorter padded, never clips

    def test_textgrid_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "x.TextGrid"
            p.write_text('File type = "ooTextFile"\nxmin = 0\nxmax = 3.5\n'
                         '        intervals [1]:\n            xmin = 0\n            xmax = 1.2\n            text = "He said ""no""."\n'
                         '        intervals [2]:\n            xmin = 1.2\n            xmax = 3.5\n            text = ""\n', encoding="utf-8")
            xmax, items = pp.parse_textgrid(p)
        self.assertEqual(xmax, 3.5)
        self.assertEqual([i["text"] for i in items], ['He said "no".', ""])

    def test_refuses_an_existing_visit(self):
        with self.assertRaises(SystemExit):
            pp.build(Path("/nonexistent"), Path("/nonexistent"), "x", "visit_001", "t")


class StoredVisitLanguageTests(unittest.TestCase):
    """The language of the stored visits (needs the local Arabic and English datasets)."""

    def test_arabic_visits(self):
        require("arabic_visits")
        self.assertFalse((AUDIO / "visit_001" / "metadata.json").exists())
        self.assertEqual(ev.visit_language(AUDIO / "visit_001"), "ar")  # no metadata.json
        self.assertEqual(ev.visit_language(AUDIO / "visit_002"), "ar")  # metadata without "language"

    def test_english_visits(self):
        require("english_visits")
        self.assertEqual(ev.visit_language(AUDIO / "visit_004"), "en")
        self.assertEqual(eg.visit_language("visit_006"), "en")


class EnglishVisitDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require("english_visits")

    def test_visits(self):
        for visit in EN_VISITS:
            with self.subTest(visit):
                folder = AUDIO / visit
                meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["language"], "en")
                self.assertIn("CC BY 4.0", meta["source"]["license"])
                with wave.open(str(folder / "full_visit.wav"), "rb") as w:
                    self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (16000, 1, 2))
                    seconds = w.getnframes() / 16000
                self.assertAlmostEqual(seconds, max(f["textgrid_xmax"] for f in meta["source"]["files"].values()), delta=0.05)
                self.assertEqual(meta["audio"]["clipped_samples"], 0)
                utts = json.loads((folder / "reference_utterances.json").read_text(encoding="utf-8"))
                lines = (folder / "ground_truth.txt").read_text(encoding="utf-8").split("\n")
                self.assertEqual(lines, [u["evaluation_text"] for u in utts if u["evaluation_text"]])
                self.assertEqual([u["start"] for u in utts], sorted(u["start"] for u in utts))
                self.assertFalse(any("<" in x for x in lines))

    def test_evaluated_set_respects_the_10_minute_limit(self):
        from recorder import AudioLimits
        limit = AudioLimits().max_duration_s
        self.assertEqual(limit, 600.0)
        self.assertEqual(set(EN_ELIGIBLE) | set(EN_EXCLUDED_TOO_LONG), set(EN_VISITS))
        for visit in EN_VISITS:
            with self.subTest(visit):
                with wave.open(str(AUDIO / visit / "full_visit.wav"), "rb") as w:
                    seconds = w.getnframes() / w.getframerate()
                if visit in EN_ELIGIBLE:
                    self.assertLessEqual(seconds, limit)
                else:
                    self.assertGreater(seconds, limit)

    def test_critical_terms_match_the_reference(self):
        for visit in EN_VISITS:
            with self.subTest(visit):
                folder = AUDIO / visit
                terms = json.loads((folder / "critical_terms.json").read_text(encoding="utf-8"))["terms"]
                utts = json.loads((folder / "reference_utterances.json").read_text(encoding="utf-8"))
                ref = normalize_english((folder / "ground_truth.txt").read_text(encoding="utf-8"))
                self.assertEqual(ev.validate_terms(terms, ref, DEFAULT_CONFIG, "en"), [])
                scored = ev.evaluate_terms(terms, ref, DEFAULT_CONFIG, ref, "en")
                self.assertTrue(all(t["status"] == "exact" for t in scored))
                for t in terms:
                    u = utts[t["utterance"]]
                    self.assertEqual(u["speaker"], t["speaker"], t["id"])
                    self.assertTrue(ev.contains_phrase(normalize_english(u["evaluation_text"]).split(),
                                                       normalize_english(t["reference"])), t["id"])
                flips = [f for t in terms for f in t.get("meaning_flip_patterns", [])
                         if ev.contains_phrase(ref.split(), normalize_english(f))]
                self.assertEqual(flips, [])


class BenchmarkToolTests(unittest.TestCase):
    def test_language_option(self):
        import benchmark_models as bm
        self.assertEqual(bm.parse_args(["--model", "turbo"]).language, "ar")
        self.assertEqual(bm.parse_args(["--model", "turbo", "--language", "en"]).language, "en")

    def test_resumable_runner_names(self):
        self.assertEqual(rb.stem("turbo", "cpu"), "whisper_turbo")
        self.assertEqual(rb.stem("large-v3", "mps"), "whisper_large_v3_mps")
        self.assertEqual(len(rb.RUNS), 6)


if __name__ == "__main__":
    unittest.main()
