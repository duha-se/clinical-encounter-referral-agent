"""Phase 6: clinical context in the medical guardrails and the evaluator.

Issues found in the visit_003 evaluation, each tested with positive, negative, ambiguous and edge cases:
  1. numbers: duration vs measurement vs dose vs frequency vs clock time
  2. a measurement keyword must not hide conditions elsewhere in the sentence
  3. temporal / comparative "ما" ("قبل ما" = before) is not a negation; "بعد ما" is ambiguous
  4. a possibly misrecognized negation ("وأنا" for "ولا") makes the finding uncertain, never corrected
  5. new lexicon terms: tingling, numbness, difficulty urinating, weakness (ar / he / en)
  6. the evaluator detects a lost negation at the aligned place (evaluate.negation_lost)
  7. regression: the three stored visits (guardrails on the reference text and on the stored Whisper output)

Sentences are synthetic and written for these tests (not copied from the visits); no Whisper model is run.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import evaluate_guardrails as eg  # noqa: E402
from evaluate import evaluate_terms, finding_core, negation_lost  # noqa: E402
from guardrails import GUARDRAILS_VERSION, Lexicon, analyze_transcript, cue_role, norm, tokenize  # noqa: E402
from tests.local_data import require  # noqa: E402
from tests.test_guardrails import make_transcript, run  # noqa: E402
from text_normalization import DEFAULT_CONFIG, normalize_arabic  # noqa: E402

AFF, NEG, UNC = "affirmed", "negated", "uncertain"


def guard(t: dict, seg: int = 0) -> list[dict]:
    return [w for w in t["segments"][seg]["warnings"] if w.get("source") == "guardrails"]


def polarities(text: str, lang: str = "ar") -> dict[str, set[str]]:
    """term id (or allergy:<id>) -> polarities reported for it."""
    out: dict[str, set[str]] = {}
    for w in guard(run([text], lang=lang)):
        d = w.get("details") or {}
        if w["type"] == "allergy":
            key = "allergy:" + str((d.get("allergen") or d.get("term") or {}).get("term_id"))
        elif d.get("term"):
            key = d["term"]["term_id"]
        else:
            continue
        if d.get("polarity") not in (None, "not_assessed"):
            out.setdefault(key, set()).add(d["polarity"])
    return out


def values(text: str, lang: str = "ar") -> list[dict]:
    return [w for w in guard(run([text], lang=lang)) if w["type"] == "critical_value"]


def categories(text: str, lang: str = "ar") -> list[str]:
    return [w["details"]["category"] for w in values(text, lang)]


# --------------------------------------------------------------------------- #
# 1-2. Numbers
# --------------------------------------------------------------------------- #
class NumberRoleTests(unittest.TestCase):
    def test_disease_duration_is_not_a_measurement(self):
        for text in ("عندي ضغط من 3 سنين", "عندي ضغط من تلات سنين", "الضغط عندي من سنتين وخمس شهور",
                     "السكر عندي من خمس سنين", "صارلي 4 أيام بحس بوجع", "عندي ربو من 10 سنوات"):
            with self.subTest(text):
                self.assertEqual(values(text), [])

    def test_duration_in_hebrew_and_english(self):
        self.assertEqual(values("I have had high blood pressure for 3 years", "en"), [])
        self.assertEqual(values("blood pressure for 2 weeks", "en"), [])
        self.assertEqual(values("יש לי לחץ דם 3 שנים", "he"), [])

    def test_real_measurements_are_still_critical(self):
        cases = {"ضغطي 140 على 90": "blood_pressure", "الضغط كان 150": "blood_pressure",
                 "السكر الصبح كان ميتين وعشرين": "blood_glucose", "حرارته 38.5": "temperature",
                 "النبض 110": "pulse", "blood pressure 150 over 95": "blood_pressure"}
        for text, cat in cases.items():
            with self.subTest(text):
                vals = values(text, "en" if text.isascii() else "ar")
                self.assertEqual([v["details"]["category"] for v in vals], [cat])
                self.assertEqual(vals[0]["severity"], "critical")
                self.assertTrue(vals[0]["requires_confirmation"])
        bp = values("ضغطي 140 على 90")[0]["details"]
        self.assertEqual((bp["systolic"], bp["diastolic"]), (140, 90))

    def test_duration_and_measurement_in_one_sentence(self):
        self.assertEqual(categories("حرارتي من يومين 39"), ["temperature"])
        self.assertEqual(categories("عندي سكري من 5 سنين والسكر اليوم كان 250"), ["blood_glucose"])
        glucose = values("عندي سكري من 5 سنين والسكر اليوم كان 250")[0]["details"]
        self.assertEqual(glucose["parsed_value"], 250)

    def test_clock_time_is_not_a_measurement(self):
        self.assertEqual(categories("السكر الساعة 8 كان 180"), ["blood_glucose"])
        self.assertEqual(values("السكر الساعة 8 كان 180")[0]["details"]["parsed_value"], 180)
        self.assertEqual(values("الساعة 7 الصبح باخد الدوا"), [])

    def test_keyword_in_another_clause_does_not_make_a_reading(self):
        # "but" separates the clauses: the later number is not a glucose / pressure value
        self.assertEqual(values("ما عندي سكري بس عندي ربو من 3 سنين"), [])
        self.assertEqual(values("فحصت السكر بس الدكتور قال 3 أسابيع"), [])

    def test_conditions_near_a_number_are_not_hidden(self):
        p = polarities("ما عندي سكري بس عندي ضغط من 3 سنين")
        self.assertEqual(p.get("cond_diabetes"), {NEG})
        self.assertEqual(p.get("cond_hypertension"), {AFF})
        self.assertEqual(values("ما عندي سكري بس عندي ضغط من 3 سنين"), [])

    def test_only_the_reading_keyword_is_not_a_condition(self):
        # "ضغطي 140": the word is the measured quantity, not a diagnosis of hypertension ...
        self.assertNotIn("cond_hypertension", polarities("ضغطي 140"))
        # ... but a condition said before the reading is still reported
        self.assertEqual(polarities("عندي سكري وضغطي اليوم 160").get("cond_diabetes"), {AFF})

    def test_dose_and_frequency_are_separate(self):
        vals = values("باخد ميتفورمين 500 مليغرام مرتين باليوم")
        self.assertEqual(sorted(v["details"]["category"] for v in vals), ["dosage", "frequency"])
        dose = next(v for v in vals if v["details"]["category"] == "dosage")["details"]
        self.assertEqual((dose["parsed_value"], dose["unit"]), (500, "mg"))
        self.assertEqual(dose["medication"]["term_id"], "med_metformin")

    def test_dosing_interval_is_a_frequency_not_a_dose(self):
        for text, n in (("باخد باراسيتامول 500 مليغرام كل 6 ساعات", 6), ("بوخد أموكسيسيلين كل 4 ساعات", 4),
                        ("take ibuprofen every 6 hours", 6)):
            with self.subTest(text):
                vals = values(text, "en" if text.isascii() else "ar")
                interval = [v for v in vals if v["details"].get("frequency") == "interval"]
                self.assertEqual(len(interval), 1)
                self.assertEqual(interval[0]["details"]["interval_value"], n)
                self.assertEqual(interval[0]["severity"], "warning")
                self.assertTrue(interval[0]["details"]["medication"])
                self.assertFalse([v for v in vals if v["details"]["category"] == "dosage" and v["details"]["parsed_value"] == n])

    def test_fixed_frequency_phrases_unchanged(self):
        vals = values("باخد الدوا كل 8 ساعات")
        self.assertEqual([v["details"]["frequency"] for v in vals], ["every_8h"])

    def test_duration_of_a_medication_is_not_a_dose(self):
        self.assertEqual(values("باخد أملوديبين من 5 سنين"), [])
        # without a time unit a bare number next to a medication is still a dose without unit
        vals = values("باخد أملوديبين 5")
        self.assertEqual([v["details"]["category"] for v in vals], ["dosage"])
        self.assertFalse(vals[0]["details"]["unit_stated"])

    def test_per_day_is_not_a_duration(self):
        # "باليوم" (per day) carries a proclitic: it is not the time unit "يوم"
        vals = values("بوخد 2 حبة باليوم")
        self.assertIn("dosage", [v["details"]["category"] for v in vals])


# --------------------------------------------------------------------------- #
# 3. Negation in context
# --------------------------------------------------------------------------- #
class ContextualNegationTests(unittest.TestCase):
    def test_temporal_ma_is_not_a_negation(self):
        for text in ("قبل ما يبلش الوجع كنت منيح", "كل ما بمشي بيجيني وجع", "زي ما قلتلك عندي سكري",
                     "من يوم ما بلش الغثيان وأنا تعبان", "أول ما صحيت حسيت بدوخة"):
            with self.subTest(text):
                p = polarities(text)
                self.assertTrue(p, "the finding must still be reported")
                self.assertNotIn(NEG, set().union(*p.values()))

    def test_after_ma_is_uncertain(self):
        t = run(["بعد ما أخدت الدوا خف الوجع"])
        notes = [w["details"].get("scope_note") or "" for w in guard(t) if w["type"] == "negation"]
        self.assertTrue(any("not yet" in n for n in notes))
        self.assertNotIn(NEG, set().union(*polarities("بعد ما أخدت الدوا خف الوجع").values()))

    def test_real_negations_are_unchanged(self):
        cases = {"ما عندي وجع": {"sym_pain": NEG}, "ما بحس بغثيان": {"sym_nausea": NEG},
                 "لا ما عندي حرارة": {"sym_fever": NEG}, "اليوم ما عندي حرارة": {"sym_fever": NEG},
                 "قبل يومين ما كان عندي حرارة": {"sym_fever": NEG}}  # 'قبل' not directly before 'ما'
        for text, want in cases.items():
            with self.subTest(text):
                p = polarities(text)
                for term, pol in want.items():
                    self.assertEqual(p.get(term), {pol}, p)

    def test_cue_role(self):
        lex = Lexicon.load()

        def role(text, at):
            toks = tokenize(0, make_transcript([text])["segments"][0]).tokens
            return cue_role(toks, at, ("ما",), lex)
        self.assertEqual(role("قبل ما يبلش", 1), "conjunction")
        self.assertEqual(role("وقبل ما يبلش", 1), "conjunction")
        self.assertEqual(role("بعد ما اخدت", 1), "ambiguous")
        self.assertEqual(role("انا ما بحس", 1), "negation")
        self.assertEqual(role("ما بحس", 0), "negation")

    def test_multiple_conditions_in_one_sentence(self):
        cases = {"ما عندي سكري بس عندي ضغط": {"cond_diabetes": NEG, "cond_hypertension": AFF},
                 "عندي سكري بس ما عندي ضغط": {"cond_diabetes": AFF, "cond_hypertension": NEG},
                 "ما عندي سكري ولا ضغط": {"cond_diabetes": NEG, "cond_hypertension": NEG},
                 "عندي سكري وضغط": {"cond_diabetes": AFF, "cond_hypertension": AFF}}
        for text, want in cases.items():
            with self.subTest(text):
                p = polarities(text)
                for term, pol in want.items():
                    self.assertEqual(p.get(term), {pol}, p)

    def test_two_allergies_in_one_sentence_are_not_confused(self):
        p = polarities("آه عندي حساسية من الأسبرين بس ما عندي حساسية من البنسلين")
        self.assertEqual(p.get("allergy:med_aspirin"), {AFF})
        self.assertEqual(p.get("allergy:med_penicillin"), {NEG})
        p = polarities("ما عندي حساسية من البنسلين بس عندي حساسية من الأسبرين")
        self.assertEqual(p.get("allergy:med_aspirin"), {AFF})
        self.assertEqual(p.get("allergy:med_penicillin"), {NEG})


# --------------------------------------------------------------------------- #
# 4. Possibly misrecognized negation
# --------------------------------------------------------------------------- #
class MisheardNegationTests(unittest.TestCase):
    def test_lookalike_after_a_negation_is_uncertain_and_required(self):
        text = "ما عندي حرارة وأنا صعوبة بالتبول"
        t = run([text])
        neg = [w for w in guard(t) if w["type"] == "negation"
               and w["details"]["term"]["term_id"] == "sym_urinary_difficulty"]
        self.assertEqual(len(neg), 1)
        self.assertEqual(neg[0]["details"]["polarity"], UNC)
        self.assertTrue(neg[0]["requires_confirmation"])
        self.assertIn("misrecognized negation", neg[0]["details"]["scope_note"])
        self.assertEqual(neg[0]["text"], "وأنا صعوبة بالتبول")  # the speaker's words, not a correction
        self.assertEqual(t["segments"][0]["text"], text)  # the transcript itself is untouched
        self.assertEqual(polarities(text).get("sym_fever"), {NEG})

    def test_after_a_negative_answer(self):
        self.assertEqual(polarities("لا، وأنا تنميل").get("sym_paresthesia"), {UNC})

    def test_no_flag_without_an_earlier_negation_or_with_a_predicate(self):
        self.assertEqual(polarities("وأنا عندي صعوبة بالتبول").get("sym_urinary_difficulty"), {AFF})
        self.assertEqual(polarities("ما عندي حرارة وأنا عندي صعوبة بالتبول").get("sym_urinary_difficulty"), {AFF})
        self.assertEqual(polarities("عندي حرارة وأنا بحس بدوخة").get("sym_dizziness"), {AFF})

    def test_correct_negation_stays_negated(self):
        self.assertEqual(polarities("ما عندي حرارة ولا صعوبة بالتبول").get("sym_urinary_difficulty"), {NEG})

    def test_hebrew_lookalike(self):
        self.assertEqual(polarities("אין לי חום לו בחילה", "he").get("sym_nausea"), {UNC})
        self.assertEqual(polarities("אין לי חום ולא בחילה", "he").get("sym_nausea"), {NEG})


# --------------------------------------------------------------------------- #
# 5. New lexicon terms
# --------------------------------------------------------------------------- #
class NewTermTests(unittest.TestCase):
    def test_detected_in_three_languages(self):
        cases = [("ar", "عندي تنميل بإيدي", "sym_paresthesia"), ("ar", "حاسس بخدر برجلي", "sym_numbness"),
                 ("ar", "عندي صعوبة في التبول", "sym_urinary_difficulty"), ("ar", "عنده احتباس البول", "sym_urinary_difficulty"),
                 ("ar", "عندي ضعف عام", "sym_weakness"), ("ar", "حاسة بوهن", "sym_weakness"),
                 ("en", "I have tingling in my hands", "sym_paresthesia"), ("en", "some numbness in the leg", "sym_numbness"),
                 ("en", "difficulty urinating since Monday", "sym_urinary_difficulty"), ("en", "general weakness", "sym_weakness"),
                 ("he", "יש לי עקצוץ ביד", "sym_paresthesia"), ("he", "יש לי חוסר תחושה", "sym_numbness"),
                 ("he", "יש לי חולשה", "sym_weakness"), ("he", "יש לי קושי במתן שתן", "sym_urinary_difficulty")]
        for lang, text, term in cases:
            with self.subTest(text):
                self.assertEqual(polarities(text, lang).get(term), {AFF})

    def test_negated(self):
        p = polarities("لا ما عندي تنميل ولا خدر")
        self.assertEqual((p.get("sym_paresthesia"), p.get("sym_numbness")), ({NEG}, {NEG}))
        self.assertEqual(polarities("no numbness or tingling", "en").get("sym_paresthesia"), {NEG})

    def test_question_is_marked_as_question(self):
        t = run(["عندك تنميل أو صعوبة بالتبول؟"])
        found = [w for w in guard(t) if (w["details"].get("term") or {}).get("term_id") in
                 ("sym_paresthesia", "sym_urinary_difficulty")]
        self.assertEqual(len(found), 2)
        self.assertTrue(all(w["details"]["statement_type"] == "question" and w["severity"] == "info" for w in found))

    def test_not_confused_with_painful_urination(self):
        p = polarities("عندي حرقة بالبول")
        self.assertIn("sym_dysuria", p)
        self.assertNotIn("sym_urinary_difficulty", p)

    def test_lexicon_version_and_entries(self):
        lex = Lexicon.load()
        # 0.3.0 entries must still be present in later versions (lexicon 0.4.0 / guardrails 0.5.0 added to them)
        self.assertEqual(lex.version, "0.4.0")
        self.assertEqual(GUARDRAILS_VERSION, "0.5.0")
        for term in ("sym_paresthesia", "sym_numbness", "sym_urinary_difficulty", "sym_weakness"):
            self.assertEqual(lex.category(term), "symptom")
        self.assertIn(("سنين",), lex.time_units)
        self.assertNotIn(("باليوم",), lex.time_units)
        self.assertEqual(lex.soundalikes[norm("وأنا")], "ولا")


# --------------------------------------------------------------------------- #
# 6. Evaluator: lost negation
# --------------------------------------------------------------------------- #
def n(s: str) -> str:
    return normalize_arabic(s, DEFAULT_CONFIG)


class LostNegationEvaluationTests(unittest.TestCase):
    TERM = {"id": "neg_x", "category": "negation", "reference": "ولا ضيق بالنفس", "variants": ["ولا ضيق نفس"]}
    REF = "عندك سعلة او ضيق بالنفس لا ما عندي سعلة ولا ضيق بالنفس"

    def status(self, hyp: str, term: dict | None = None, ref: str | None = REF) -> tuple:
        res = evaluate_terms([term or self.TERM], n(hyp), DEFAULT_CONFIG, n(ref) if ref else None)[0]
        return res["status"], res["note"]

    def test_lost_negation_is_a_meaning_change(self):
        hyp = "عندك سعلة او ضيق بالنفس لا ما عندي سعلة وانا ضيق بالنفس"
        status, note = self.status(hyp)
        self.assertEqual(status, "meaning_changed")
        self.assertIn("negation lost", note)

    def test_kept_negation_in_other_words_is_not_a_meaning_change(self):
        self.assertEqual(self.status("عندك سعلة او ضيق بالنفس لا ما عندي سعلة وما في ضيق بالنفس")[0], "missing")

    def test_deleted_finding_is_missing_not_changed(self):
        self.assertEqual(self.status("عندك سعلة او ضيق بالنفس لا ما عندي سعلة")[0], "missing")

    def test_same_words_in_the_question_are_not_used(self):
        # the finding is garbled at its own place; "ضيق بالنفس" only remains in the doctor's question
        self.assertEqual(self.status("عندك سعلة او ضيق بالنفس لا ما عندي سعلة ولا ضيق بالنفص")[0], "missing")

    def test_exact_and_variant_unchanged(self):
        self.assertEqual(self.status(self.REF)[0], "exact")
        self.assertEqual(self.status("لا ما عندي سعلة ولا ضيق نفس")[0], "variant")

    def test_without_reference_behaves_as_before(self):
        hyp = "عندك سعلة او ضيق بالنفس لا ما عندي سعلة وانا ضيق بالنفس"
        self.assertEqual(self.status(hyp, ref=None)[0], "missing")

    def test_only_negation_terms(self):
        positive = {"id": "sym", "category": "symptom", "reference": "ضيق بالنفس", "polarity": "positive"}
        self.assertEqual(self.status("كلام اخر", positive)[0], "missing")

    def test_finding_core(self):
        self.assertEqual(finding_core({"reference": "ولا صعوبة بالتبول"}, n), n("صعوبة بالتبول").split())
        self.assertEqual(finding_core({"reference": "ما عندي سكري"}, n), ["عندي", "سكري"])
        self.assertEqual(finding_core({"reference": "ما استفرغت"}, n), ["استفرغت"])
        self.assertEqual(finding_core({"reference": "سكري"}, n), [])
        self.assertEqual(finding_core({"reference": "ما عندي x", "core": "x"}, n), ["x"])

    def test_negation_lost_helper(self):
        ref, hyp = n("ما عندي سكري").split(), n("عندي سكري").split()
        self.assertEqual(negation_lost({"reference": "ما عندي سكري"}, ref, hyp, n), "عندي سكري")
        self.assertIsNone(negation_lost({"reference": "ما عندي سكري"}, ref, n("ما عندي سكري").split(), n))


# --------------------------------------------------------------------------- #
# 7. Regression on the stored visits (no Whisper run)
# --------------------------------------------------------------------------- #
class StoredVisitRegressionTests(unittest.TestCase):
    BEFORE = ROOT / "transcription" / "results" / "guardrails" / "before_phase6_v0.3.0.json"

    @classmethod
    def setUpClass(cls):
        require("arabic_visits")
        cls.report = eg.run(list(eg.VISITS), "whisper_turbo", "sentence")

    def test_expected_clinical_findings_on_the_reference_text(self):
        for visit, modes in self.report["visits"].items():
            with self.subTest(visit):
                bad = [e for e in modes["reference"]["expectations"] if not e["ok"]]
                self.assertEqual(bad, [])
                self.assertTrue(modes["reference"]["expectations"])

    @unittest.skipUnless(BEFORE.exists(), "before snapshot not present")
    def test_visit_001_and_002_warnings_unchanged(self):
        before = json.loads(self.BEFORE.read_text(encoding="utf-8"))
        for visit in ("visit_001", "visit_002"):
            for mode in ("asr", "reference"):
                with self.subTest(f"{visit} {mode}"):
                    old = {eg._key(r) for r in before["visits"][visit][mode]["warnings"]}
                    new = {eg._key(r) for r in self.report["visits"][visit][mode]["warnings"]}
                    self.assertEqual(new, old)

    def test_visit_003_asr_findings(self):
        rows = self.report["visits"]["visit_003"]["asr"]["warnings"]
        by = lambda term: {r["polarity"] for r in rows if r["term_id"] == term}  # noqa: E731
        self.assertIn(NEG, by("cond_diabetes"))
        self.assertIn(AFF, by("cond_hypertension"))
        self.assertEqual(by("value:blood_pressure"), set())
        self.assertIn(UNC, by("sym_urinary_difficulty"))  # "وأنا صعوبة بالتبول" in the Whisper output
        self.assertNotIn(NEG, by("sym_pain"))
        self.assertIn(NEG, by("med_penicillin"))
        self.assertIn(AFF, by("med_ibuprofen"))

    def test_original_text_preserved(self):
        t = eg.asr_transcript("visit_003", "whisper_turbo", "sentence")
        out = analyze_transcript(t)
        self.assertEqual([s["text"] for s in out["segments"]], [s["text"] for s in t["segments"]])
        self.assertEqual(out["asr"]["raw_text"], t["asr"]["raw_text"])


if __name__ == "__main__":
    unittest.main()
