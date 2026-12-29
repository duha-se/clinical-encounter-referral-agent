"""Review workflow (transcription/review_flow.py) with the REAL team Orchestrator and audit log.

Whisper is replaced by a stored visit_002 result (tests.test_pipeline.fake_engine_factory)
except in RealWhisperFlowTest, which runs Whisper Turbo on both synthetic visits (skipped
when RAFIQ_SKIP_INTEGRATION=1 or the Turbo checkpoint is not cached; tests never download).
"""
from __future__ import annotations

import copy
import importlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import asr_engine  # noqa: E402
import consent  # noqa: E402
import handoff  # noqa: E402
import jobs  # noqa: E402
import review_flow as rf  # noqa: E402
from asr_engine import ModelLoadError, clear_model_cache  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import GuardrailContext, Orchestrator, OrchestratorConfig, State  # noqa: E402
from core.validate_schemas import validate  # noqa: E402
from team_contract import segment_number  # noqa: E402
from team_guardrails import GUARDRAIL, transcript_review_guardrail  # noqa: E402
from tests.fixtures import mock_note_drafter, mock_referral_service  # noqa: E402
from tests.local_data import SAMPLE_AUDIO, require  # noqa: E402
from tests.test_pipeline import fake_engine_factory  # noqa: E402

ACTOR = "dr_test"


def wait(flow: rf.ReviewFlow, ws: rf.ReviewWorkspace, timeout: float = 300.0) -> None:
    deadline = time.monotonic() + timeout
    while ws.phase == "processing":
        if time.monotonic() > deadline:
            raise AssertionError("transcription did not finish")
        time.sleep(0.05)
        flow.refresh(ws)


def review_everything(flow: rf.ReviewFlow, ws: rf.ReviewWorkspace, actor: str = ACTOR) -> None:
    """Simulates a clinician: every required item is decided explicitly, every segment ticked."""
    for seg in ws.session.segments:
        for w in rf.open_required(seg):
            assert flow.keep_as_heard(ws, seg["id"], w["id"], actor) is None
        fb = flow.save_and_next(ws, seg["id"], seg["text"], True, actor)
        assert fb.code in ("saved", "all_reviewed"), fb
    # and the speaker of every spoken unit is decided explicitly (the proposal if any, else "unknown")
    for seg in ws.session.segments:
        sp = seg.get("speaker")
        if sp and seg["text"].strip() and sp["status"] not in ("confirmed", "corrected"):
            role = sp["proposed_role"] if sp["status"] == "proposed" else "unknown"
            assert flow.set_segment_speaker(ws, seg["id"], role, actor) is None


def v2_engine(config):
    """The visit_002 fake engine, built when a test transcribes (local data), not when the class is defined."""
    return fake_engine_factory()(config)


class FlowTestCase(unittest.TestCase):
    engine = staticmethod(v2_engine)

    def setUp(self):
        clear_model_cache()
        self.addCleanup(clear_model_cache)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "audio"
        self.root.mkdir()
        env = mock.patch.dict(os.environ, {"RAFIQ_AUDIO_ROOT": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        avail = mock.patch.object(rf, "model_available", return_value=True)
        avail.start()
        self.addCleanup(avail.stop)
        self.audit = AuditLog(self.tmp / "audit.db")
        self.tmod = importlib.import_module("transcription.transcribe")
        self.orch = self.orchestrator()
        self.jobs = jobs.JobRegistry()
        self.flow = rf.ReviewFlow(self.audit, self.orch, root=self.root, jobs=self.jobs, engine_factory=self.engine)

    def orchestrator(self, extra=()):
        return Orchestrator(transcriber=self.tmod.transcribe, note_drafter=mock_note_drafter,
                            referral_service=mock_referral_service, audit=self.audit,
                            config=OrchestratorConfig(audio_root=self.root), extra_guardrails=extra)

    def consented(self, kind: str = "demo") -> rf.ReviewWorkspace:
        """A new workspace after the clinician confirmed the patient's consent for `kind`."""
        ws = rf.ReviewWorkspace()
        self.assertIsNone(self.flow.confirm_consent(ws, kind, ACTOR, "ar"))
        return ws

    def transcribed(self, demo: str = "visit_002") -> rf.ReviewWorkspace:
        require("arabic_visits")  # the demo recording and its stored Whisper output
        ws = self.consented()
        self.assertIsNone(self.flow.start(ws, SAMPLE_AUDIO / demo / "full_visit.wav", kind="demo", actor=ACTOR))
        wait(self.flow, ws)
        self.assertEqual(ws.phase, "review", ws.error)
        return ws

    def approved(self) -> tuple[rf.ReviewWorkspace, object]:
        ws = self.transcribed()
        review_everything(self.flow, ws)
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual(fb.code, "handed_off", (fb, result and result.reasons))
        return ws, result

    def events(self, ws) -> list[str]:
        return [e.event_type for e in self.audit.events(ws.encounter_id)]

    def first_with_required(self, ws) -> dict:
        return next(s for s in ws.session.segments if rf.open_required(s))


class TranscriptionJobTests(FlowTestCase):
    def test_background_job_opens_an_untouched_review(self):
        ws = self.transcribed()
        segs = ws.session.segments
        self.assertEqual(len(segs), 20)
        self.assertEqual(len(ws.session.transcript["segmentation"]["whisper_segments"]), 21)
        self.assertTrue(all(s["text"] == s["original_text"] and not s["corrected"] for s in segs))
        guard = [w for _, w in ws.session.guardrail_warnings()]
        self.assertTrue(guard)
        self.assertTrue(all(w.get("review_status", "open") == "open" for w in guard))  # nothing auto-resolved
        self.assertEqual(self.events(ws), ["consent_recorded", "transcription_started", "transcription_completed"])
        self.assertEqual(ws.encounter.root.parent, (self.root / "encounters").resolve())  # inside the orchestrator's audio root
        self.assertIsNone(ws.temp_dir)

    def test_duplicate_start_is_refused(self):
        slow = rf.ReviewFlow(self.audit, self.orch, root=self.root, jobs=self.jobs,
                             engine_factory=fake_engine_factory(delay=1.0))
        ws = self.consented()
        self.assertIsNone(slow.start(ws, SAMPLE_AUDIO / "visit_002" / "full_visit.wav", kind="demo", actor=ACTOR))
        again = slow.start(ws, SAMPLE_AUDIO / "visit_002" / "full_visit.wav", kind="demo", actor=ACTOR)
        self.assertEqual(again.code, "already_processing")
        with self.assertRaises(jobs.DuplicateJob):
            self.jobs.submit(ws.encounter_id, lambda p: None)
        wait(slow, ws)
        self.assertEqual(len(list((self.root / "encounters").glob("encounter_*"))), 1)

    def test_progress_reports_real_stages(self):
        slow = rf.ReviewFlow(self.audit, self.orch, root=self.root, jobs=self.jobs,
                             engine_factory=fake_engine_factory(delay=0.5))
        ws = self.consented()
        slow.start(ws, SAMPLE_AUDIO / "visit_002" / "full_visit.wav", kind="demo", actor=ACTOR)
        seen = set()
        while ws.phase == "processing":
            job = slow.job(ws)
            if job:
                done, total, stage = rf.stage_progress(job)
                self.assertTrue(0 <= done <= total)
                seen.add(stage)
            time.sleep(0.02)
            slow.refresh(ws)
        self.assertIn("transcribe", seen)

    def test_model_failure_is_reported_never_as_success(self):
        require("arabic_visits")
        def broken(config):
            raise ModelLoadError("checkpoint missing")
        flow = rf.ReviewFlow(self.audit, self.orch, root=self.root, jobs=self.jobs, engine_factory=broken)
        ws = self.consented()
        flow.start(ws, SAMPLE_AUDIO / "visit_002" / "full_visit.wav", kind="demo", actor=ACTOR)
        wait(flow, ws)
        self.assertEqual(ws.phase, "failed")
        self.assertEqual(ws.error, ("transcribe", "ModelLoadError"))
        self.assertIsNone(ws.session)
        self.assertEqual(self.events(ws)[-1], "transcription_failed")

    def test_missing_model_is_refused_before_any_work(self):
        require("arabic_visits")
        with mock.patch.object(rf, "model_available", return_value=False):
            fb = self.flow.start(rf.ReviewWorkspace(), SAMPLE_AUDIO / "visit_002" / "full_visit.wav", kind="demo", actor=ACTOR)
        self.assertEqual(fb.code, "model_missing")
        self.assertFalse((self.root / "encounters").exists())

    def test_uploaded_bytes_are_staged_privately_and_checked_by_content(self):
        ws = self.consented("upload")
        path = self.flow.stage_bytes(ws, b"not audio at all")
        self.assertEqual(path.name, "incoming")
        self.flow.start(ws, path, kind="upload", actor=ACTOR, display_name="../../evil.wav")
        wait(self.flow, ws)
        self.assertEqual(ws.phase, "failed")
        self.assertEqual(ws.error[1], "unreadable")
        self.assertIsNone(ws.temp_dir)
        self.assertEqual([p.name for p in self.root.rglob("evil*")], [])

    def test_settings_are_whitelisted(self):
        ws = rf.ReviewWorkspace()
        self.flow.update_settings(ws, language="fr", model="tiny", device="cuda")
        self.assertEqual((ws.settings.language, ws.settings.model, ws.settings.device), ("auto", "turbo", "auto"))
        self.flow.update_settings(ws, language="he", model="large-v3", device="cpu")
        self.assertEqual((ws.settings.language, ws.settings.model, ws.settings.device), ("he", "large-v3", "cpu"))


class ReviewDecisionTests(FlowTestCase):
    def test_save_needs_resolved_items_and_explicit_verification(self):
        ws = self.transcribed()
        seg = self.first_with_required(ws)
        self.assertEqual(self.flow.save_and_next(ws, seg["id"], seg["text"], True, ACTOR).code, "resolve_warnings")
        for w in rf.open_required(seg):
            self.flow.keep_as_heard(ws, seg["id"], w["id"], ACTOR)
        self.assertEqual(self.flow.save_and_next(ws, seg["id"], seg["text"], False, ACTOR).code, "tick_verified")
        self.assertEqual(self.flow.save_and_next(ws, seg["id"], seg["text"], True, ACTOR).code, "saved")
        self.assertEqual(seg["review"]["status"], "reviewed")
        self.assertEqual(seg["review"]["reviewed_by"], ACTOR)

    def test_edit_keeps_original_reopens_decisions_and_audits_no_text(self):
        ws = self.transcribed()
        seg = self.first_with_required(ws)
        original = seg["original_text"]
        for w in rf.open_required(seg):
            self.flow.keep_as_heard(ws, seg["id"], w["id"], ACTOR)
        self.flow.save_and_next(ws, seg["id"], seg["text"], True, ACTOR)
        new_text = seg["text"] + " مصحح"
        fb = self.flow.save_and_next(ws, seg["id"], new_text, True, ACTOR)
        self.assertEqual(fb.code, "resolve_warnings")  # the edit re-opened the confirmations
        self.assertEqual(seg["text"], new_text)
        self.assertEqual(seg["original_text"], original)
        self.assertTrue(seg["corrected"])
        self.assertEqual(seg["review"]["status"], "unreviewed")
        details = json.dumps([e.details for e in self.audit.events(ws.encounter_id)], ensure_ascii=False)
        self.assertNotIn(new_text, details)
        self.assertNotIn(original, details)
        actors = {e.actor for e in self.audit.events(ws.encounter_id) if e.stage == "review"}
        self.assertEqual(actors, {ACTOR})

    def test_autosaved_text_is_never_marked_reviewed(self):
        ws = self.transcribed()
        seg = next(s for s in ws.session.segments if s["text"].strip() and not rf.open_required(s))
        self.assertIsNone(self.flow.save_text(ws, seg["id"], seg["text"], ACTOR))  # unchanged: nothing recorded
        self.assertNotIn("transcript_segment_edited", self.events(ws))
        self.assertEqual(self.flow.save_text(ws, seg["id"], "  ", ACTOR).code, "empty_text")
        self.assertIsNone(self.flow.save_text(ws, seg["id"], seg["text"] + "  نص ", ACTOR))
        self.assertTrue(seg["text"].endswith(" نص") and seg["corrected"])  # stored as the session normalises it
        self.assertEqual(seg["review"]["status"], "unreviewed")
        self.assertNotIn("transcript_segment_reviewed", self.events(ws))
        # an edit after a confirmation re-opens the segment
        self.flow.save_and_next(ws, seg["id"], seg["text"], True, ACTOR)
        self.assertEqual(seg["review"]["status"], "reviewed")
        self.flow.save_text(ws, seg["id"], seg["text"] + " ثانية", ACTOR)
        self.assertEqual(seg["review"]["status"], "unreviewed")

    def test_suggestion_is_applied_only_on_request_and_not_over_a_draft(self):
        ws = self.transcribed()
        seg, w = next((s, w) for s in ws.session.segments for w in rf.open_required(s) if w.get("suggestions"))
        before = seg["text"]
        self.assertEqual(self.flow.apply_suggestion(ws, seg["id"], w["id"], ACTOR, draft_pending=True).code,
                         "save_edit_first")
        self.assertEqual(seg["text"], before)
        self.assertIsNone(self.flow.apply_suggestion(ws, seg["id"], w["id"], ACTOR, draft_pending=False))
        self.assertNotEqual(seg["text"], before)
        self.assertEqual(seg["original_text"], before)
        self.assertEqual(w["resolution"]["action"], "accepted_suggestion")
        self.assertIn("transcript_suggestion_accepted", self.events(ws))

    def test_dismiss_needs_a_written_reason(self):
        ws = self.transcribed()
        seg = self.first_with_required(ws)
        w = rf.open_required(seg)[0]
        self.assertEqual(self.flow.dismiss(ws, seg["id"], w["id"], " ", ACTOR).code, "reason_required")
        self.assertIsNone(self.flow.dismiss(ws, seg["id"], w["id"], "not said in audio", ACTOR))
        self.assertEqual(w["review_status"], "dismissed")
        last = self.audit.events(ws.encounter_id)[-1]
        self.assertNotIn("not said", json.dumps(last.details))

    def test_a_decision_without_its_audit_record_is_rolled_back(self):
        ws = self.transcribed()
        seg = self.first_with_required(ws)
        w = rf.open_required(seg)[0]
        with mock.patch.object(self.audit, "record", side_effect=RuntimeError("disk full")):
            fb = self.flow.keep_as_heard(ws, seg["id"], w["id"], ACTOR)
        self.assertEqual(fb.code, "audit_failed")
        current = ws.session.warning(seg["id"], w["id"])  # the session was restored from its snapshot
        self.assertEqual(current.get("review_status", "open"), "open")
        self.assertNotIn("resolution", current)

    def test_invalid_reviewer_label_is_refused(self):
        ws = self.transcribed()
        seg = self.first_with_required(ws)
        w = rf.open_required(seg)[0]
        self.assertEqual(self.flow.keep_as_heard(ws, seg["id"], w["id"], "x").code, "reviewer_invalid")

    def test_highlighting_follows_warning_word_positions(self):
        ws = self.transcribed()
        seg, w = next((s, w) for s in ws.session.segments for w in s["warnings"] if w["type"] == "allergy")
        tokens = rf.marked_tokens(seg)
        self.assertEqual([t for t, _ in tokens], seg["text"].split())
        self.assertIn(tokens[w["word_indices"][0]][1], ("allergy", "check"))
        self.flow.save_and_next(ws, seg["id"], seg["text"] + " نص", True, ACTOR)
        self.assertTrue(all(k is None for _, k in rf.marked_tokens(seg)))  # edited: no marks on wrong words

    def test_discard_keeps_a_draft_and_deletes_nothing(self):
        ws = self.transcribed()
        seg = self.first_with_required(ws)
        self.flow.keep_as_heard(ws, seg["id"], rf.open_required(seg)[0]["id"], ACTOR)
        enc = ws.encounter
        new = self.flow.discard(ws)
        self.assertEqual(new.phase, "new")
        self.assertTrue(enc.transcript_with_warnings.is_file())
        self.assertEqual(len(list(enc.reviews.glob("*_review_in_review_*.json"))), 1)


class ApprovalAndHandoffTests(FlowTestCase):
    def test_approval_is_blocked_until_every_rule_is_met(self):
        ws = self.transcribed()
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual(fb.code, "approval_blocked")
        self.assertIsNone(result)
        codes = [c for c, _ in self.flow.blockers(ws, ACTOR, True)]
        self.assertEqual(codes, ["unreviewed", "open_required", "speakers_unverified", "save_edit_first"])
        self.assertNotIn("transcript_created", self.events(ws))
        review_everything(self.flow, ws)
        self.assertEqual(self.flow.approve_and_hand_off(ws, False, ACTOR, False)[0].code, "attest_required")
        self.assertEqual(self.flow.approve_and_hand_off(ws, True, ACTOR, True)[0].code, "approval_blocked")
        self.assertFalse(ws.session.is_approved)

    def test_an_unconfirmed_speaker_never_reaches_the_orchestrator(self):
        """Everything else is reviewed; one segment's speaker is still only a proposal, or uncertain in any way."""
        ws = self.transcribed()
        review_everything(self.flow, ws)
        self.assertEqual(self.flow.blockers(ws, ACTOR, False), [])
        seg = next(x for x in ws.session.segments if x["text"].strip())
        verified = copy.deepcopy(seg["speaker"])
        with mock.patch.object(self.flow.orchestrator, "start", wraps=self.flow.orchestrator.start) as start:
            for status in ("proposed", "uncertain", "mixed", "possible_overlap", "additional_speaker", "unassigned"):
                with self.subTest(status):
                    seg["speaker"] = {k: v for k, v in verified.items() if not k.startswith("verified_")}
                    seg["speaker"].update(status=status, role="unknown")
                    self.assertEqual(self.flow.blockers(ws, ACTOR, False), [("speakers_unverified", {"n": 1})])
                    fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
                    self.assertEqual((fb.code, result), ("approval_blocked", None))
                    self.flow.hand_off(ws)  # the later step on its own is no way round the approval
                    start.assert_not_called()
            self.assertIsNone(self.flow.set_segment_speaker(ws, seg["id"], "unknown", ACTOR))  # the clinician decides
            self.assertEqual(self.flow.approve_and_hand_off(ws, True, ACTOR, False)[0].code, "handed_off")
            start.assert_called_once()

    def test_approved_transcript_becomes_the_encounter_transcript(self):
        ws, result = self.approved()
        enc = result.encounter
        self.assertIs(enc.state, State.TRANSCRIBED)
        self.assertEqual(enc.encounter_id, ws.encounter_id)
        self.assertEqual(validate("transcript", enc.transcript), [])
        approved = {segment_number(s["id"]): s["text"] for s in ws.session.segments}
        self.assertEqual({s["id"]: s["text"] for s in enc.transcript["segments"]}, approved)
        events = self.events(ws)
        self.assertLess(events.index("transcript_review_approved"), events.index("transcript_created"))
        self.assertTrue(self.audit.verify_chain().ok)
        details = json.dumps([e.details for e in self.audit.events(ws.encounter_id)], ensure_ascii=False)
        for text in approved.values():
            self.assertNotIn(text, details)

    def test_orchestrator_refuses_an_unreviewed_transcript(self):
        ws = self.transcribed()
        # even with a valid consent passed to the orchestrator, the module refuses an unreviewed transcript
        result = self.orch.start(ws.encounter_id, handoff.audio_ref(ws.encounter, self.root),
                                 **consent.start_arguments(ws.encounter, session_key=ws.session_key))
        self.assertFalse(result.ok)
        self.assertEqual(result.reasons, ("module_failed:transcriber",))
        self.assertEqual(self.audit.events(ws.encounter_id)[-1].details["error"], "TranscriptNotApproved")

    def test_any_audio_in_the_root_without_a_review_is_refused(self):
        require("arabic_visits")
        shutil.copy(SAMPLE_AUDIO / "visit_002" / "full_visit.wav", self.root / "visit.wav")
        result = self.orch.start("enc_raw", "visit.wav", consent=True, recorded_by=ACTOR)  # consent claimed by the caller: still refused
        self.assertEqual(result.reasons, ("module_failed:transcriber",))

    def test_tampered_approval_or_audio_is_refused(self):
        ws, _ = self.approved()
        ref = handoff.audio_ref(ws.encounter, self.root)
        args = consent.start_arguments(ws.encounter, session_key=ws.session_key)
        self.assertTrue(self.orch.start(ws.encounter_id, ref, **args).ok)  # unchanged: accepted again
        approved_path, handoff_path = handoff.latest_approved(ws.encounter)
        doc = json.loads(approved_path.read_text(encoding="utf-8"))
        doc["segments"][0]["text"] = doc["segments"][0]["original_text"] = "نص آخر"
        approved_path.chmod(0o600)
        approved_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.orch.start(ws.encounter_id, ref, **args).reasons, ("module_failed:transcriber",))
        doc["segments"][0]["review"] = {"status": "unreviewed", "reviewed_by": None, "reviewed_at": None}
        approved_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        h = json.loads(handoff_path.read_text(encoding="utf-8"))
        h["source_transcript"]["sha256"] = handoff._sha256(approved_path)  # checksum "fixed" by the attacker
        handoff_path.chmod(0o600)
        handoff_path.write_text(json.dumps(h), encoding="utf-8")
        with self.assertRaises(handoff.TranscriptNotApproved):  # the approval gate itself still refuses
            handoff.load_approved(ws.encounter_id, ws.encounter.processed_audio)

    def test_changed_audio_is_refused(self):
        ws, _ = self.approved()
        with open(ws.encounter.processed_audio, "ab") as f:
            f.write(b"\0\0")
        result = self.orch.start(ws.encounter_id, handoff.audio_ref(ws.encounter, self.root),
                                 **consent.start_arguments(ws.encounter, session_key=ws.session_key))
        self.assertEqual(result.reasons, ("module_failed:transcriber",))

    def speaker_labelled(self, roles: dict[str, str]) -> object:
        """Approve with these clinician-verified speakers (others as reviewed by review_everything)."""
        ws = self.transcribed()
        review_everything(self.flow, ws)
        for sid, role in roles.items():
            self.assertIsNone(self.flow.set_segment_speaker(ws, sid, role, ACTOR))
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual(fb.code, "handed_off", (fb, result and result.reasons))
        return result.encounter

    def test_note_citing_the_other_speaker_is_blocked_by_the_team_guardrail(self):
        # the demo note (tests.fixtures) cites segment 1 as the patient and segment 2 as the doctor
        enc = self.speaker_labelled({"seg_0001": "doctor", "seg_0002": "patient"})
        result = self.orch.draft_note(enc)
        self.assertFalse(result.ok)
        self.assertEqual(result.reasons, ("speaker_attribution",))
        self.assertIsNone(enc.note)

    def test_full_team_flow_after_handoff(self):
        enc = self.speaker_labelled({"seg_0001": "patient", "seg_0002": "doctor"})  # as the demo note cites them
        self.assertTrue(self.orch.draft_note(enc).ok)
        blocked = self.orch.decide_note(enc, "approved", ACTOR)  # contract v1.1: suggestions need a decision first
        self.assertEqual(blocked.reasons, ("suggestions_unreviewed",))
        for section in enc.note["sections"]:
            for st in section["statements"]:
                if st["kind"] == "suggestion":
                    self.assertTrue(self.orch.review_suggestion(enc, st["id"], "accepted", ACTOR).ok)
        decision = self.orch.decide_note(enc, "approved", ACTOR)
        self.assertTrue(decision.ok, decision.reasons)
        self.assertTrue(self.orch.refer(enc).ok)
        self.assertIs(enc.state, State.REFERRAL_READY)

    def test_handoff_passes_the_verified_consent_to_the_orchestrator(self):
        ws, result = self.approved()
        record = consent.require(ws.encounter, session_key=ws.session_key)
        started = [e for e in self.audit.events(ws.encounter_id) if e.stage == "orchestrator" and e.event_type == "consent_recorded"]
        self.assertEqual([e.actor for e in started], [record["recorded_by"]])  # the clinician who confirmed the consent
        self.assertEqual(record["recorded_by"], ACTOR)

    def test_no_valid_consent_never_reaches_the_orchestrator(self):
        for case in ("withdrawn", "other_session", "malformed_recorder"):
            with self.subTest(case):
                ws = self.transcribed()
                review_everything(self.flow, ws)
                spy = mock.Mock()
                self.flow.orchestrator = spy
                if case == "withdrawn":
                    self.flow.withdraw_consent(ws, ACTOR)
                elif case == "other_session":
                    ws.session_key = "f" * 32
                else:
                    record = consent.read(ws.encounter)
                    record["recorded_by"] = "x"  # too short for a clinician label
                    consent._write(ws.encounter, record)
                fb, result = self.flow.hand_off(ws)
                self.assertEqual(fb.level, "error")
                self.assertIn(fb.code, ("consent_withdrawn", "consent_mismatch", "consent_required"))
                self.assertIsNone(result)
                spy.start.assert_not_called()
                self.flow.orchestrator = self.orch

    def test_failed_handoff_is_shown_and_can_be_retried(self):
        ws = self.transcribed()
        review_everything(self.flow, ws)
        failing = mock.Mock()
        failing.start.return_value = mock.Mock(ok=False, reasons=("module_failed:transcriber",))
        self.flow.orchestrator = failing
        fb, _ = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual(fb.code, "handoff_failed")
        self.assertEqual(ws.phase, "review")
        self.assertTrue(ws.session.is_approved)
        self.flow.orchestrator = self.orch
        fb, result = self.flow.hand_off(ws)
        self.assertTrue(result.ok)
        self.assertEqual(ws.phase, "handed_off")


class WholeConversationApprovalTests(FlowTestCase):
    """The React conversation view: one attested approval confirms the conversation; safety items stay individual."""

    def decide_required(self, ws):
        for seg in ws.session.segments:
            for w in rf.open_required(seg):
                self.assertIsNone(self.flow.keep_as_heard(ws, seg["id"], w["id"], ACTOR))
            sp = seg.get("speaker")
            if sp and seg["text"].strip() and sp["status"] not in ("confirmed", "corrected"):
                role = sp["proposed_role"] if sp["status"] == "proposed" else "unknown"
                self.assertIsNone(self.flow.set_segment_speaker(ws, seg["id"], role, ACTOR))

    def test_required_items_and_speakers_still_block_and_nothing_is_marked(self):
        ws = self.transcribed()
        codes = [c for c, _ in self.flow.blockers(ws, ACTOR, False, confirm_all=True)]
        self.assertNotIn("unreviewed", codes)  # no per-segment confirmation is asked for
        self.assertIn("open_required", codes)
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False, confirm_all=True)
        self.assertEqual((fb.code, result), ("approval_blocked", None))
        self.assertTrue(all(s["review"]["status"] != "reviewed" for s in ws.session.segments))
        self.assertNotIn("transcript_review_approved", self.events(ws))

    def test_attestation_is_required_and_approval_confirms_every_segment_once(self):
        ws = self.transcribed()
        self.decide_required(ws)
        self.assertEqual(self.flow.blockers(ws, ACTOR, False, confirm_all=True), [])
        self.assertIn("unreviewed", [c for c, _ in self.flow.blockers(ws, ACTOR, False)])  # Streamlit flow unchanged
        fb, _ = self.flow.approve_and_hand_off(ws, False, ACTOR, False, confirm_all=True)
        self.assertEqual(fb.code, "attest_required")  # never approved without the explicit attestation
        self.assertTrue(all(s["review"]["status"] != "reviewed" for s in ws.session.segments))
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False, confirm_all=True)
        self.assertEqual(fb.code, "handed_off", (fb, result and result.reasons))
        self.assertTrue(ws.session.is_approved)
        self.assertTrue(all(s["review"]["status"] == "reviewed" and s["review"]["reviewed_by"] == ACTOR for s in ws.session.segments))
        approved = [e for e in self.audit.events(ws.encounter_id) if e.event_type == "transcript_review_approved"]
        self.assertEqual(len(approved), 1)
        self.assertEqual(approved[0].details["confirmed_by_approval"], len(ws.session.segments))
        self.assertFalse(any("listen" in e.event_type or "play" in e.event_type for e in self.audit.events(ws.encounter_id)))
        seg = ws.session.segments[0]  # the approved transcript can not be changed any more
        self.assertEqual(self.flow.save_text(ws, seg["id"], seg["text"] + " x", ACTOR).code, "read_only")

    def test_a_failed_approval_leaves_no_segment_marked(self):
        ws = self.transcribed()
        self.decide_required(ws)
        with mock.patch.object(self.audit, "record", side_effect=RuntimeError("disk full")):
            fb, _ = self.flow.approve_and_hand_off(ws, True, ACTOR, False, confirm_all=True)
        self.assertEqual(fb.code, "audit_failed")
        self.assertFalse(ws.session.is_approved)
        self.assertTrue(all(s["review"]["status"] != "reviewed" for s in ws.session.segments))


class ProposedGuardrailTests(FlowTestCase):
    def ctx(self, enc_id, transcript, checkpoint="before_approval"):
        return GuardrailContext(checkpoint, enc_id, transcript, None, None, 0.6)

    def test_guardrail_accepts_the_approved_review_and_doctor_corrections(self):
        self.orch = self.orchestrator(extra=(transcript_review_guardrail,))
        self.flow.orchestrator = self.orch
        ws, result = self.approved()
        enc = result.encounter
        self.assertEqual(transcript_review_guardrail(self.ctx(enc.encounter_id, enc.transcript)), [])
        seg = enc.transcript["segments"][2]
        self.assertTrue(self.orch.correct_segment(enc, seg["id"], seg["text"] + " ok", ACTOR).ok)

    def test_guardrail_blocks_unreviewed_or_altered_transcripts(self):
        ws, result = self.approved()
        doc = json.loads(json.dumps(result.encounter.transcript))
        doc["segments"][1]["text"] = "changed without a correction"
        found = transcript_review_guardrail(self.ctx(ws.encounter_id, doc))
        self.assertEqual([v.guardrail for v in found], [GUARDRAIL])
        self.assertNotIn("changed", found[0].reason)
        self.assertEqual([v.guardrail for v in transcript_review_guardrail(self.ctx("enc_other", doc))], [GUARDRAIL])


@unittest.skipIf(os.environ.get("RAFIQ_SKIP_INTEGRATION") == "1", "integration disabled")
@unittest.skipUnless(asr_engine.checkpoint_path("turbo", asr_engine.DEFAULT_DOWNLOAD_ROOT).is_file(),
                     "Whisper Turbo checkpoint not cached (tests never download)")
class RealWhisperFlowTest(FlowTestCase):
    engine = None  # the real WhisperEngine

    def test_both_synthetic_visits_end_to_end(self):
        for demo, expected_min in (("visit_001", 20), ("visit_002", 15)):
            with self.subTest(demo):
                ws = self.transcribed(demo)
                info = rf.summary(ws.session)
                self.assertGreaterEqual(info["total"], expected_min)
                self.assertGreater(info["open_required"], 0)  # medical items were found and wait for a decision
                review_everything(self.flow, ws)
                t0 = time.perf_counter()
                fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
                handoff_s = time.perf_counter() - t0
                self.assertTrue(result.ok, result.reasons)
                self.assertEqual(validate("transcript", result.encounter.transcript), [])
                self.assertLess(handoff_s, 5.0)  # far below the orchestrator's 30 s module timeout
                meta = ws.encounter.read_metadata()
                print(f"\n[real whisper flow] {demo}: segments={info['total']} required={info['open_required']} "
                      f"asr={meta['asr']['transcribe_seconds']}s device={meta['asr']['device']} "
                      f"handoff={handoff_s:.2f}s", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
