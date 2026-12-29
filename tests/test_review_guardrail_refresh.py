"""Regression tests: medical warnings must follow the CURRENT text of a segment.

Before this fix the guardrails only read Whisper's original words, so a medication,
allergy, dose or negation typed by the clinician raised no warning. All sentences are
synthetic; no Whisper model is used. Scenario letters refer to the Phase 2 plan.
"""
from __future__ import annotations

import copy
import json
import os
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import handoff  # noqa: E402
import review_flow as rf  # noqa: E402
from guardrails import SOURCE, analyze_transcript, content_signature, missing_blocking_segments  # noqa: E402
from review import ApprovalError, ReviewError, ReviewSession, approval_blockers, approve, export_approved  # noqa: E402
from review.session import is_blocking  # noqa: E402
from tests.test_guardrails import make_transcript, run  # noqa: E402
from tests.test_review_flow import ACTOR, FlowTestCase, review_everything  # noqa: E402
from transcript_validation import TranscriptValidationError, validate_transcript  # noqa: E402

DR = "dr_test"
EVIDENCE = ("id", "start", "end", "lang", "original_text", "words", "confidence")


def session(*segments, **kw) -> ReviewSession:
    return ReviewSession(analyze_transcript(make_transcript(list(segments), **kw)))


def active(s: ReviewSession, sid: str = "seg_0000", wtype: str | None = None) -> list[dict]:
    return [w for w in s.segment(sid)["warnings"] if w.get("source") == SOURCE
            and w["review_status"] == "open" and (wtype is None or w["type"] == wtype)]


def blocking(s: ReviewSession, sid: str = "seg_0000") -> list[dict]:
    return [w for w in active(s, sid) if is_blocking(w)]


def confirm_and_review(s: ReviewSession, sid: str = "seg_0000") -> None:
    for w in blocking(s, sid):
        s.confirm_warning(sid, w["id"], DR)
    s.mark_segment_reviewed(sid, DR)


def events(s: ReviewSession, name: str) -> list[dict]:
    return [e for e in s.transcript["review_log"] if e["event"] == name]


class RefreshCase(unittest.TestCase):
    def assertNeedsReview(self, s, sid="seg_0000"):
        """The changed segment lost its review, cannot be re-marked and blocks approval."""
        self.assertEqual(s.segment(sid)["review"]["status"], "unreviewed")
        self.assertTrue(blocking(s, sid))
        with self.assertRaises(ReviewError):
            s.mark_segment_reviewed(sid, DR)
        with self.assertRaises(ApprovalError):
            approve(s, DR, attestation_confirmed=True)
        self.assertNotEqual(s.transcript["review_status"], "clinician_approved")

    def assertConsistent(self, s):
        """Active warnings equal a from-scratch analysis of the current text, without duplicates."""
        validate_transcript(s.transcript)
        bare = s.to_dict()
        for seg in bare["segments"]:
            seg["warnings"] = [w for w in seg["warnings"] if w.get("source") != SOURCE]
        expected = analyze_transcript(bare)
        for seg, ref in zip(s.segments, expected["segments"]):
            sigs = lambda x: sorted(content_signature(w) for w in x["warnings"] if w.get("source") == SOURCE  # noqa: E731
                                    and w.get("resolution", {}).get("action") != "accepted_suggestion")
            self.assertEqual(sigs(seg), sigs(ref), seg["text"])
        ids = [w["id"] for _, w in s.guardrail_warnings()]
        self.assertEqual(len(ids), len(set(ids)))


class ScenarioTests(RefreshCase):
    def test_a_medication_introduced_by_editing(self):
        s = session("عندي وجع براسي")
        confirm_and_review(s)
        s.edit_segment("seg_0000", "عندي وجع براسي وباخد وارفارين", DR)
        meds = [w for w in active(s, wtype="medical_term") if w["details"]["term"]["term_id"] == "med_warfarin"]
        self.assertEqual([(w["severity"], w["text"]) for w in meds], [("critical", "وارفارين")])
        self.assertNeedsReview(s)
        confirm_and_review(s)
        self.assertConsistent(s)
        self.assertTrue(approve(s, DR, attestation_confirmed=True))

    def _allergy_flip(self, before, after, old, new):
        s = session(before)
        self.assertEqual(active(s, wtype="allergy")[0]["details"]["polarity"], old)
        confirm_and_review(s)
        s.edit_segment("seg_0000", after, DR)
        allergy = active(s, wtype="allergy")
        self.assertEqual([w["details"]["polarity"] for w in allergy], [new])
        self.assertEqual(allergy[0]["details"]["allergen"]["term_id"], "med_penicillin")
        self.assertNotIn("resolution", allergy[0])
        self.assertNeedsReview(s)
        self.assertConsistent(s)
        gone = events(s, "warning_superseded")
        self.assertEqual([e["details"]["warning"]["details"]["polarity"] for e in gone], [old])
        self.assertTrue(events(s, "warning_resolution_invalidated"))

    def test_b_negation_added(self):
        self._allergy_flip("عندي حساسية من البنسلين", "ما عندي حساسية من البنسلين", "affirmed", "negated")

    def test_c_negation_removed(self):
        self._allergy_flip("ما عندي حساسية من البنسلين", "عندي حساسية من البنسلين", "negated", "affirmed")

    def test_d_dosage_changed(self):
        s = session("باخد الدوا خمسة مليغرام")
        confirm_and_review(s)
        s.edit_segment("seg_0000", "باخد الدوا خمسين مليغرام", DR)
        dose = active(s, wtype="critical_value")
        self.assertEqual([(w["details"]["parsed_value"], w["details"]["unit"]) for w in dose], [(50, "mg")])
        self.assertEqual(events(s, "warning_superseded")[0]["details"]["warning"]["details"]["parsed_value"], 5)
        self.assertNeedsReview(s)
        self.assertConsistent(s)

    def test_e_medication_removed(self):
        s = session("باخد ميتفورمين")
        confirm_and_review(s)
        old = s.segment("seg_0000")["warnings"][0]["id"]
        s.edit_segment("seg_0000", "ما باخد أدوية", DR)
        self.assertEqual([w for w in active(s) if "ميتفورمين" in w["text"]], [])
        self.assertEqual([(w["type"], w["details"]["polarity"]) for w in blocking(s)], [("negation", "negated")])
        self.assertNeedsReview(s)
        gone = [e for e in events(s, "warning_superseded") if e["warning_id"] == old]
        self.assertEqual(gone[0]["details"]["warning"]["text"], "ميتفورمين")
        self.assertEqual(gone[0]["details"]["previous_status"], "confirmed")
        self.assertEqual(gone[0]["details"]["previous_resolution"]["by"], DR)
        self.assertConsistent(s)

    def test_f_unchanged_low_confidence_is_verified_not_corrected(self):
        s = session(("الجو حلو اليوم", [0.3, 0.4, 0.5]))
        before = copy.deepcopy(s.segment("seg_0000"))
        s.mark_segment_reviewed("seg_0000", DR)
        seg = s.segment("seg_0000")
        self.assertEqual((seg["review"]["status"], seg["review"]["reviewed_by"]), ("reviewed", DR))
        self.assertFalse(seg["corrected"])
        self.assertNotIn("correction", seg)
        self.assertEqual({k: seg[k] for k in EVIDENCE}, {k: before[k] for k in EVIDENCE})
        self.assertEqual(events(s, "segment_reviewed")[-1]["details"]["text_status"], "confirmed_as_transcribed")
        s.edit_segment("seg_0000", "الجو حار اليوم", DR)
        s.mark_segment_reviewed("seg_0000", DR)
        self.assertEqual(events(s, "segment_reviewed")[-1]["details"]["text_status"], "corrected")

    def test_g_repeated_editing(self):
        s = session("باخد ميتفورمين", "عندي وجع براسي")
        texts = ["ما باخد ميتفورمين", "باخد وارفارين خمسة مليغرام", "باخد ميتفورمين", "باخد وارفارين خمسين مليغرام"] * 3
        log_len = 0
        for text in texts:
            confirm_and_review(s)
            s.edit_segment("seg_0000", text, DR)
            self.assertNeedsReview(s)
            self.assertConsistent(s)
            self.assertGreater(len(s.transcript["review_log"]), log_len)
            log_len = len(s.transcript["review_log"])
        self.assertEqual(len(events(s, "segment_edited")), len(texts))
        again = analyze_transcript(s.to_dict())
        self.assertEqual([w["id"] for x in again["segments"] for w in x["warnings"]],
                         [w["id"] for x in s.segments for w in x["warnings"]])

    def test_h_original_evidence_is_preserved(self):
        s = session(("عندي وجع براسي", [0.9, 0.4, 0.8]))
        before, asr = {k: copy.deepcopy(s.segment("seg_0000")[k]) for k in EVIDENCE}, copy.deepcopy(s.transcript["asr"])
        for text in ("عندي وجع براسي وباخد وارفارين", "ما عندي وجع", "باخد انسولين عشرين وحدة"):
            s.edit_segment("seg_0000", text, DR)
        s.reset_segment("seg_0000", DR)
        self.assertEqual({k: s.segment("seg_0000")[k] for k in EVIDENCE}, before)
        self.assertEqual(s.transcript["asr"], asr)
        self.assertConsistent(s)


class LocationTests(RefreshCase):
    """A warning about typed words must not borrow the time or confidence of other words."""

    def test_inserted_words_have_no_word_timestamps(self):
        s = session("عندي وجع براسي")
        s.edit_segment("seg_0000", "عندي وجع براسي وباخد وارفارين", DR)
        seg = s.segment("seg_0000")
        new = next(w for w in active(s) if w["text"] == "وارفارين")
        self.assertEqual(new["word_indices"], [])
        self.assertEqual((new["start"], new["end"]), (seg["start"], seg["end"]))
        self.assertEqual(new["details"]["token_basis"], "edited_text")
        self.assertEqual(new["details"]["text_token_indices"], [4])
        self.assertIn("no word timestamps", new["details"]["timestamps"])

    def test_unchanged_words_keep_their_own_timestamps(self):
        s = session("عندي وجع براسي")
        s.edit_segment("seg_0000", "دكتور عندي وجع براسي", DR)
        seg = s.segment("seg_0000")
        pain = next(w for w in active(s) if w["text"] == "وجع براسي")
        self.assertEqual(pain["word_indices"], [1, 2])  # positions in the ORIGINAL words
        self.assertEqual((pain["start"], pain["end"]), (seg["words"][1]["start"], seg["words"][2]["end"]))
        self.assertEqual(pain["details"]["text_token_indices"], [2, 3])

    def test_partly_inserted_span_uses_segment_bounds(self):
        s = session("عندي حساسية من البنسلين")
        s.edit_segment("seg_0000", "ما عندي حساسية من البنسلين", DR)
        self.assertEqual(active(s, wtype="allergy")[0]["word_indices"], [])

    def test_ambiguous_repeated_word_gets_no_timestamp(self):
        s = session("وارفارين وارفارين")
        s.edit_segment("seg_0000", "وارفارين", DR)
        self.assertEqual(active(s, wtype="medical_term")[0]["word_indices"], [])

    def test_low_confidence_is_only_reported_for_original_words(self):
        s = session(("عندي كحة قوية", [0.95, 0.95, 0.3]))
        s.edit_segment("seg_0000", "عندي كحة قوية وسخونة", DR)
        low = [(w["text"], w["details"]["probability"]) for w in active(s, wtype="low_confidence")]
        self.assertEqual(low, [("قوية", 0.3)])
        s.edit_segment("seg_0000", "عندي كحة وسخونة", DR)
        self.assertEqual(active(s, wtype="low_confidence"), [])

    def test_word_split_by_whisper_is_still_matched(self):
        t = make_transcript(["حرارتي 37 .5"])
        t["segments"][0]["text"] = t["segments"][0]["original_text"] = "حرارتي 37.5"
        s = ReviewSession(analyze_transcript(t))
        s.edit_segment("seg_0000", "حرارتي 37.5 اليوم", DR)
        value = active(s, wtype="critical_value")[0]
        self.assertEqual((value["details"]["parsed_value"], value["word_indices"]), (37.5, [1, 2]))

    def test_segment_without_word_timestamps(self):
        s = session(("عندي وجع براسي", "no_words"))
        s.edit_segment("seg_0000", "باخد وارفارين خمسة مليغرام", DR)
        self.assertEqual({w["type"] for w in blocking(s)}, {"medical_term", "critical_value"})
        s.edit_segment("seg_0000", "باخد وارفارين خمسين مليغرام", DR)
        self.assertEqual(active(s, wtype="critical_value")[0]["details"]["parsed_value"], 50)
        self.assertConsistent(s)


class LifecycleTests(RefreshCase):
    def test_resolution_survives_only_when_its_clause_is_unchanged(self):
        s = session("باخد ميتفورمين بس عندي وجع براسي")
        confirm_and_review(s)
        s.edit_segment("seg_0000", "باخد ميتفورمين بس عندي وجع ببطني", DR)
        med = next(w for _, w in s.guardrail_warnings() if "ميتفورمين" in w["text"])
        self.assertEqual((med["review_status"], med["resolution"]["by"]), ("confirmed", DR))
        self.assertEqual(s.segment("seg_0000")["review"]["status"], "unreviewed")  # the segment itself is re-read
        s.edit_segment("seg_0000", "باخد ميتفورمين هلا بس عندي وجع ببطني", DR)
        med = next(w for _, w in s.guardrail_warnings() if "ميتفورمين" in w["text"])
        self.assertEqual(med["review_status"], "open")

    def test_edit_refreshes_neighbouring_segments(self):
        s = session("عندك سكري أو ضغط", "لا", "الجو حلو اليوم")
        confirm_and_review(s, "seg_0000"), confirm_and_review(s, "seg_0001"), confirm_and_review(s, "seg_0002")
        s.edit_segment("seg_0000", "كيف الجو اليوم", DR)
        self.assertEqual(active(s, "seg_0001"), [])  # "لا" no longer answers a medical question
        self.assertEqual(s.segment("seg_0001")["review"]["status"], "unreviewed")
        self.assertEqual(s.segment("seg_0002")["review"]["status"], "reviewed")
        s.edit_segment("seg_0000", "عندك سكري أو ضغط؟", DR)
        self.assertNeedsReview(s, "seg_0001")
        self.assertConsistent(s)

    def test_accepted_suggestion_does_not_confirm_the_new_term(self):
        s = session("باخد اتورفاستاتن بالليل")
        w = next(w for w in active(s) if w.get("suggestions"))
        s.accept_suggestion("seg_0000", w["id"], 0, DR)
        self.assertEqual(w["review_status"], "corrected")
        self.assertEqual([x["details"]["term"]["term_id"] for x in blocking(s)], ["med_atorvastatin"])
        self.assertNeedsReview(s)
        s.edit_segment("seg_0000", "باخد دوا بالليل", DR)
        self.assertNotIn(w["id"], [x["id"] for _, x in s.guardrail_warnings()])
        self.assertConsistent(s)

    def test_reset_restores_the_original_warnings_as_open(self):
        s = session("عندي حساسية من البنسلين")
        ids = [w["id"] for w in active(s)]
        confirm_and_review(s)
        s.edit_segment("seg_0000", "ما عندي حساسية", DR)
        s.reset_segment("seg_0000", DR)
        self.assertEqual([w["id"] for w in active(s)], ids)
        self.assertNeedsReview(s)

    def test_non_medical_edit_logs_no_warning_events(self):
        s = session("مرحبا يا دكتور")
        s.edit_segment("seg_0000", "مرحبا يا دكتورة", DR)
        self.assertEqual([e["event"] for e in s.transcript["review_log"]], ["review_started", "segment_edited"])

    def test_failed_analysis_rolls_the_edit_back(self):
        s = session("باخد ميتفورمين")
        confirm_and_review(s)
        before = s.to_dict()
        with mock.patch("review.session.refresh_after_edit", side_effect=RuntimeError("boom")):
            with self.assertRaises(ReviewError):
                s.edit_segment("seg_0000", "باخد وارفارين", DR)
        self.assertEqual(s.transcript, before)

    def test_other_languages(self):
        for lang, before, after, term in (("en", "I feel fine", "I take warfarin 5 mg", "med_warfarin"),
                                          ("he", "אני מרגיש טוב", "אני לוקח וורפרין", "med_warfarin")):
            with self.subTest(lang):
                s = session(before, lang=lang)
                s.edit_segment("seg_0000", after, DR)
                self.assertIn(term, [(w["details"].get("term") or {}).get("term_id") for w in blocking(s)])

    def test_random_edits_always_match_a_fresh_analysis(self):
        rng = random.Random(7)
        pool = ["عندي حساسية من البنسلين", "ما عندي حساسية من", "البنسلين", "لا", "عندك سكري أو ضغط؟", "باخد ميتفورمين",
                "خمسمية مليغرام مرتين باليوم", "ما", "عندي حرارة", "على حسب علمي", "مرحبا دكتور", "ما باخد أدوية",
                "باخد اتورفاستاتن بالليل", "حرارتي 37.5", "باخد ميتفورمين بس ما عندي ضغط"]
        for _ in range(12):
            s = session(*[rng.choice(pool) for _ in range(6)])
            for _ in range(12):
                sid = f"seg_{rng.randrange(6):04d}"
                for w in blocking(s, sid):
                    if rng.random() < 0.7:
                        s.confirm_warning(sid, w["id"], DR)
                if not blocking(s, sid) and rng.random() < 0.7:
                    s.mark_segment_reviewed(sid, DR)
                target = f"seg_{rng.randrange(6):04d}"
                s.reset_segment(target, DR) if rng.random() < 0.2 else s.edit_segment(target, rng.choice(pool), DR)
                self.assertConsistent(s)
                for seg in s.segments:  # a reviewed segment never hides an open mandatory warning
                    self.assertFalse(seg["review"]["status"] == "reviewed" and blocking(s, seg["id"]))


class GenericMedicationDenialTests(unittest.TestCase):
    def test_denial_is_flagged(self):
        for lang, text in (("ar", "ما باخد أدوية"), ("ar", "لا ما باخد أي دوا"), ("en", "I do not take any medication"),
                           ("he", "אני לא לוקח תרופות")):
            with self.subTest(text):
                t = run([text], lang=lang)
                found = [w for w in t["segments"][0]["warnings"] if w["type"] == "negation"]
                self.assertEqual([(w["severity"], w["requires_confirmation"]) for w in found], [("warning", True)])

    def test_questions_affirmations_and_allergies_are_not_denials(self):
        for text in ("شو الأدوية اللي بتوخديها", "ما بتوخدي أي دوا؟", "باخد أدوية كتير", "ما عندي حساسية من أي دوا"):
            with self.subTest(text):
                t = run([text])
                self.assertEqual([w for w in t["segments"][0]["warnings"] if w["type"] == "negation"], [])


class ApprovalSafetyTests(FlowTestCase):
    def edited_review(self):
        ws = self.transcribed()
        seg = next(s for s in ws.session.segments if not any(w.get("source") == SOURCE for w in s["warnings"]))
        return ws, seg

    def test_workflow_blocks_until_new_medical_content_is_resolved(self):
        ws, seg = self.edited_review()
        review_everything(self.flow, ws)
        fb = self.flow.save_and_next(ws, seg["id"], "عندي حساسية من البنسلين وباخد وارفارين خمسة مليغرام", True, ACTOR)
        self.assertEqual((fb.code, fb.params), ("resolve_warnings", {"n": 3}))
        last = self.audit.events(ws.encounter_id)[-1]
        self.assertEqual((last.event_type, last.details["warnings_added"]), ("transcript_segment_edited", 3))
        self.assertEqual(self.flow.approve_and_hand_off(ws, True, ACTOR, False)[0].code, "approval_blocked")
        self.assertIsNone(handoff.latest_approved(ws.encounter))
        review_everything(self.flow, ws)
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual(fb.code, "handed_off")
        self.assertIn("وارفارين", json.dumps(result.encounter.transcript, ensure_ascii=False))

    def test_stale_button_for_a_superseded_warning_is_refused(self):
        ws = self.transcribed()
        seg = self.first_with_required(ws)
        wid = rf.open_required(seg)[0]["id"]
        self.flow.save_and_next(ws, seg["id"], "مرحبا دكتور", False, ACTOR)
        for action in (lambda: self.flow.keep_as_heard(ws, seg["id"], wid, ACTOR),
                       lambda: self.flow.dismiss(ws, seg["id"], wid, "not relevant", ACTOR),
                       lambda: self.flow.apply_suggestion(ws, seg["id"], wid, ACTOR, False)):
            self.assertEqual(action().code, "action_refused")

    def test_approval_refuses_text_that_was_never_analyzed(self):
        """A document edited outside the session (or by an older version) has no warning for its text."""
        s = session("عندي وجع براسي")
        confirm_and_review(s)
        seg = s.segment("seg_0000")
        seg["text"], seg["corrected"] = "باخد وارفارين", True
        seg["correction"] = {"edited_by": DR, "edited_at": "now", "method": "manual"}
        self.assertEqual(missing_blocking_segments(s.transcript), ["seg_0000"])
        self.assertTrue(any("seg_0000" in b for b in approval_blockers(s, DR)))
        s.refresh_guardrails(DR)
        self.assertNeedsWarning(s)

    def assertNeedsWarning(self, s):
        self.assertTrue(blocking(s))
        self.assertEqual(s.segment("seg_0000")["review"]["status"], "unreviewed")

    def test_approved_transcript_is_immutable(self):
        ws, _ = self.approved()
        seg = ws.session.segments[0]
        for call in (lambda: ws.session.edit_segment(seg["id"], "نص", ACTOR), lambda: ws.session.reset_segment(
                next((x["id"] for x in ws.session.segments if x["corrected"]), seg["id"]), ACTOR),
                lambda: ws.session.refresh_guardrails(ACTOR)):
            before = ws.session.to_dict()
            try:
                call()
            except ReviewError:
                pass
            self.assertEqual(ws.session.transcript, before)
        self.assertEqual(self.flow.save_and_next(ws, seg["id"], "نص جديد", True, ACTOR).code, "read_only")

    def test_approval_is_bound_to_its_content(self):
        s = session("مرحبا دكتور")
        confirm_and_review(s)
        doc = approve(s, DR, attestation_confirmed=True)
        validate_transcript(doc)
        doc["segments"][0]["text"] = doc["segments"][0]["original_text"] = "نص آخر"
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(doc)

    def test_artifacts_of_one_encounter_do_not_authorize_another(self):
        a, _ = self.approved()
        b = self.transcribed()
        b.encounter.reviews.mkdir(exist_ok=True)
        for p in handoff.latest_approved(a.encounter):
            name = p.name.replace(a.encounter_id, b.encounter_id)
            (b.encounter.reviews / name).write_bytes(p.read_bytes())
        with self.assertRaises(handoff.TranscriptNotApproved):
            handoff.load_approved(b.encounter_id, b.encounter.processed_audio)

    def test_handoff_file_must_carry_the_approved_text(self):
        ws, _ = self.approved()
        _, path = handoff.latest_approved(ws.encounter)
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["segments"][0]["text"] = "نص آخر"
        path.chmod(0o600)
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(handoff.TranscriptNotApproved):
            handoff.load_approved(ws.encounter_id, ws.encounter.processed_audio)


class DefaultAudioRootTests(FlowTestCase):
    """The app default is data/sample_audio; approval must work there, not only in a test folder."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "data" / "sample_audio"
        self.root.mkdir(parents=True)
        os.environ["RAFIQ_AUDIO_ROOT"] = str(self.root)  # restored by the base class patch
        self.orch = self.orchestrator()
        self.flow = rf.ReviewFlow(self.audit, self.orch, root=self.root, jobs=self.jobs, engine_factory=self.engine)

    def test_approval_exports_inside_the_encounter_folder(self):
        ws, result = self.approved()
        self.assertTrue(result.ok)
        self.assertEqual(handoff.latest_approved(ws.encounter)[0].parent, ws.encounter.reviews)

    def test_discard_saves_a_draft(self):
        ws = self.transcribed()
        seg = ws.session.segments[0]
        self.flow.save_and_next(ws, seg["id"], "مرحبا دكتور", False, ACTOR)
        self.flow.discard(ws)
        self.assertEqual(len(list(ws.encounter.reviews.glob("*_review_in_review_*.json"))), 1)

    def test_benchmark_folders_stay_protected(self):
        s = session("مرحبا دكتور")
        confirm_and_review(s)
        approve(s, DR, attestation_confirmed=True)
        for bad in (self.root / "visit_001" / "reviews", self.root / "encounters", self.root / "encounters" / "other"):
            with self.subTest(bad), self.assertRaises(ReviewError):
                export_approved(s, bad)

    def test_failed_export_rolls_the_approval_back(self):
        ws = self.transcribed()
        review_everything(self.flow, ws)
        with mock.patch.object(rf, "export_approved", side_effect=OSError("disk full")):
            fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual((fb.code, result), ("export_failed", None))
        self.assertFalse(ws.session.is_approved)
        self.assertEqual(self.events(ws)[-1], "transcript_review_approval_failed")
        self.assertEqual(self.flow.approve_and_hand_off(ws, True, ACTOR, False)[0].code, "handed_off")


del FlowTestCase  # imported base class: do not collect it here again

if __name__ == "__main__":
    unittest.main()
