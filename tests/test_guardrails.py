"""Tests for transcription/guardrails.py and medical_lexicon.json.

Fixtures are independent synthetic sentences (not taken from visit_001/002),
built into schema-valid transcripts. One test class analyzes the saved
visit_002 transcript read-only. No Whisper model is used.

Run:  .venv/bin/python -m unittest tests.test_guardrails -v
"""

import copy
import hashlib
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))
if str(ROOT) not in sys.path:  # for tests.local_data; appended so it shadows nothing
    sys.path.append(str(ROOT))
from tests.local_data import require  # noqa: E402

from guardrails import (  # noqa: E402
    DEFAULT_LEXICON,
    PROTECTED_SEGMENT_FIELDS,
    GuardrailConfig,
    Lexicon,
    analyze_file,
    analyze_transcript,
    norm,
)
from transcript_validation import TranscriptValidationError, validate_transcript  # noqa: E402

VISIT_002_TRANSCRIPT = ROOT / "data" / "transcripts" / "visit_002" / "transcript.json"


# --------------------------------------------------------------------------- #
# Synthetic transcript builder
# --------------------------------------------------------------------------- #
def make_transcript(segments, lang="ar", technical_warning=False):
    """segments: list of str | (str, [probabilities] | None) | (str, "no_words")."""
    t, segs = 0.0, []
    for i, spec in enumerate(segments):
        text, probs = (spec, None) if isinstance(spec, str) else spec
        tokens = text.split()
        start = round(t, 3)
        words = [] if probs == "no_words" else [
            {"text": w, "start": round(t + k * 0.4, 3), "end": round(t + (k + 1) * 0.4, 3),
             "probability": probs[k] if probs else 0.95} for k, w in enumerate(tokens)]
        t += len(tokens) * 0.4
        segs.append({
            "id": f"seg_{i:04d}", "start": start, "end": round(t, 3), "text": text, "lang": lang,
            "lang_source": "explicit", "corrected": False, "original_text": text,
            "confidence": {"avg_logprob": -0.2, "no_speech_prob": 0.01, "compression_ratio": 1.2,
                           "temperature": 0.0, "mean_word_probability": None, "min_word_probability": None},
            "words": words,
            "warnings": [{"type": "temperature_fallback", "severity": "warning", "source": "asr_engine",
                          "message": "synthetic technical flag"}] if technical_warning and i == 0 else []})
        t += 0.2
    return {
        "schema_version": "0.1.0", "encounter_id": "synthetic_test", "created_at": "2026-12-10T10:00:00+00:00",
        "data_classification": "synthetic", "review_status": "pending_review",
        "language": {"mode": "explicit", "code": lang, "scope": "recording",
                     "detection_probabilities": None, "detected_outside_supported": None},
        "audio": {"file": "synthetic.wav", "sha256": "0" * 64, "duration_seconds": round(t + 1, 3),
                  "sample_rate_hz": 16000},
        "asr": {"engine": "openai-whisper", "engine_version": "test", "model": "turbo", "device_requested": "cpu",
                "device_used": "cpu", "precision": "fp32", "decoding": {"task": "transcribe"},
                "fallbacks": [], "runtime_workarounds": [], "raw_text": " " + " ".join(
                    s if isinstance(s, str) else s[0] for s in segments)},
        "segments": segs}


def run(segments, **kw):
    return analyze_transcript(make_transcript(segments, **kw))


def warns(t, wtype=None, seg=None):
    return [w for s in t["segments"] for w in s["warnings"]
            if w.get("source") == "guardrails" and (wtype is None or w["type"] == wtype)
            and (seg is None or s["id"] == seg)]


def crit(t, category):
    return [w for w in warns(t, "critical_value") if w["details"]["category"] == category]


# --------------------------------------------------------------------------- #
class LexiconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / DEFAULT_LEXICON).read_text(encoding="utf-8"))
        cls.lex = Lexicon.load()

    def test_structure_and_provenance(self):
        self.assertIn("provenance", self.data)
        self.assertIn("limitations", self.data)
        ids = [e["id"] for e in self.data["entries"]]
        self.assertEqual(len(ids), len(set(ids)))
        for e in self.data["entries"]:
            self.assertIn(e["category"], self.data["categories"])
            self.assertTrue(e["canonical"].get("ar") and e["canonical"].get("en"), e["id"])

    def test_benchmark_misrecognitions_are_not_lexicon_variants(self):
        observed_errors = ["البنسليم", "ميت فارمين", "ميتفارمين", "متفرمين", "جثيان", "وضوخة", "كوبات حليم", "حليم",
                           "وضائف الكلا", "صندوط", "الدغط", "الرئى", "املوديبيين", "ببطمي", "استفرفته",
                           "جسد", "جست", "بديف", "بديجي", "طوفي السبعتاش", "توفيس 17"]
        for err in observed_errors:
            self.assertNotIn(norm(err), self.lex.term_index, err)

    def test_distinct_medications_are_never_merged(self):
        self.assertNotEqual(self.lex.term_index[norm("أموكسيسيلين")], self.lex.term_index[norm("أوغمنتين")])
        for e in self.data["entries"]:
            for other in e.get("confusable_with", []):
                self.assertIn(e["id"], self.lex.entries[other].get("confusable_with", []),
                              f"{e['id']} <-> {other} must be symmetric")
                self.assertNotEqual(e["id"], other)


class LowConfidenceTests(unittest.TestCase):
    def test_correct_medical_word_with_low_confidence(self):
        t = run([("عندي صداع", [0.97, 0.41])])
        lc = warns(t, "low_confidence")
        self.assertEqual(len(lc), 1)
        self.assertEqual(lc[0]["text"], "صداع")
        self.assertEqual(lc[0]["details"]["probability"], 0.41)  # value preserved
        self.assertTrue(lc[0]["details"]["overlaps_medical_span"])
        self.assertEqual(lc[0]["severity"], "warning")
        self.assertEqual(warns(t, "medical_term")[0]["details"]["term"]["term_id"], "sym_headache")

    def test_non_medical_low_confidence_is_info(self):
        lc = warns(run([("مرحبا دكتور", [0.5, 0.96])]), "low_confidence")
        self.assertEqual((lc[0]["severity"], lc[0]["requires_confirmation"]), ("info", False))

    def test_threshold_is_configurable(self):
        t = analyze_transcript(make_transcript([("مرحبا دكتور", [0.75, 0.96])]),
                               GuardrailConfig(low_confidence_threshold=0.8))
        self.assertEqual(len(warns(t, "low_confidence")), 1)
        self.assertEqual(len(warns(run([("مرحبا دكتور", [0.75, 0.96])]), "low_confidence")), 0)

    def test_missing_confidence(self):
        t = run([("ما عندي حرارة", "no_words")])
        lc = warns(t, "low_confidence")
        self.assertEqual(lc[0]["details"]["reason"], "word_confidence_unavailable")
        neg = warns(t, "negation")  # detection still works on the segment text
        self.assertEqual(len(neg), 1)
        self.assertEqual(neg[0]["details"]["token_basis"], "segment_text")
        self.assertEqual((neg[0]["start"], neg[0]["end"]), (t["segments"][0]["start"], t["segments"][0]["end"]))


class MedicalTermTests(unittest.TestCase):
    def test_medication_flagged_even_with_high_confidence(self):
        w = warns(run([("باخد أملوديبين كل يوم", [0.99] * 4)]), "medical_term")
        self.assertEqual(w[0]["details"]["term"]["term_id"], "med_amlodipine")
        self.assertEqual((w[0]["severity"], w[0]["requires_confirmation"]), ("critical", True))
        self.assertEqual(w[0]["text"], "أملوديبين")  # original wording

    def test_multiword_terms_longest_match(self):
        ids = {w["details"]["term"]["term_id"] for w in warns(run(["بدي اعمل فحص دم شامل ووظائف الكبد"]),
                                                               "medical_term")}
        self.assertEqual(ids, {"lab_cbc", "lab_liver_function"})

    def test_questions_are_not_confirmed_conditions(self):
        q = warns(run(["عندك سكري؟"]), "medical_term")[0]
        s = warns(run(["عندي سكري"]), "medical_term")[0]
        self.assertEqual((q["details"]["statement_type"], q["severity"], q["requires_confirmation"]),
                         ("question", "info", False))
        self.assertEqual((s["details"]["statement_type"], s["severity"], s["requires_confirmation"]),
                         ("statement", "warning", True))


class FuzzyTests(unittest.TestCase):
    def test_incorrect_term_with_high_confidence(self):
        t = run([("باخد اتورفاستاتن بالليل", [0.99, 0.99, 0.99])])
        nm = warns(t, "medical_term_near_miss")
        self.assertEqual(len(nm), 1)
        self.assertEqual(nm[0]["severity"], "critical")
        self.assertEqual(nm[0]["suggestions"][0]["term_id"], "med_atorvastatin")
        self.assertGreaterEqual(nm[0]["suggestions"][0]["score"], 0.8)
        self.assertEqual(nm[0]["text"], "اتورفاستاتن")
        self.assertEqual(t["segments"][0]["text"], "باخد اتورفاستاتن بالليل")  # never replaced
        self.assertEqual(warns(t, "low_confidence"), [])

    def test_split_word_matched_as_ngram(self):
        nm = warns(run(["باخد أموكسي سيلين"]), "medical_term_near_miss")
        self.assertEqual(nm[0]["suggestions"][0]["term_id"], "med_amoxicillin")
        self.assertEqual(nm[0]["word_indices"], [1, 2])

    def test_ambiguous_medications_not_resolved(self):
        data = json.loads((ROOT / DEFAULT_LEXICON).read_text(encoding="utf-8"))
        data["entries"] += [  # two synthetic, distinct drug names one edit apart from the query
            {"id": "med_test_a", "category": "medication", "canonical": {"ar": "فلوراكسين", "en": "test-a"}},
            {"id": "med_test_b", "category": "medication", "canonical": {"ar": "فلوروكسين", "en": "test-b"}}]
        t = analyze_transcript(make_transcript(["باخد فلوركسين"]), lexicon=Lexicon(data))
        nm = warns(t, "medical_term_near_miss")[0]
        self.assertTrue(nm["details"]["ambiguous"])
        self.assertEqual({s["term_id"] for s in nm["suggestions"]}, {"med_test_a", "med_test_b"})
        self.assertEqual(nm["severity"], "critical")

    def test_threshold_configurable(self):
        t = analyze_transcript(make_transcript(["باخد اتورفاستاتن"]), GuardrailConfig(fuzzy_min_score=0.95))
        self.assertEqual(warns(t, "medical_term_near_miss"), [])

    def test_false_positive_resistance(self):
        ordinary = ["بدي اروح عالسوق اشتري خبز وحليب وبيض", "الولد بيلعب برا مع صحابه",
                    "عندي اجتماع الساعة خمسة", "الجو كتير حلو اليوم والحمدلله", "اختي ساكنة بالقدس من خمس سنين",
                    "رحت عالبنك ودفعت الفاتورة", "بكرة بنروح عند ستي بالقرية", "لما بروح عالشغل بشرب قهوة",
                    "شفت فيلم حلو مبارح بالليل", "the weather is nice and we went to the market"]
        t = run(ordinary)
        self.assertEqual(warns(t), [], [(w["type"], w["text"]) for w in warns(t)])

    def test_short_words_are_not_fuzzy_matched(self):
        self.assertEqual(warns(run(["عندي ربع ساعة"]), "medical_term_near_miss"), [])


class NegationTests(unittest.TestCase):
    def polarity(self, text, lang="ar"):
        t = run([text], lang=lang)
        neg = warns(t, "negation")
        return (neg[0]["details"]["polarity"], neg[0]["details"]["term"]["term_id"]) if neg else ("affirmed", None)

    def test_arabic_negation_cues(self):
        for text, term in [("ما عندي وجع راس", "sym_headache"), ("مش حاسس بدوخة", "sym_dizziness"),
                           ("بدون حرارة", "sym_fever"), ("ما في سعلة", "sym_cough"),
                           ("ما باخد أسبرين", "med_aspirin")]:
            with self.subTest(text=text):
                self.assertEqual(self.polarity(text), ("negated", term))

    def test_english_and_hebrew(self):
        self.assertEqual(self.polarity("I don't have a fever", "en"), ("negated", "sym_fever"))
        self.assertEqual(self.polarity("אין לי חום", "he"), ("negated", "sym_fever"))

    def test_scope_breaker(self):
        t = run(["ما عندي حرارة بس عندي سعلة"])
        self.assertEqual([w["details"]["term"]["term_id"] for w in warns(t, "negation")], ["sym_fever"])
        cough = [w for w in warns(t, "medical_term") if w["details"]["term"]["term_id"] == "sym_cough"]
        self.assertEqual(cough[0]["details"]["polarity"], "affirmed")

    def test_cue_outside_window_is_uncertain(self):
        self.assertEqual(self.polarity("ما عندي من امبارح لليوم الصبح دوخة")[0], "uncertain")

    def test_uncertainty_cue(self):
        self.assertEqual(self.polarity("يمكن عندي حرارة")[0], "uncertain")

    def test_lamma_is_not_negation(self):
        t = run(["بحس بدوخة لما بوقف"])
        self.assertEqual(warns(t, "negation"), [])

    def test_negated_medication_and_condition_are_critical(self):
        for text in ("ما باخد أسبرين", "ما عندي ضغط"):
            self.assertEqual(warns(run([text]), "negation")[0]["severity"], "critical")

    def test_negation_split_across_segments(self):
        t = run(["المريض قال انه ما", "عنده حرارة من امبارح"])
        neg = warns(t, "negation")
        self.assertEqual(len(neg), 1)
        self.assertTrue(neg[0]["details"]["cross_segment"])
        self.assertEqual(neg[0]["details"]["related_segment_ids"], ["seg_0000"])

    def test_short_negative_answer_to_question(self):
        t = run(["عندك حرارة او سعلة؟", "لا الحمدلله"])
        ans = [w for w in warns(t, "negation") if w["details"].get("statement_type") == "answer"]
        self.assertEqual(ans[0]["details"]["asked_terms"], ["sym_cough", "sym_fever"])
        self.assertEqual(ans[0]["details"]["answer_to_segment"], "seg_0000")

    def test_omitted_negation_is_not_invented(self):
        # If Whisper dropped "ما", the text reads affirmed: no negation is claimed.
        t = run(["عندي حرارة"])
        self.assertEqual(warns(t, "negation"), [])
        self.assertEqual(warns(t, "medical_term")[0]["details"]["polarity"], "affirmed")


class AllergyTests(unittest.TestCase):
    def allergy(self, segments):
        a = warns(run(segments), "allergy")
        self.assertEqual(len(a), 1)
        return a[0]

    def test_positive_medication_allergy_is_critical(self):
        a = self.allergy(["عندي حساسية من الأموكسيسيلين"])
        self.assertEqual((a["severity"], a["requires_confirmation"]), ("critical", True))
        self.assertEqual(a["details"]["allergen"]["term_id"], "med_amoxicillin")

    def test_negative_allergy_statement(self):
        a = self.allergy(["ما عندي حساسية من أي دوا"])
        self.assertEqual((a["details"]["polarity"], a["severity"]), ("negated", "warning"))
        self.assertTrue(a["details"]["generic_any"])

    def test_question_is_not_an_allergy(self):
        for text in ("عندك حساسية من أي دوا؟", "عندك حساسية من البنسلين"):
            with self.subTest(text=text):
                a = self.allergy([text])
                self.assertIn(a["details"]["statement_type"], ("question", "possible_question"))
                self.assertEqual((a["severity"], a["requires_confirmation"]), ("info", False))

    def test_uncertain_allergy(self):
        a = self.allergy(["على حسب علمي ما عندي حساسية"])
        self.assertEqual((a["details"]["polarity"], a["severity"]), ("uncertain", "warning"))

    def test_trailing_hedge_after_comma_or_in_next_segment(self):
        a = self.allergy(["ما عندي حساسية من أي دوا، على حسب علمي"])
        self.assertEqual(a["details"]["polarity"], "uncertain")
        a = self.allergy(["ما عندي حساسية من أي دوا", "على حسب علمي"])
        self.assertEqual((a["details"]["polarity"], a["details"]["related_segment_ids"]), ("uncertain", ["seg_0001"]))

    def test_leading_hedge_does_not_leak_backwards(self):
        neg = warns(run(["ما عندي حرارة، يمكن عندي سعلة"]), "negation")
        fever = [w for w in neg if w["details"]["term"]["term_id"] == "sym_fever"][0]
        self.assertEqual(fever["details"]["polarity"], "negated")

    def test_food_allergen_only_in_allergy_context(self):
        a = self.allergy(["عندي حساسية من المكسرات"])
        self.assertEqual((a["details"]["allergen"]["term_id"], a["severity"]), ("alg_nuts", "warning"))

    def test_misrecognized_allergen_gets_suggestion(self):
        a = self.allergy(["عندي حساسية من الاموكسيسلن"])
        self.assertEqual(a["severity"], "critical")
        self.assertEqual(a["details"]["allergen"]["match"], "fuzzy")
        self.assertEqual(a["suggestions"][0]["term_id"], "med_amoxicillin")

    def test_allergen_in_next_segment(self):
        a = self.allergy(["وعندي حساسية", "من البنسلين"])
        self.assertEqual(a["details"]["allergen"]["term_id"], "med_penicillin")
        self.assertEqual(a["details"]["related_segment_ids"], ["seg_0001"])


class CriticalValueTests(unittest.TestCase):
    def test_dose_unit_frequency_and_medication_link(self):
        t = run(["باخد أموكسيسيلين خمسمية ملغ تلات مرات باليوم"])
        dose, freq = crit(t, "dosage")[0], crit(t, "frequency")[0]
        self.assertEqual((dose["details"]["parsed_value"], dose["details"]["unit"], dose["details"]["unit_text"]),
                         (500, "mg", "ملغ"))
        self.assertEqual(dose["details"]["medication"]["term_id"], "med_amoxicillin")
        self.assertEqual(dose["text"], "خمسمية ملغ")
        self.assertEqual(freq["details"]["frequency"], "three_times_daily")

    def test_units_and_written_numbers(self):
        d = crit(run(["إنسولين عشرين وحدة بالليل"]), "dosage")[0]["details"]
        self.assertEqual((d["parsed_value"], d["unit"]), (20, "unit"))

    def test_number_without_unit_is_not_completed(self):
        d = crit(run(["باخد بيسوبرولول خمسة"]), "dosage")[0]["details"]
        self.assertEqual((d["parsed_value"], d["unit"], d["unit_stated"]), (5, None, False))

    def test_vitals(self):
        t = run(["حرارته كانت تمانية وتلاتين ونص", "السكر الصبح كان 180", "النبض 110",
                 "الاكسجين 93 بالمية", "الضغط كان 140 على 90"])
        self.assertEqual(crit(t, "temperature")[0]["details"]["parsed_value"], 38.5)
        self.assertEqual(crit(t, "blood_glucose")[0]["details"]["parsed_value"], 180)
        self.assertIsNone(crit(t, "blood_glucose")[0]["details"]["unit"])
        self.assertEqual(crit(t, "pulse")[0]["details"]["parsed_value"], 110)
        self.assertEqual(crit(t, "oxygen_saturation")[0]["details"]["unit"], "percent")
        bp = crit(t, "blood_pressure")[0]["details"]
        self.assertEqual((bp["systolic"], bp["diastolic"]), (140, 90))
        conditions = [w for w in warns(t, "medical_term") if w["details"]["term"]["category"] == "condition"]
        self.assertEqual(conditions, [], "a BP reading is not a hypertension diagnosis")

    def test_frequency_in_next_segment_links_previous_medication(self):
        f = crit(run(["باخد ميتفورمين خمسمية ملغ", "مرتين باليوم"]), "frequency")[0]["details"]
        self.assertEqual((f["medication"]["term_id"], f["medication_link"]), ("med_metformin", "previous_segment"))

    def test_english_attached_unit(self):
        t = run(["taking metformin 500mg twice daily"], lang="en")
        self.assertEqual(crit(t, "dosage")[0]["details"]["unit"], "mg")
        self.assertEqual(crit(t, "frequency")[0]["details"]["frequency"], "twice_daily")

    def test_decimal_split_by_whisper_into_two_words(self):
        t = make_transcript(["حرارتي كانت 37 .5"])
        w = crit(analyze_transcript(t), "temperature")
        self.assertEqual(len(w), 1)
        self.assertEqual((w[0]["details"]["parsed_value"], w[0]["text"]), (37.5, "37 .5"))

    def test_numbers_without_medical_context_ignored(self):
        self.assertEqual(warns(run(["عندي اجتماع الساعة خمسة ونص"]), "critical_value"), [])


class OutputContractTests(unittest.TestCase):
    SEGMENTS = [("مرحبا يا دكتور", [0.6, 0.9, 0.9]), "ما عندي حرارة بس عندي سعلة",
                "وعندي حساسية من البنسلين", "باخد ميتفورمين خمسمية ملغ مرتين باليوم"]

    def setUp(self):
        self.original = make_transcript(self.SEGMENTS, technical_warning=True)
        self.snapshot = copy.deepcopy(self.original)
        self.result = analyze_transcript(self.original)

    def test_input_not_mutated_and_protected_fields_kept(self):
        self.assertEqual(self.original, self.snapshot)
        self.assertEqual(self.result["review_status"], "pending_review")
        self.assertEqual(self.result["asr"], self.original["asr"])
        for a, b in zip(self.original["segments"], self.result["segments"]):
            for k in PROTECTED_SEGMENT_FIELDS:
                self.assertEqual(a[k], b[k], k)

    def test_technical_warnings_preserved(self):
        first = self.result["segments"][0]["warnings"]
        self.assertEqual(first[0], self.original["segments"][0]["warnings"][0])

    def test_schema_valid_and_required_fields(self):
        validate_transcript(self.result)
        for w in warns(self.result):
            for key in ("id", "type", "severity", "segment_id" if False else "message", "word_indices",
                        "start", "end", "text", "requires_confirmation", "review_status", "details"):
                self.assertIn(key, w)
            self.assertEqual(w["review_status"], "open")
        summary = self.result["guardrails"]["summary"]
        self.assertEqual(summary["total"], len(warns(self.result)))

    def test_idempotent_and_deduplicated(self):
        again = analyze_transcript(self.result)
        self.assertEqual(again, self.result)
        ids = [w["id"] for w in warns(again)]
        self.assertEqual(len(ids), len(set(ids)))

    def test_rerun_keeps_clinician_review_decision(self):
        t = copy.deepcopy(self.result)
        target = warns(t, "allergy")[0]
        target["review_status"] = "confirmed"
        again = analyze_transcript(t)
        self.assertEqual(warns(again, "allergy")[0]["review_status"], "confirmed")
        self.assertEqual(again["guardrails"]["summary"]["open_critical"],
                         self.result["guardrails"]["summary"]["open_critical"] - 1)

    def test_schema_rejects_incomplete_guardrail_warning(self):
        t = copy.deepcopy(self.result)
        w = warns(t)[0]
        del w["id"]
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(t)

    def test_phase1_transcript_still_valid(self):
        validate_transcript(self.original)
        require("arabic_transcripts")
        validate_transcript(json.loads(VISIT_002_TRANSCRIPT.read_text(encoding="utf-8")))

    def test_never_approves(self):
        t = copy.deepcopy(self.original)
        t["review_status"] = "in_review"
        self.assertEqual(analyze_transcript(t)["review_status"], "in_review")


class Visit002Tests(unittest.TestCase):
    """Saved Whisper Turbo transcript of synthetic visit_002 (read-only)."""

    @classmethod
    def setUpClass(cls):
        require("arabic_transcripts")
        cls.digest = hashlib.sha256(VISIT_002_TRANSCRIPT.read_bytes()).hexdigest()
        cls.t = analyze_transcript(json.loads(VISIT_002_TRANSCRIPT.read_text(encoding="utf-8")))

    def test_original_file_untouched(self):
        self.assertEqual(hashlib.sha256(VISIT_002_TRANSCRIPT.read_bytes()).hexdigest(), self.digest)

    def test_key_clinical_items_flagged(self):
        neg = {w["details"]["term"]["term_id"]: w["severity"] for w in warns(self.t, "negation") if "term" in w["details"]}
        self.assertEqual(neg.get("cond_hypertension"), "critical")
        self.assertIn("sym_diarrhea", neg)
        allergy = [w for w in warns(self.t, "allergy") if w["details"]["statement_type"] == "statement"][0]
        self.assertEqual((allergy["severity"], allergy["suggestions"][0]["term_id"]), ("critical", "med_penicillin"))
        self.assertEqual(crit(self.t, "blood_glucose")[0]["details"]["parsed_value"], 220)
        self.assertEqual(crit(self.t, "temperature")[0]["details"]["parsed_value"], 37.5)
        dose = crit(self.t, "dosage")[0]["details"]
        self.assertEqual((dose["parsed_value"], dose["unit"], dose["medication"]["term_id"]), (500, "mg", "med_metformin"))


class FileAndPipelineTests(unittest.TestCase):
    def test_analyze_file_refuses_overwrite_and_same_path(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "t.json"
            src.write_text(json.dumps(make_transcript(["ما عندي حرارة"]), ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                analyze_file(src, src)
            out = Path(d) / "out.json"
            analyze_file(src, out)
            with self.assertRaises(FileExistsError):
                analyze_file(src, out)

    def test_optional_pipeline_step(self):
        import asr_engine
        from transcribe import transcribe_file

        def fake_transcribe(model, audio, **opts):
            text = "ما عندي حرارة"
            return {"text": " " + text, "language": "ar", "segments": [{
                "id": 0, "seek": 0, "start": 0.0, "end": 0.9, "text": " " + text, "tokens": [],
                "temperature": 0.0, "avg_logprob": -0.2, "compression_ratio": 1.0, "no_speech_prob": 0.0,
                "words": [{"word": " " + w, "start": k * 0.3, "end": (k + 1) * 0.3, "probability": 0.9}
                          for k, w in enumerate(text.split())]}]}

        asr_engine.clear_model_cache()
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "a.wav"
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
                w.writeframes(b"\x00\x00" * 16000)
            engine = asr_engine.WhisperEngine(asr_engine.EngineConfig(device="cpu", language="ar"),
                                              load_model_fn=lambda *a, **k: object(), transcribe_fn=fake_transcribe)
            plain = transcribe_file(wav, "enc_1", engine=engine)
            guarded = transcribe_file(wav, "enc_1", engine=engine, guardrails=True)
        asr_engine.clear_model_cache()
        self.assertNotIn("guardrails", plain)
        self.assertEqual(guarded["guardrails"]["summary"]["by_type"].get("negation"), 1)
        self.assertEqual(guarded["segments"][0]["text"], plain["segments"][0]["text"])


if __name__ == "__main__":
    unittest.main()
