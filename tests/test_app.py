"""Tests for the workflow controller (ui/controller.py) and the Gradio handler layer (ui/transcription_app.py).

Most tests inject a fake Whisper (stored synthetic visit_002 output) so they run
in seconds; RealWhisperTest runs the real model on synthetic visit_001 audio
(skipped when RAFIQ_SKIP_INTEGRATION=1 or the Turbo checkpoint is not cached).
Browser-level tests live in tests/ui_audit/audit_app.mjs.

Run:  .venv/bin/python -m unittest tests.test_app -v
"""

import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT / "ui"))
sys.path.insert(0, str(ROOT))

import asr_engine  # noqa: E402
from controller import DEMOS, Workflow  # noqa: E402
from media import MediaRegistry  # noqa: E402
from tests.local_data import require  # noqa: E402
from tests.test_pipeline import fake_engine_factory  # noqa: E402
from transcript_validation import validate_transcript  # noqa: E402

V1_AUDIO = ROOT / "data" / "sample_audio" / "visit_001" / "full_visit.wav"
V2_AUDIO = ROOT / "data" / "sample_audio" / "visit_002" / "full_visit.wav"
PROTECTED = [V1_AUDIO, V2_AUDIO, ROOT / "data" / "transcripts" / "visit_002" / "transcript.json",
             ROOT / "data" / "transcripts" / "visit_002" / "transcript_with_warnings.json"]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        asr_engine.clear_model_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "encounters"
        self.registry = MediaRegistry([self.base, ROOT / "data" / "sample_audio"])
        self.wf = Workflow(self.registry, encounters_base=self.base, engine_factory=fake_engine_factory(), tick=0.05)

    def tearDown(self):
        asr_engine.clear_model_cache()
        self.tmp.cleanup()

    def consented(self, wf=None, ws=None, mode="upload"):
        """A workspace after the reviewer confirmed the patient's consent."""
        wf = wf or self.wf
        ws = ws or wf.new_workspace()
        ws.input_mode, ws.reviewer = mode, ws.reviewer or "dr_test"
        wf.dispatch(ws, "consent", {"value": "true"})
        self.assertTrue(wf.has_consent(ws), ws.intake_error)
        return ws

    def ready_review(self, reviewer="dr_test"):
        ws = self.consented()
        self.wf.set_audio(ws, str(V2_AUDIO), "upload")
        list(self.wf.start(ws, reviewer))
        self.assertEqual(ws.screen, "review", ws.progress)
        return ws

    def go(self, ws, seg_id):
        self.wf.open_segment(ws, seg_id)
        return self.wf.segment(ws)

    @staticmethod
    def penicillin_segment(ws) -> str:
        """The allergy statement, found by what it says (its number depends on the segmentation)."""
        return next(s["id"] for s in ws.review.segments if "البنسليم" in s["original_text"])

    def resolve_all_required(self, ws):
        for w in self.wf.open_required(self.wf.segment(ws)):
            self.wf.dispatch(ws, "confirm", {"warning": w["id"]})


class IntakeTests(Base):
    def test_upload_valid_and_invalid(self):
        ws = self.consented()
        self.wf.set_audio(ws, str(V2_AUDIO), "upload")
        self.assertAlmostEqual(ws.pending.duration_s, 46.85, delta=0.05)
        bad = Path(self.tmp.name) / "bad.mp3"
        bad.write_text("nope", encoding="utf-8")
        self.wf.set_audio(ws, str(bad), "upload")
        self.assertIsNone(ws.pending)
        self.assertIn("could not be read", ws.intake_error)

    def test_demo_registers_a_preview_token_and_remove_revokes_it(self):
        ws = self.wf.new_workspace()
        self.wf.dispatch(ws, "demo", {"value": "demo2"})
        token = ws.pending.preview_token
        self.assertEqual(self.registry.resolve(token), DEMOS["demo2"].resolve())
        self.wf.dispatch(ws, "remove_audio", {})
        self.assertIsNone(ws.pending)
        self.assertIsNone(self.registry.resolve(token))
        self.wf.dispatch(ws, "demo", {"value": "../../etc/passwd"})  # unknown demo ids are ignored
        self.assertIsNone(ws.pending)

    def test_start_requires_reviewer_and_audio(self):
        ws = self.wf.new_workspace()
        list(self.wf.start(ws, "dr_test"))
        self.assertEqual((ws.screen, ws.intake_error), ("new", "Record or upload a recording first."))
        self.wf.set_audio(ws, str(V2_AUDIO), "upload")
        list(self.wf.start(ws, "x"))
        self.assertEqual(ws.screen, "new")
        self.assertIn("reviewer ID", ws.intake_error)

    def test_settings_whitelisted(self):
        ws = self.wf.new_workspace()
        self.wf.dispatch(ws, "setting", {"key": "model", "value": "large-v3"})
        self.wf.dispatch(ws, "setting", {"key": "model", "value": "tiny"})
        self.wf.dispatch(ws, "setting", {"key": "ui", "value": "he"})
        self.assertEqual((ws.settings["model"], ws.lang), ("large-v3", "he"))


class ProcessingTests(Base):
    def test_real_progress_then_review(self):
        ws = self.consented()
        self.wf.set_audio(ws, str(V2_AUDIO), "upload")
        seen = [(w.screen, w.progress.get("stage")) for w in self.wf.start(ws, "dr_test")]
        self.assertEqual(seen[0], ("processing", "validate"))
        self.assertEqual(ws.screen, "review")
        self.assertFalse(ws.busy)
        self.assertEqual(self.registry.resolve(ws.media_token), ws.encounter.processed_audio.resolve())
        self.assertEqual(len(ws.review.segments), 20)  # review units: the dose and its frequency are one sentence
        self.assertEqual(len(ws.review.transcript["segmentation"]["whisper_segments"]), 21)  # Whisper's own output is kept

    def test_duplicate_start_refused_while_busy(self):
        ws = self.wf.new_workspace()
        self.wf.set_audio(ws, str(V2_AUDIO), "upload")
        ws.busy = True
        list(self.wf.start(ws, "dr_test"))
        self.assertEqual(ws.message[0], "err")
        self.assertEqual(list(self.base.glob("encounter_*")), [])    # nothing was started

    def test_failure_then_retry_keeps_previous_encounter(self):
        wf = Workflow(self.registry, encounters_base=self.base, tick=0.05,
                      engine_factory=fake_engine_factory({"text": "", "segments": [], "language": "ar"}))
        ws = self.consented(wf)
        wf.set_audio(ws, str(V2_AUDIO), "upload")
        list(wf.start(ws, "dr_test"))
        self.assertEqual((ws.screen, ws.progress["error"]["code"]), ("processing", "no_speech"))
        self.assertFalse(ws.busy)
        first = ws.encounter.root
        wf.engine_factory = fake_engine_factory()   # e.g. the problem was fixed: retry
        list(wf.start(ws, None))                    # a new encounter needs its own consent
        self.assertEqual((ws.screen, ws.encounter.root), ("new", first))
        self.consented(wf, ws)
        list(wf.start(ws, None))                    # retry reuses the reviewer and the pending recording
        self.assertEqual(ws.screen, "review")
        self.assertTrue(first.is_dir())             # failed encounter kept, not deleted
        self.assertNotEqual(first, ws.encounter.root)


class ReviewTests(Base):
    def test_save_next_requires_explicit_check(self):
        ws = self.ready_review()
        self.wf.dispatch(ws, "save_next", {"text": self.wf.segment(ws)["text"], "checked": False})
        self.assertEqual((ws.index, ws.message[0]), (0, "err"))
        self.wf.dispatch(ws, "save_next", {"text": self.wf.segment(ws)["text"], "checked": True})
        self.assertEqual(ws.index, 1)
        self.assertEqual(ws.review.segments[0]["review"]["status"], "reviewed")

    def test_save_next_requires_resolved_warnings_and_never_resolves_them(self):
        ws = self.ready_review()
        seg = self.go(ws, "seg_0010")
        required = self.wf.open_required(seg)
        self.assertGreaterEqual(len(required), 2)
        self.wf.dispatch(ws, "save_next", {"text": seg["text"], "checked": True})
        self.assertEqual((ws.index, len(self.wf.open_required(seg))), (10, len(required)))
        self.assertIn(str(len(required)), ws.message[1])
        self.resolve_all_required(ws)
        self.wf.dispatch(ws, "save_next", {"text": seg["text"], "checked": True})
        self.assertEqual(ws.index, 11)

    def test_edit_reopens_confirmations_and_requires_new_review(self):
        ws = self.ready_review()
        seg = self.go(ws, self.penicillin_segment(ws))
        self.resolve_all_required(ws)
        self.wf.dispatch(ws, "save_next", {"text": seg["text"], "checked": True})
        self.assertEqual(seg["review"]["status"], "reviewed")
        self.go(ws, seg["id"])
        self.wf.dispatch(ws, "save_next", {"text": seg["text"] + " كمان", "checked": True})
        self.assertEqual(seg["review"]["status"], "unreviewed")
        self.assertTrue(self.wf.open_required(seg))
        self.assertIn("re-opened", ws.message[1])
        self.assertTrue(seg["corrected"])
        self.assertEqual(seg["original_text"], "وعندي حساسية من البنسليم")

    def test_unsaved_edits_survive_navigation(self):
        ws = self.ready_review()
        self.go(ws, "seg_0005")
        self.wf.dispatch(ws, "prev", {"text": "نص معدّل غير محفوظ"})
        self.assertEqual(ws.index, 4)
        self.wf.dispatch(ws, "transcript", {"text": self.wf.segment(ws)["text"]})
        self.wf.dispatch(ws, "open", {"value": "seg_0005"})
        self.assertEqual(self.wf.editor_text(ws), "نص معدّل غير محفوظ")
        self.assertEqual(ws.message[0], "info")
        self.assertFalse(ws.review.segment("seg_0005")["corrected"])   # nothing saved without Save & Next
        self.wf.dispatch(ws, "discard", {})
        self.assertEqual(self.wf.editor_text(ws), ws.review.segment("seg_0005")["original_text"])

    def test_apply_suggestion_only_on_explicit_action_and_not_over_a_draft(self):
        ws = self.ready_review()
        seg = self.go(ws, self.penicillin_segment(ws))
        w = self.wf.open_required(seg)[0]
        self.assertEqual(seg["text"], "وعندي حساسية من البنسليم")
        self.wf.dispatch(ws, "apply", {"warning": w["id"], "index": "0", "text": seg["text"] + " تعديل"})
        self.assertIn("Save or discard", ws.message[1])
        self.assertEqual(seg["text"], "وعندي حساسية من البنسليم")
        self.wf.dispatch(ws, "discard", {})
        self.wf.dispatch(ws, "apply", {"warning": w["id"], "index": "0", "text": seg["text"]})
        self.assertEqual(seg["text"], "وعندي حساسية من البنسلين")
        self.assertEqual(w["resolution"]["action"], "accepted_suggestion")

    def test_dismiss_requires_reason_and_reset_restores(self):
        ws = self.ready_review()
        seg = self.go(ws, "seg_0010")
        w = self.wf.open_required(seg)[0]
        self.wf.dispatch(ws, "dismiss", {"warning": w["id"], "reason": " "})
        self.assertEqual(w["review_status"], "open")
        self.wf.dispatch(ws, "dismiss", {"warning": w["id"], "reason": "clinically irrelevant here"})
        self.assertEqual(w["review_status"], "dismissed")
        self.wf.dispatch(ws, "save_next", {"text": seg["text"] + " x", "checked": False})
        self.wf.dispatch(ws, "open", {"value": "seg_0010"})
        self.wf.dispatch(ws, "reset", {})
        self.assertEqual((seg["text"], seg["corrected"]), (seg["original_text"], False))

    def test_multiple_warnings_navigation(self):
        ws = self.ready_review()
        self.go(ws, "seg_0010")
        n = len(self.wf.required_warnings(self.wf.segment(ws)))
        for _ in range(n + 2):
            self.wf.dispatch(ws, "warn_nav", {"value": "1"})
        self.assertEqual(ws.warn_index, n - 1)
        self.wf.dispatch(ws, "warn_nav", {"value": "-1"})
        self.assertEqual(ws.warn_index, n - 2)


class ApprovalTests(Base):
    def review_everything(self, ws):
        for i in range(len(ws.review.segments)):
            self.wf.goto(ws, i)
            self.resolve_all_required(ws)
            seg = self.wf.segment(ws)
            sp = seg.get("speaker")
            if sp and seg["text"].strip():  # the clinician decides who spoke (proposal if any, else unknown)
                self.wf.dispatch(ws, "speaker", {"value": sp["proposed_role"] if sp["status"] == "proposed" else "unknown"})
            self.wf.dispatch(ws, "save_next", {"text": self.wf.segment(ws)["text"], "checked": True})
        self.assertEqual(ws.screen, "summary")

    def test_incomplete_review_cannot_be_approved(self):
        ws = self.ready_review()
        self.wf.dispatch(ws, "summary", {})
        self.wf.dispatch(ws, "approve", {"reviewer": "dr_test", "attest": True})
        self.assertNotEqual(ws.screen, "done")
        self.assertTrue(ws.blockers)
        self.wf.dispatch(ws, "next_attention", {})
        self.assertEqual((ws.screen, ws.index), ("review", 0))

    def test_drafts_and_attestation_block_approval_then_explicit_approval_exports(self):
        ws = self.ready_review()
        self.review_everything(ws)
        ws.drafts["seg_0003"] = "مسودة"
        self.wf.dispatch(ws, "approve", {"reviewer": "dr_test", "attest": True})
        self.assertNotEqual(ws.screen, "done")
        ws.drafts.clear()
        self.wf.dispatch(ws, "approve", {"reviewer": "dr_test", "attest": False})
        self.assertIn("attestation", " ".join(ws.blockers))
        self.wf.dispatch(ws, "approve", {"reviewer": "dr_test", "attest": True})
        self.assertEqual(ws.screen, "done")
        approved = json.loads((ROOT / ws.exported["transcript"]).read_text(encoding="utf-8"))
        validate_transcript(approved)
        self.assertEqual(approved["review_status"], "clinician_approved")
        handoff = json.loads((ROOT / ws.exported["handoff"]).read_text(encoding="utf-8"))
        self.assertEqual([s["id"] for s in handoff["segments"]], [s["id"] for s in ws.review.segments])  # nothing left out
        self.assertEqual(len(handoff["segments"]), 20)
        self.assertTrue(str(ROOT / ws.exported["folder"]).startswith(str(ws.encounter.root)))

    def test_new_encounter_asks_and_preserves_everything(self):
        ws = self.ready_review()
        root = ws.encounter.root
        self.wf.dispatch(ws, "save_next", {"text": self.wf.segment(ws)["text"], "checked": True})
        self.wf.dispatch(ws, "new", {"text": "تعديل غير محفوظ"})
        self.assertTrue(ws.confirm_new)
        self.assertEqual(ws.screen, "review")
        token = ws.media_token
        self.wf.dispatch(ws, "new_confirm", {})
        self.assertEqual((ws.screen, ws.review, ws.reviewer), ("new", None, "dr_test"))
        self.assertIsNone(self.registry.resolve(token))
        self.assertTrue((root / "original.wav").is_file())
        drafts = list((root / "reviews").glob("*_review_in_review_*.json"))
        self.assertEqual(len(drafts), 1)                       # progress saved before resetting


class IsolationTests(Base):
    def test_workspaces_and_tokens_are_independent(self):
        a, b = self.ready_review("dr_a"), self.ready_review("dr_b")
        self.assertIsNot(a.review, b.review)
        self.assertNotEqual(a.encounter.root, b.encounter.root)
        self.assertNotEqual(a.media_token, b.media_token)
        self.wf.dispatch(a, "save_next", {"text": "تعديل من الجلسة أ", "checked": True})
        self.assertTrue(a.review.segments[0]["corrected"])
        self.assertFalse(b.review.segments[0]["corrected"])

    def test_registry_refuses_files_outside_allowed_roots(self):
        with self.assertRaises(PermissionError):
            self.registry.register(ROOT / "transcription" / "medical_lexicon.json")
        self.assertIsNone(self.registry.resolve("forged-token"))


class GradioLayerTests(Base):
    def setUp(self):
        super().setUp()
        import transcription_app
        self.app = transcription_app.App(self.wf)
        self.hashes = {p: sha(p) for p in PROTECTED}

    def evt(self, **data):
        return types.SimpleNamespace(_data=data)

    def test_handlers_drive_the_four_screens(self):
        out = self.app.on_load()
        ws = out[0]
        self.assertIn("Start a new encounter", out[3])
        self.assertFalse(out[4]["visible"] or out[5]["visible"])  # no recorder or uploader before the consent
        self.app.on_audio(ws, str(V2_AUDIO), "upload")
        self.assertIsNone(ws.pending)
        self.consented(ws=ws)
        self.app.on_audio(ws, str(V2_AUDIO), "upload")
        frames = list(self.app.on_start(ws, self.evt(action="start", reviewer="dr_test")))
        self.assertIn("proc", frames[0][7]["value"])
        out = frames[-1]
        self.assertTrue(out[8]["visible"])
        review_html = out[8]["value"]
        seg = ws.review.segments[0]
        self.assertIn(f"data-start='{seg['start']}'", review_html)
        self.assertIn("/rq-media/", review_html)
        out = self.app.on_click(ws, self.evt(action="transcript", text=seg["text"]))
        self.assertTrue(out[9]["visible"])
        out = self.app.on_click(ws, self.evt(action="summary"))
        self.assertTrue(out[10]["visible"])
        for p, h in self.hashes.items():
            self.assertEqual(sha(p), h, p.name)

    def test_transcript_text_is_escaped(self):
        ws = self.ready_review()
        seg = self.wf.segment(ws)
        self.wf.dispatch(ws, "save_next", {"text": "<script>alert(1)</script>", "checked": False})
        self.wf.goto(ws, 0)
        html = self.app.outputs(ws)[8]["value"]
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertEqual(seg["text"], "<script>alert(1)</script>")  # stored as typed, rendered safely


@unittest.skipIf(os.environ.get("RAFIQ_SKIP_INTEGRATION") == "1", "integration disabled")
@unittest.skipUnless(asr_engine.checkpoint_path("turbo", asr_engine.DEFAULT_DOWNLOAD_ROOT).is_file(),
                     "Whisper Turbo checkpoint not cached (tests never download)")
class RealWhisperTest(unittest.TestCase):
    """Real end-to-end: synthetic visit_001 audio -> real Whisper Turbo -> guardrails -> review."""

    def test_visit_001_end_to_end(self):
        require("arabic_visits")
        asr_engine.clear_model_cache()
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "encounters"
            wf = Workflow(MediaRegistry([base, ROOT / "data" / "sample_audio"]), encounters_base=base, tick=0.2)
            ws = wf.new_workspace()
            wf.dispatch(ws, "demo", {"value": "demo1"})
            ws.reviewer = "dr_test"
            wf.dispatch(ws, "consent", {"value": "true"})
            stages = [w.progress.get("stage") for w in wf.start(ws, "dr_test")]
            self.assertEqual(ws.screen, "review", ws.progress)
            self.assertIn("transcribe", stages)
            meta = ws.encounter.read_metadata()
            self.assertEqual((meta["status"], meta["audio"]["source"]), ("ready_for_review", "demo"))
            self.assertGreater(len(ws.review.segments), 5)
            print(f"\n  visit_001 real E2E: {len(ws.review.segments)} segments, "
                  f"{meta['guardrails']['total']} warnings, ASR {meta['asr']['transcribe_seconds']}s on {meta['asr']['device']}")


if __name__ == "__main__":
    unittest.main()
