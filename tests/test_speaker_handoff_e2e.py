"""End to end with the team's REAL modules: stored Whisper Turbo output of a synthetic Arabic visit -> real speaker
identification (SpeechBrain ECAPA) -> clinician review in ReviewFlow -> Orchestrator.start (consent v1.1) -> the
real Documentation Agent (documentation_agent.draft_note) -> note decision.

Only Whisper is replaced by its stored output for this recording (whisper_turbo_mps.json, produced by the
production configuration) and the referral by the team's stub (no Person 3 module on main). Runs where SpeechBrain
is installed (isolated environment) and the local scenario exists; skipped with the reason elsewhere.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import jobs  # noqa: E402
import review_flow as rf  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import Orchestrator, OrchestratorConfig, State  # noqa: E402
from documentation_agent.draft_note import draft_note  # noqa: E402
from tests.fixtures import mock_referral_service  # noqa: E402
from tests.local_data import SAMPLE_AUDIO, require  # noqa: E402
from tests.test_diarization import _real_model_available  # noqa: E402
from tests.test_pipeline import fake_engine_factory  # noqa: E402
from tests.test_review_flow import wait  # noqa: E402

SCENARIO = SAMPLE_AUDIO / "arabic_synthetic" / "e2e_knee_01"
ACTOR = "dr_e2e"


@unittest.skipUnless(_real_model_available(), "SpeechBrain ECAPA not installed here (isolated environment only)")
class SpeakerLabelledHandoffTests(unittest.TestCase):
    def setUp(self):
        require("e2e_knee")
        import e2e_documentation_handoff as e2e
        self.e2e = e2e
        self.utts = json.loads((SCENARIO / "reference_utterances.json").read_text(encoding="utf-8"))
        raw = json.loads((SCENARIO / "whisper_turbo_mps.json").read_text(encoding="utf-8"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "audio"
        self.root.mkdir()
        for patcher in (mock.patch.dict(os.environ, {"RAFIQ_AUDIO_ROOT": str(self.root)}),
                        mock.patch.object(rf, "model_available", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.audit = AuditLog(Path(tmp.name) / "audit.db")
        self.orch = Orchestrator(transcriber=importlib.import_module("transcription.transcribe").transcribe,
                                 note_drafter=draft_note, referral_service=mock_referral_service, audit=self.audit,
                                 config=OrchestratorConfig(audio_root=self.root))
        self.flow = rf.ReviewFlow(self.audit, self.orch, root=self.root, jobs=jobs.JobRegistry(),
                                  engine_factory=fake_engine_factory(raw))
        self.ws = rf.ReviewWorkspace()
        self.flow.update_settings(self.ws, language="ar")
        self.assertIsNone(self.flow.confirm_consent(self.ws, "upload", ACTOR, "ar"))
        path = self.flow.stage_bytes(self.ws, (SCENARIO / "full_visit.wav").read_bytes())
        self.assertIsNone(self.flow.start(self.ws, path, kind="upload", actor=ACTOR, display_name="visit.wav"))
        wait(self.flow, self.ws)
        self.assertEqual(self.ws.phase, "review", self.ws.error)

    def truth(self, seg):
        return self.e2e.truth_role_at(self.utts, seg["start"], seg["end"])

    def review(self, *, correct_text: bool, roles: str = "confirm"):
        s = self.ws.session
        if roles == "confirm":
            for c in s.transcript["speakers"]["clusters"]:
                if c["proposed_role"] != "unknown":
                    self.assertIsNone(self.flow.set_speaker_role(self.ws, c["id"], c["proposed_role"], ACTOR))
        for seg in s.segments:
            if seg["text"].strip() and seg["speaker"]["status"] not in ("confirmed", "corrected"):
                role = "unknown" if roles == "unknown" else self.truth(seg)
                self.assertIsNone(self.flow.set_segment_speaker(self.ws, seg["id"], role, ACTOR))
            text = seg["text"]
            if correct_text and seg["text"].strip():
                said = self.e2e.said_in(self.utts, seg)
                if said is not None and self.e2e.norm(said) != self.e2e.norm(seg["text"]):
                    text = said
            for _ in range(3):
                for w in rf.open_required(seg):
                    self.assertIsNone(self.flow.keep_as_heard(self.ws, seg["id"], w["id"], ACTOR))
                fb = self.flow.save_and_next(self.ws, seg["id"], text, True, ACTOR)
                if fb.code != "resolve_warnings":
                    break
            self.assertIn(fb.code, ("saved", "all_reviewed"))
        fb, result = self.flow.approve_and_hand_off(self.ws, True, ACTOR, False)
        self.assertEqual(fb.code, "handed_off", self.flow.blockers(self.ws, ACTOR, False))
        return result.encounter

    def test_detected_roles_match_the_script(self):
        s = self.ws.session
        self.assertEqual(s.transcript["speakers"]["roles"]["status"], "proposed")
        for seg in s.segments:
            if seg["text"].strip():
                self.assertEqual(seg["speaker"]["status"], "proposed", seg["id"])
                self.assertEqual(seg["speaker"]["proposed_role"], self.truth(seg), seg["id"])

    def test_note_from_the_reviewed_speaker_labelled_transcript(self):
        enc = self.review(correct_text=True)
        team = enc.transcript["segments"]
        self.assertTrue(all(x["speaker"] in ("doctor", "patient") for x in team))
        result = self.orch.draft_note(enc)
        self.assertTrue(result.ok, result.reasons)
        stmts = {(sec["name"], st["kind"]): st for sec in enc.note["sections"] for st in sec["statements"]}
        speaker = {x["id"]: x["speaker"] for x in team}
        knee = stmts[("chief_complaint", "patient_statement")]
        allergy = stmts[("history", "patient_statement")]
        order = stmts[("plan", "doctor_statement")]
        self.assertIn("right knee pain for two weeks", knee["text"])
        self.assertIn("no allergies", allergy["text"])
        self.assertIn("X-ray of the knee", order["text"])
        self.assertEqual([speaker[i] for i in knee["source_ids"] + allergy["source_ids"]], ["patient", "patient"])
        self.assertEqual([speaker[i] for i in order["source_ids"]], ["doctor"])
        self.assertTrue(self.orch.decide_note(enc, "approved", ACTOR).ok)
        self.assertIs(enc.state, State.NOTE_APPROVED)
        self.assertTrue(self.audit.verify_chain().ok)

    def test_unreviewed_recognition_errors_are_refused_not_drafted(self):
        enc = self.review(correct_text=False)
        result = self.orch.draft_note(enc)
        self.assertFalse(result.ok)  # e.g. a doctor's question without "?" reads as an allergy assertion
        self.assertEqual(result.reasons, ("module_failed:note_drafter",))
        self.assertIsNone(enc.note)

    def test_without_speaker_roles_nothing_is_attributed(self):
        enc = self.review(correct_text=True, roles="unknown")
        self.assertTrue(all(x["speaker"] == "unknown" for x in enc.transcript["segments"]))
        result = self.orch.draft_note(enc)
        self.assertFalse(result.ok)
        self.assertIsNone(enc.note)


if __name__ == "__main__":
    unittest.main()
