"""Negation scope, uncertainty and statement type in Arabic, English and Hebrew, and the safe export of findings.

Each case lists the polarity expected for every term in the text. "uncertain" is the required answer when
the wording allows two readings. Sentences are synthetic; no Whisper model is used.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import json  # noqa: E402

from guardrails import analyze_transcript  # noqa: E402
from review import ReviewSession, approve, build_documentation_input, export_approved  # noqa: E402
from review.session import is_blocking  # noqa: E402
from tests.test_guardrails import make_transcript, run  # noqa: E402

AFF, NEG, UNC = "affirmed", "negated", "uncertain"
BP, DM, WAR, MET = "cond_hypertension", "cond_diabetes", "med_warfarin", "med_metformin"
PEN, ASP = "allergy:med_penicillin", "allergy:med_aspirin"


def polarities(t: dict) -> dict[str, str]:
    """term id -> polarity; allergies as "allergy:<allergen>" """
    out = {}
    for seg in t["segments"]:
        for w in seg["warnings"]:
            d = w["details"]
            if w["type"] == "allergy":
                out["allergy:" + (d["allergen"] or {}).get("term_id", "none")] = d["polarity"]
            elif w["type"] in ("negation", "medical_term") and "term" in d and d["polarity"] != "not_assessed":
                out[d["term"]["term_id"]] = d["polarity"]
    return out


CASES = {
    "ar": [
        ("ما عندي ضغط وباخد وارفارين", {BP: NEG, WAR: AFF}),
        ("ما عندي سكري ولا ضغط", {DM: NEG, BP: NEG}),
        ("ما عندي حساسية من البنسلين بس عندي حساسية من الأسبرين", {PEN: NEG, ASP: AFF}),
        ("باخد ميتفورمين وما باخد وارفارين", {MET: AFF, WAR: NEG}),
        ("مش متأكد إذا عندي حساسية من البنسلين", {PEN: UNC}),
        # independent clauses, with and without punctuation
        ("ما عندي ضغط. باخد وارفارين", {BP: NEG, WAR: AFF}),
        ("ما عندي ضغط باخد وارفارين", {BP: NEG, WAR: AFF}),
        ("ما عندي ضغط وأنا باخد وارفارين", {BP: NEG, WAR: AFF}),
        ("باخد وارفارين وما عندي سكري", {WAR: AFF, DM: NEG}),
        # coordinated lists
        ("ما عندي سكري أو ضغط أو ربو أو حرارة", {DM: NEG, BP: NEG, "cond_asthma": NEG, "sym_fever": NEG}),
        ("ما عندي لا سكري ولا ضغط", {DM: NEG, BP: NEG}),
        ("ما عندي سكري وضغط", {DM: NEG, BP: NEG}),
        ("ما عندي سكري، حرارة، أو ربو", {DM: NEG, "sym_fever": UNC, "cond_asthma": NEG}),
        # the medication after an allergy statement is not the allergen
        ("ما عندي حساسية وباخد وارفارين", {"allergy:none": NEG, WAR: AFF}),
        ("عندي حساسية وباخد وارفارين", {"allergy:none": AFF, WAR: AFF}),
        ("عندي حساسية من البنسلين والأسبرين", {PEN: AFF, ASP: AFF}),
        ("ما عندي أي حساسية", {"allergy:none": NEG}),
        # two readings
        ("لا عندي ضغط", {BP: UNC}),
        ("ما عندي ضغط والدكتور عطاني وارفارين", {BP: NEG, WAR: UNC}),
        ("عندي سكري ولا ضغط", {DM: AFF, BP: UNC}),
        ("وارفارين ما باخده", {WAR: UNC}),
        ("ما بقدر أوقف وارفارين", {WAR: UNC}),
        ("بطلت آخد وارفارين", {WAR: UNC}),
        ("ما باخد غير وارفارين", {WAR: UNC}),
        # uncertainty has a scope too
        ("يمكن عندي حرارة وباخد وارفارين", {"sym_fever": UNC, WAR: AFF}),
        ("باخد وارفارين ويمكن عندي حرارة", {WAR: AFF, "sym_fever": UNC}),
        ("عندي حرارة مش عالية", {"sym_fever": AFF}),
    ],
    "en": [
        ("I don't have hypertension, but I take warfarin.", {BP: NEG, WAR: AFF}),
        ("I have neither diabetes nor hypertension.", {DM: NEG, BP: NEG}),
        ("I take metformin but not warfarin.", {MET: AFF, WAR: NEG}),
        ("I am not sure whether I am allergic to penicillin.", {PEN: UNC}),
        ("I don't have hypertension and I take warfarin", {BP: NEG, WAR: AFF}),
        ("I don't have hypertension I take warfarin", {BP: NEG, WAR: AFF}),
        ("I don't have hypertension and take warfarin", {BP: NEG, WAR: UNC}),
        ("I don't have diabetes or take warfarin", {DM: NEG, WAR: NEG}),
        ("I don't have diabetes, hypertension, or asthma", {DM: NEG, BP: UNC, "cond_asthma": NEG}),
        ("I do not have any allergies", {"allergy:none": NEG}),
        ("No I take warfarin", {WAR: UNC}),
        ("No. I take warfarin", {WAR: AFF}),
        ("I don't think I have diabetes", {DM: UNC}),
        ("I have not only diabetes but hypertension", {DM: UNC, BP: AFF}),
        ("I stopped warfarin", {WAR: UNC}),
        ("I used to take warfarin", {WAR: UNC}),
        ("I don't take anything except warfarin", {WAR: UNC}),
        ("I can't take warfarin because I have asthma", {WAR: NEG, "cond_asthma": AFF}),
        ("My sugar is high and I take warfarin", {WAR: AFF}),
    ],
    "he": [
        ("אין לי לחץ דם גבוה אבל אני לוקח וורפרין.", {BP: NEG, WAR: AFF}),
        ("אין לי סוכרת ואין לי לחץ דם גבוה.", {DM: NEG, BP: NEG}),
        ("אני לוקח מטפורמין אבל לא וורפרין.", {MET: AFF, WAR: NEG}),
        ("אני לא בטוח אם אני אלרגי לפניצילין.", {PEN: UNC}),
        ("אין לי לחץ דם גבוה ואני לוקח וורפרין", {BP: NEG, WAR: AFF}),
        ("אין לי סוכרת או לחץ דם גבוה", {DM: NEG, BP: NEG}),
        ("לא לוקח וורפרין", {WAR: NEG}),
        ("לא, אני לוקח וורפרין", {WAR: AFF}),
        ("לא יש לי סוכרת", {DM: UNC}),
        ("אני לוקח את הוורפרין", {WAR: AFF}),
        ("הפסקתי וורפרין", {WAR: UNC}),
        ("אני חושב שיש לי סוכרת", {DM: UNC}),
    ],
}
CROSS_SEGMENT = [
    (["ما عندي ضغط", "وباخد وارفارين"], {BP: NEG, WAR: AFF}),
    (["ما عندي سكري", "ولا ضغط"], {DM: NEG, BP: NEG}),
    (["ما عندي سكري", "أو ضغط"], {DM: NEG, BP: UNC}),
    (["المريض ما", "عنده ضغط وباخد وارفارين"], {BP: NEG, WAR: AFF}),
    (["لا", "عندي ضغط"], {BP: UNC}),
    (["ما عندي حساسية", "وباخد وارفارين"], {"allergy:none": NEG, WAR: AFF}),
    (["ما عندي حساسية", "من البنسلين"], {PEN: NEG}),
]


class ScopeTests(unittest.TestCase):
    def test_polarity_in_three_languages(self):
        for lang, cases in CASES.items():
            for text, expected in cases:
                with self.subTest(text, lang=lang):
                    self.assertEqual(polarities(run([text], lang=lang)), expected)

    def test_across_segments(self):
        for segments, expected in CROSS_SEGMENT:
            with self.subTest(segments):
                self.assertEqual(polarities(run(segments)), expected)

    def test_questions_are_not_statements(self):
        for lang, text in (("ar", "عندك سكري ولا ضغط؟"), ("en", "Do you have diabetes or hypertension"),
                           ("en", "Is it diabetes"), ("he", "יש לך סוכרת"), ("he", "את לוקחת וורפרין")):
            with self.subTest(text):
                for w in run([text], lang=lang)["segments"][0]["warnings"]:
                    self.assertIn(w["details"]["statement_type"], ("question", "possible_question"))
                    self.assertFalse(is_blocking(w))

    def test_uncertain_meaning_names_a_reason_and_needs_the_clinician(self):
        for lang, text in (("ar", "لا عندي ضغط"), ("ar", "ما بقدر أوقف وارفارين"), ("en", "No I take warfarin"),
                           ("en", "I don't have hypertension and take warfarin")):
            with self.subTest(text):
                unclear = [w for w in run([text], lang=lang)["segments"][0]["warnings"]
                           if w["details"].get("polarity") == UNC]
                self.assertEqual(len(unclear), 1)
                self.assertTrue(is_blocking(unclear[0]) and unclear[0]["details"]["scope_note"])

    def test_result_does_not_depend_on_hash_order(self):
        code = ("import sys,json; sys.path[:0]=[%r,%r]\nfrom tests.test_guardrails import run\n"
                "print(json.dumps(run(['ما عندي سكري ولا ضغط','لا ولا حرارة']),sort_keys=True))"
                % (str(ROOT), str(ROOT / "transcription")))
        outputs = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                                  env={**os.environ, "PYTHONHASHSEED": str(seed)}).stdout for seed in range(4)}
        self.assertEqual(len(outputs), 1)


class AfterEditTests(unittest.TestCase):
    def test_edited_text_gets_the_same_interpretation(self):
        for lang, cases in CASES.items():
            for text, expected in cases:
                with self.subTest(text, lang=lang):
                    s = ReviewSession(analyze_transcript(make_transcript(["x y z"], lang=lang)))
                    s.edit_segment("seg_0000", text, "dr_test")
                    self.assertEqual(polarities(s.transcript), expected)

    def test_scope_change_by_editing_reopens_the_medication(self):
        s = ReviewSession(analyze_transcript(make_transcript(["ما عندي ضغط ولا باخد وارفارين"])))
        self.assertEqual(polarities(s.transcript), {BP: NEG, WAR: NEG})
        for _, w in s.guardrail_warnings():
            s.confirm_warning("seg_0000", w["id"], "dr_test")
        s.mark_segment_reviewed("seg_0000", "dr_test")
        s.edit_segment("seg_0000", "ما عندي ضغط وباخد وارفارين", "dr_test")
        self.assertEqual(polarities(s.transcript), {BP: NEG, WAR: AFF})
        self.assertEqual(s.segment("seg_0000")["review"]["status"], "unreviewed")
        self.assertIn(WAR, [w["details"]["term"]["term_id"] for _, w in s.guardrail_warnings()
                            if w["review_status"] == "open"])


class SafeExportTests(unittest.TestCase):
    def handoff(self, *segments):
        s = ReviewSession(analyze_transcript(make_transcript(list(segments))))
        for seg in s.segments:
            for w in seg["warnings"]:
                if is_blocking(w):
                    s.confirm_warning(seg["id"], w["id"], "dr_test")
            s.mark_segment_reviewed(seg["id"], "dr_test")
        approve(s, "dr_test", attestation_confirmed=True)
        return s, build_documentation_input(s.to_dict(), "t.json", "0" * 64)

    def test_confirming_the_wording_never_verifies_the_meaning(self):
        _, doc = self.handoff("ما عندي ضغط وباخد وارفارين", "لا عندي سكري")
        found = {f["term_id"]: f for f in doc["confirmed_findings"]}
        self.assertEqual({k: f["inferred"]["polarity"] for k, f in found.items()}, {BP: NEG, WAR: AFF, DM: UNC})
        for f in found.values():
            self.assertNotIn("polarity", f)  # no bare value that could be read as a confirmed fact
            self.assertEqual((f["confirmed"], f["inferred"]["clinically_verified"]), ("wording_only", False))
        self.assertTrue(found[DM]["inferred"]["scope_note"])

    def test_findings_keep_text_and_source(self):
        s, doc = self.handoff("ما عندي ضغط وباخد وارفارين")
        seg = s.segments[0]
        for f in doc["confirmed_findings"]:
            self.assertEqual((f["segment_id"], f["original_segment_text"], f["current_segment_text"], f["audio_start"],
                              f["audio_end"]), (seg["id"], seg["original_text"], seg["text"], seg["start"], seg["end"]))
            self.assertTrue(f["flagged_text_in_current_text"])

    def test_dose_has_no_invented_polarity(self):
        _, doc = self.handoff("باخد وارفارين خمسة مليغرام")
        dose = next(f for f in doc["confirmed_findings"] if f["category"] == "dosage")
        self.assertEqual(dose["inferred"]["polarity"], "not_assessed")

    def test_written_file_is_the_same(self):
        s, _ = self.handoff("ما عندي ضغط وباخد وارفارين")
        with tempfile.TemporaryDirectory() as d:
            _, path = export_approved(s, Path(d) / "reviews")
            doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(doc["contract_version"], "0.3.0-provisional")  # 0.3.0: content_security, experiencer
        self.assertTrue(doc["content_security"]["untrusted_content"])
        self.assertEqual({f["inferred"]["clinically_verified"] for f in doc["confirmed_findings"]}, {False})


if __name__ == "__main__":
    unittest.main()
