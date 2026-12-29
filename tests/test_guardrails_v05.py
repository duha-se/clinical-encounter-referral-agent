"""Guardrails 0.5.0 / lexicon 0.4.0: English and Hebrew generalization, written as NEW sentences.

None of these sentences is taken from the evaluation transcripts (PriMock57 visits, Hebrew scenarios, Arabic
visits); they test the same phenomena independently. Arabic cases check that Arabic behaviour is preserved,
including the regression found during development ("helping my brother ... then the pain started").
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "transcription"))

import guardrails as g  # noqa: E402
from guardrails import analyze_transcript  # noqa: E402
from tests.test_guardrails import make_transcript, warns  # noqa: E402
from transcript_validation import validate_transcript  # noqa: E402

AFF, NEG, UNC, OTHER = "affirmed", "negated", "uncertain", "other_person"


def run(segments, lang):
    t = analyze_transcript(make_transcript(segments, lang=lang))
    validate_transcript(t)
    return t


def findings(t) -> dict[str, tuple[str, str]]:
    """term id -> (polarity, experiencer); allergies as allergy:<allergen>."""
    out = {}
    for s in t["segments"]:
        for w in s["warnings"]:
            d = w["details"]
            if w["type"] == "allergy":
                out["allergy:" + ((d.get("allergen") or {}).get("term_id") or "none")] = (d["polarity"], d["experiencer"])
            elif w["type"] in ("negation", "medical_term") and "term" in d and d["polarity"] != "not_assessed":
                out[d["term"]["term_id"]] = (d["polarity"], d["experiencer"])
    return out


def values(t, category):
    return [w["details"].get("parsed_value") for w in warns(t, "critical_value") if w["details"]["category"] == category]


class FamilyHistoryTests(unittest.TestCase):
    def test_english_relative_is_not_the_patient(self):
        f = findings(run(["My brother has asthma."], "en"))
        self.assertEqual(f["cond_asthma"], (AFF, "other_person"))

    def test_english_first_person_takes_the_finding_back(self):
        f = findings(run(["My sister takes metformin and I have asthma."], "en"))
        self.assertEqual(f["med_metformin"][1], "other_person")
        self.assertEqual(f["cond_asthma"][1], "patient")

    def test_english_relative_as_object_of_a_new_clause(self):
        f = findings(run(["I drove my father to the clinic and then the cough started."], "en"))
        self.assertEqual(f["sym_cough"], (AFF, "patient"))

    def test_hebrew_relative_with_prefix_and_short_word(self):
        f = findings(run(["לסבתא שלי יש אסתמה."], "he"))
        self.assertEqual(f["cond_asthma"], (AFF, "other_person"))
        f = findings(run(["ולאח שלי יש סוכרת."], "he"))
        self.assertEqual(f["cond_diabetes"][1], "other_person")

    def test_hebrew_relative_allergy(self):
        f = findings(run(["לאמא שלו יש אלרגיה לאספירין."], "he"))
        self.assertEqual(f["allergy:med_aspirin"][1], "other_person")

    def test_arabic_relative_and_regression_case(self):
        self.assertEqual(findings(run(["أبوي عنده سكري."], "ar"))["cond_diabetes"][1], "other_person")
        # the relative is an object; the pain that follows "and since then" is the patient's
        f = findings(run(["رحت مع أمي على السوق ومن يومها بلش الوجع."], "ar"))
        self.assertEqual(f["sym_pain"], (AFF, "patient"))

    def test_experiencer_reaches_the_documentation_handoff_fields(self):
        t = run(["My brother has asthma."], "en")
        w = next(w for w in warns(t) if (w["details"].get("term") or {}).get("term_id") == "cond_asthma")
        self.assertIn("another person", w["message"])
        self.assertEqual(w["details"]["experiencer_cue"], "my brother")


class NegationAndUncertaintyTests(unittest.TestCase):
    def test_hebrew_verbal_negation(self):
        self.assertEqual(findings(run(["לא היו לי הקאות בכלל."], "he"))["sym_vomiting"][0], NEG)
        self.assertEqual(findings(run(["היא לא הקיאה."], "he"))["sym_vomiting"][0], NEG)

    def test_hebrew_negation_after_the_term(self):
        self.assertEqual(findings(run(["בחילה לא."], "he"))["sym_nausea"][0], NEG)
        self.assertEqual(findings(run(["שיעול אין."], "he"))["sym_cough"][0], NEG)

    def test_hebrew_term_then_negation_inside_a_longer_clause_is_not_forced(self):
        # "שיעול לא היה חזק" is not a denial of cough: only a clause-final bare negation counts
        self.assertNotEqual(findings(run(["שיעול לא היה חזק."], "he"))["sym_cough"][0], NEG)

    def test_resolved_finding_is_not_current(self):
        self.assertEqual(findings(run(["היה לי חום, אבל כבר לא."], "he"))["sym_fever"][0], UNC)
        self.assertEqual(findings(run(["I had a cough, but not anymore."], "en"))["sym_cough"][0], UNC)

    def test_conditional_instruction_is_not_a_finding(self):
        self.assertEqual(findings(run(["If you get a fever, call us."], "en"))["sym_fever"][0], UNC)
        self.assertEqual(findings(run(["אם יש בחילה, תתקשרו."], "he"))["sym_nausea"][0], UNC)

    def test_disfluent_comma_after_any(self):
        self.assertEqual(findings(run(["I haven't had any, cough."], "en"))["sym_cough"][0], NEG)

    def test_hedged_english_symptom_is_detected(self):
        self.assertEqual(findings(run(["I feel a bit short of breath."], "en"))["sym_dyspnea"][0], AFF)

    def test_arabic_negation_unchanged(self):
        self.assertEqual(findings(run(["ما عندي حرارة."], "ar"))["sym_fever"][0], NEG)


class NumberTests(unittest.TestCase):
    def test_hebrew_dose_in_words(self):
        self.assertEqual(values(run(["קיבלתי שלוש מאות עשרים וחמישה מיליגרם."], "he"), "dosage"), [325])
        self.assertEqual(values(run(["הוא לוקח שבע וחצי מיליליטר."], "he"), "dosage"), [7.5])
        self.assertEqual(values(run(["להוריד משלושים מיליגרם לעשרים מיליגרם."], "he"), "dosage"), [30, 20])

    def test_hebrew_vital_with_teen_and_article(self):
        self.assertEqual(values(run(["הדופק מאה ושתים עשרה."], "he"), "pulse"), [112])

    def test_english_compound_and_answer_to_a_question(self):
        t = run(["What was the temperature?", "Um, thirty eight point five."], "en")
        self.assertEqual(values(t, "temperature"), [38.5])

    def test_english_frequency_four_times_a_day(self):
        t = run(["Take two tablets four times a day."], "en")
        self.assertTrue([w for w in warns(t, "critical_value") if w["details"]["category"] == "frequency"])

    def test_number_words_are_not_joined_wrongly(self):
        lex = g.Lexicon.load()
        for text, want in (("seven thirty", 7), ("two three days", 2), ("עשרים ושלוש", 23)):
            toks = g.tokenize(0, {"id": "s", "text": text, "words": [], "start": 0, "end": 1,
                                  "corrected": False, "original_text": text, "warnings": []}).tokens
            self.assertEqual(g.parse_number(toks, 0, lex)[0], want, text)

    def test_arabic_numbers_unchanged(self):
        self.assertEqual(values(run(["باخد خمسة وعشرين ملغ."], "ar"), "dosage"), [25])


class HebrewTermFormTests(unittest.TestCase):
    def test_stacked_prefixes_and_article_on_second_word(self):
        self.assertIn("med_metformin", findings(run(["ושהמטפורמין עוזר?"], "he")) | {
            (w["details"].get("term") or {}).get("term_id"): 1 for w in warns(run(["ושהמטפורמין עוזר?"], "he"))})
        ids = {(w["details"].get("term") or {}).get("term_id") for w in warns(run(["בדקנו את ההמוגלובין המסוכרר."], "he"))}
        self.assertIn("lab_hba1c", ids)

    def test_common_words_are_not_near_misses(self):
        t = run(["קמתי בלילה ואתמול הלכתי לעבודה."], "he")
        self.assertEqual(warns(t, "medical_term_near_miss"), [])

    def test_term_split_by_asr_is_found(self):
        t = run(["יש לי אלרגיה לפני צילין."], "he")
        self.assertIn("allergy:med_penicillin", findings(t))

    def test_lo_homophone_is_flagged(self):
        t = run(["לדוד שלא יש סוכרת."], "he")
        self.assertTrue([w for w in warns(t, "negation") if w["details"].get("reason") == "hebrew_lo_homophone"])
        t = run(["אין לי סוכרת."], "he")  # normal Hebrew: nothing
        self.assertFalse([w for w in warns(t, "negation") if w["details"].get("reason") == "hebrew_lo_homophone"])


class HallucinationTests(unittest.TestCase):
    def test_repeated_dose_with_another_number_is_critical(self):
        t = run(["Take 2 tablets a day.", "OK.", "And take 3 tablets a day."], "en")
        w = [w for w in warns(t, "possible_hallucination") if w["details"]["reason"] == "repeated_text"]
        self.assertEqual(len(w), 1)
        self.assertEqual((w[0]["severity"], w[0]["details"]["conflicting_numbers"]), ("critical", True))

    def test_identical_medical_repeat_is_a_warning(self):
        t = run(["Take 2 tablets a day.", "Take 2 tablets a day."], "en")
        w = [w for w in warns(t, "possible_hallucination") if w["details"]["reason"] == "repeated_text"]
        self.assertEqual([x["severity"] for x in w], ["warning"])

    def test_non_medical_repeat_is_not_flagged(self):
        t = run(["How are you today?", "How are you today?"], "en")
        self.assertEqual(warns(t, "possible_hallucination"), [])

    def test_zero_duration_text(self):
        t = make_transcript(["Any allergies?", "No."], lang="en")
        s = t["segments"][1]
        s["end"] = s["start"]
        for w in s["words"]:
            w["start"] = w["end"] = s["start"]
        t = analyze_transcript(t)
        w = [w for w in warns(t, "possible_hallucination") if w["details"]["reason"] == "zero_duration_text"]
        self.assertEqual([(x["severity"], x["requires_confirmation"]) for x in w], [("warning", True)])

    def test_zero_duration_filler_is_info_only(self):
        t = make_transcript(["Uh,", "I have a cough."], lang="en")
        s = t["segments"][0]
        s["end"] = s["start"]
        for w in s["words"]:
            w["start"] = w["end"] = s["start"]
        t = analyze_transcript(t)
        w = [w for w in warns(t, "possible_hallucination") if w["details"]["reason"] == "zero_duration_text"]
        self.assertEqual([(x["severity"], x["requires_confirmation"]) for x in w], [("info", False)])

    def test_review_kinds(self):
        from review_flow import warning_kind
        self.assertEqual(warning_kind({"type": "possible_hallucination", "details": {"reason": "repeated_text"}}), "repeat")
        self.assertEqual(warning_kind({"type": "possible_hallucination", "details": {"reason": "zero_duration_text"}}), "no_time")
        self.assertEqual(warning_kind({"type": "possible_hallucination", "details": {}}), "no_voice")


class VersionTests(unittest.TestCase):
    def test_versions(self):
        self.assertEqual(g.GUARDRAILS_VERSION, "0.5.0")
        self.assertEqual(g.Lexicon.load().version, "0.4.0")


if __name__ == "__main__":
    unittest.main()
