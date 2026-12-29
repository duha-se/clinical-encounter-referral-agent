"""Tests for the review business logic (transcription/review/) and the Gradio handlers.

Synthetic transcripts + a synthetic ramp WAV are generated in temporary
folders. visit_002 files are only read; their hashes are checked unchanged.

Run:  .venv/bin/python -m unittest tests.test_review -v
"""

import copy
import hashlib
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

from guardrails import analyze_transcript  # noqa: E402
from review import (  # noqa: E402
    ApprovalError,
    AudioError,
    AudioSource,
    ReviewError,
    ReviewSession,
    approval_blockers,
    approve,
    export_approved,
    export_review,
)
from tests.local_data import require  # noqa: E402
from tests.test_guardrails import make_transcript  # noqa: E402
from transcript_validation import TranscriptValidationError, validate_transcript  # noqa: E402

V2 = ROOT / "data" / "transcripts" / "visit_002"
V2_PLAIN, V2_WARN = V2 / "transcript.json", V2 / "transcript_with_warnings.json"
V2_AUDIO = ROOT / "data" / "sample_audio" / "visit_002" / "full_visit.wav"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_ramp_wav(path: Path, seconds: float, rate: int = 16000) -> Path:
    n = int(seconds * rate)
    data = (np.arange(n) % 30000).astype("<i2")  # sample value encodes its own index
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(data.tobytes())
    return path


def synthetic(segments, clock=None):
    """Analyzed synthetic transcript + session with a deterministic clock."""
    t = analyze_transcript(make_transcript(segments))
    ticks = iter(range(10_000))
    return ReviewSession(t, clock=clock or (lambda: f"2026-12-10T10:{next(ticks) // 60:02d}:{next(ticks) % 60:02d}+00:00"))


def resolve_everything(s: ReviewSession, reviewer="dr_test"):
    for seg in s.segments:
        for w in seg["warnings"]:
            if w.get("source") == "guardrails" and w["review_status"] == "open":
                s.confirm_warning(seg["id"], w["id"], reviewer)
        s.mark_segment_reviewed(seg["id"], reviewer)


SEGMENTS = ["مرحبا يا دكتور", "وعندي حساسية من البنسلين", "باخد اتورفاستاتن بالليل", "الجو حلو اليوم"]


# --------------------------------------------------------------------------- #
class AudioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wav = write_ramp_wav(Path(self.tmp.name) / "ramp.wav", 3.0)
        self.audio = AudioSource.open(self.wav)

    def tearDown(self):
        self.tmp.cleanup()

    def test_exact_boundaries(self):
        sr, clip = self.audio.extract(1.0, 1.5)
        self.assertEqual(sr, 16000)
        self.assertEqual(len(clip), 8000)
        self.assertEqual(int(clip[0]), 16000)
        self.assertEqual(int(clip[-1]), 23999)

    def test_fractional_boundaries_cover_interval(self):
        first, last = self.audio.sample_range(0.10003, 0.20001)
        self.assertEqual((first, last), (1600, 3201))

    def test_padding_is_clamped_to_file(self):
        self.assertEqual(self.audio.sample_range(0.05, 0.1, pad=0.5)[0], 0)
        self.assertEqual(self.audio.sample_range(2.9, 3.0, pad=0.5)[1], 48000)

    def test_invalid_intervals(self):
        for args in ((1.0, 0.5), (3.5, 4.0), (1.0, 1.0 - 1e-9)):
            with self.subTest(args=args), self.assertRaises(AudioError):
                self.audio.extract(*args)
        with self.assertRaises(AudioError):
            self.audio.extract(0, 1, pad=-1)

    def test_bad_files(self):
        with self.assertRaises(AudioError):
            AudioSource.open(Path(self.tmp.name) / "missing.wav")
        txt = Path(self.tmp.name) / "fake.wav"
        txt.write_text("not audio")
        with self.assertRaises(AudioError):
            AudioSource.open(txt)

    def test_original_audio_not_modified(self):
        before = sha(self.wav)
        clip = self.audio.extract(0.5, 1.0)[1]
        clip[:] = 0  # mutating the returned clip must not touch the source
        self.assertEqual(sha(self.wav), before)
        self.assertNotEqual(int(self.audio.samples[8000]), 0)

    def test_visit_002_segments(self):
        require("arabic_visits")
        require("arabic_transcripts")
        before = sha(V2_AUDIO)
        t = json.loads(V2_WARN.read_text(encoding="utf-8"))
        audio = AudioSource.open(V2_AUDIO)
        self.assertTrue(audio.matches(t["audio"]["sha256"]))
        self.assertAlmostEqual(audio.duration_seconds, t["audio"]["duration_seconds"], places=2)
        for seg in t["segments"]:
            sr, clip = audio.extract_segment(seg)
            self.assertLessEqual(abs(len(clip) / sr - (seg["end"] - seg["start"])), 1 / sr + 1e-9, seg["id"])
        self.assertEqual(sha(V2_AUDIO), before)


class LoadingTests(unittest.TestCase):
    def test_load_visit_002(self):
        require("arabic_transcripts")
        s = ReviewSession.from_file(V2_WARN)
        self.assertEqual(len(s.segments), 21)
        self.assertTrue(all(x["review"]["status"] == "unreviewed" for x in s.segments))
        self.assertEqual(s.transcript["review_status"], "pending_review")
        self.assertEqual(s.source_sha256, sha(V2_WARN))
        self.assertEqual(s.progress()["unresolved_critical"], 7)

    def test_invalid_transcript_rejected(self):
        t = make_transcript(["مرحبا"])
        t["segments"][0]["end"] = 999
        with self.assertRaises(TranscriptValidationError):
            ReviewSession(t)

    def test_session_works_on_a_copy(self):
        t = analyze_transcript(make_transcript(SEGMENTS))
        snapshot = copy.deepcopy(t)
        s = ReviewSession(t)
        s.edit_segment("seg_0000", "مرحبا دكتور", "dr_test")
        self.assertEqual(t, snapshot)


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        self.s = synthetic(SEGMENTS)
        self.raw_before = copy.deepcopy(self.s.transcript["asr"])
        self.protected_before = [{k: seg[k] for k in ("id", "start", "end", "original_text", "words", "lang")}
                                 for seg in self.s.segments]

    def assertProtected(self):
        self.assertEqual(self.s.transcript["asr"], self.raw_before)
        self.assertEqual([{k: seg[k] for k in ("id", "start", "end", "original_text", "words", "lang")}
                          for seg in self.s.segments], self.protected_before)
        validate_transcript(self.s.transcript)

    def test_manual_edit(self):
        seg = self.s.edit_segment("seg_0000", "  مرحبا   يا دكتورة ", "dr_test", note="speaker is female")
        self.assertEqual((seg["text"], seg["corrected"]), ("مرحبا يا دكتورة", True))
        self.assertEqual(seg["original_text"], "مرحبا يا دكتور")
        self.assertEqual((seg["correction"]["edited_by"], seg["correction"]["method"], seg["correction"]["note"]),
                         ("dr_test", "manual", "speaker is female"))
        self.assertEqual(self.s.transcript["review_status"], "in_review")
        self.assertEqual([e["event"] for e in self.s.transcript["review_log"]], ["review_started", "segment_edited"])
        self.assertProtected()

    def test_edit_requires_reviewer_and_text(self):
        with self.assertRaises(ReviewError):
            self.s.edit_segment("seg_0000", "x y", "")
        with self.assertRaises(ReviewError):
            self.s.edit_segment("seg_0000", "   ", "dr_test")
        with self.assertRaises(ReviewError):
            self.s.edit_segment("seg_9999", "x", "dr_test")
        self.assertEqual(self.s.transcript["review_status"], "pending_review")

    def test_reset(self):
        self.s.edit_segment("seg_0003", "الجو حلو كتير اليوم", "dr_test")
        seg = self.s.reset_segment("seg_0003", "dr_test")
        self.assertEqual((seg["text"], seg["corrected"]), (seg["original_text"], False))
        self.assertNotIn("correction", seg)
        self.assertEqual(self.s.transcript["review_log"][-1]["event"], "segment_reset")
        self.assertProtected()

    def test_edit_back_to_original_clears_correction(self):
        self.s.edit_segment("seg_0003", "الجو حلو", "dr_test")
        seg = self.s.edit_segment("seg_0003", "الجو حلو اليوم", "dr_test")
        self.assertFalse(seg["corrected"])
        self.assertNotIn("correction", seg)

    def test_confirm_and_dismiss(self):
        seg, w = self.s.guardrail_warnings("seg_0001")[0]
        self.s.confirm_warning("seg_0001", w["id"], "dr_test", note="heard clearly")
        self.assertEqual((w["review_status"], w["resolution"]["action"], w["resolution"]["by"]),
                         ("confirmed", "confirmed", "dr_test"))
        with self.assertRaises(ReviewError):
            self.s.confirm_warning("seg_0001", w["id"], "dr_test")  # already resolved

    def test_critical_warning_cannot_be_dismissed_silently(self):
        _, w = [x for x in self.s.guardrail_warnings("seg_0001") if x[1]["severity"] == "critical"][0]
        for reason in ("", "  ", "x"):
            with self.assertRaises(ReviewError):
                self.s.dismiss_warning("seg_0001", w["id"], "dr_test", reason)
        self.assertEqual(w["review_status"], "open")
        self.s.dismiss_warning("seg_0001", w["id"], "dr_test", "false alarm: patient denied it later")
        self.assertEqual((w["review_status"], w["resolution"]["note"]),
                         ("dismissed", "false alarm: patient denied it later"))

    def test_accept_suggestion_is_explicit_and_recorded(self):
        _, w = [x for x in self.s.guardrail_warnings("seg_0002") if x[1]["type"] == "medical_term_near_miss"][0]
        self.assertEqual(self.s.segment("seg_0002")["text"], "باخد اتورفاستاتن بالليل")  # nothing applied yet
        target, replacement = self.s.suggestion_replacement("seg_0002", w["id"], 0)
        self.assertEqual((target, replacement), ("اتورفاستاتن", "أتورفاستاتين"))
        seg = self.s.accept_suggestion("seg_0002", w["id"], 0, "dr_test")
        self.assertEqual(seg["text"], "باخد أتورفاستاتين بالليل")
        self.assertEqual((seg["corrected"], seg["correction"]["method"]), (True, "accepted_suggestion"))
        self.assertEqual((w["review_status"], w["resolution"]["action"], w["resolution"]["replaced_text"]),
                         ("corrected", "accepted_suggestion", "اتورفاستاتن"))
        self.assertEqual(seg["original_text"], "باخد اتورفاستاتن بالليل")
        self.assertProtected()

    def test_accept_fails_when_span_no_longer_present(self):
        _, w = [x for x in self.s.guardrail_warnings("seg_0002") if x[1]["type"] == "medical_term_near_miss"][0]
        self.s.edit_segment("seg_0002", "باخد دوا بالليل", "dr_test")
        with self.assertRaises(ReviewError):
            self.s.accept_suggestion("seg_0002", w["id"], 0, "dr_test")

    def test_reject_suggestion_keeps_original(self):
        _, w = [x for x in self.s.guardrail_warnings("seg_0002") if x[1]["type"] == "medical_term_near_miss"][0]
        self.s.reject_suggestion("seg_0002", w["id"], "dr_test", note="brand name, correct")
        self.assertEqual((w["review_status"], w["resolution"]["action"]), ("confirmed", "rejected_suggestion"))
        self.assertFalse(self.s.segment("seg_0002")["corrected"])

    def test_resolved_by_manual_edit_requires_an_edit(self):
        _, w = [x for x in self.s.guardrail_warnings("seg_0002") if x[1]["type"] == "medical_term_near_miss"][0]
        with self.assertRaises(ReviewError):
            self.s.resolve_corrected_manually("seg_0002", w["id"], "dr_test")
        self.s.edit_segment("seg_0002", "باخد أتورفاستاتين بالليل", "dr_test")
        self.s.resolve_corrected_manually("seg_0002", w["id"], "dr_test")
        self.assertEqual(w["review_status"], "corrected")

    def test_mark_reviewed_requires_resolved_warnings(self):
        with self.assertRaises(ReviewError):
            self.s.mark_segment_reviewed("seg_0001", "dr_test")
        self.s.mark_segment_reviewed("seg_0003", "dr_test")  # no warnings: still reviewable
        self.assertEqual(self.s.segment("seg_0003")["review"]["reviewed_by"], "dr_test")

    def test_edit_invalidates_review_and_confirmations(self):
        for _, w in self.s.guardrail_warnings("seg_0001"):
            self.s.confirm_warning("seg_0001", w["id"], "dr_test")
        self.s.mark_segment_reviewed("seg_0001", "dr_test")
        self.s.edit_segment("seg_0001", "وعندي حساسية من الأموكسيسيلين", "dr_other")
        seg = self.s.segment("seg_0001")
        self.assertEqual(seg["review"]["status"], "unreviewed")
        for _, w in self.s.guardrail_warnings("seg_0001"):
            self.assertEqual(w["review_status"], "open")
            self.assertNotIn("resolution", w)
        events = [e["event"] for e in self.s.transcript["review_log"]]
        self.assertIn("segment_review_invalidated", events)
        self.assertIn("warning_resolution_invalidated", events)
        self.assertProtected()

    def test_reset_also_invalidates(self):
        self.s.edit_segment("seg_0003", "الجو حلو", "dr_test")
        self.s.mark_segment_reviewed("seg_0003", "dr_test")
        self.s.reset_segment("seg_0003", "dr_test")
        self.assertEqual(self.s.segment("seg_0003")["review"]["status"], "unreviewed")


class ProgressTests(unittest.TestCase):
    def test_progress_counts(self):
        s = synthetic(SEGMENTS)
        p = s.progress()
        self.assertEqual((p["total_segments"], p["reviewed_segments"], p["remaining_segments"], p["percent"]),
                         (4, 0, 4, 0))
        self.assertGreater(p["remaining_confirmations"], 0)
        self.assertGreater(p["unresolved_critical"], 0)
        resolve_everything(s)
        p = s.progress()
        self.assertEqual((p["reviewed_segments"], p["remaining_confirmations"], p["unresolved_critical"], p["percent"]),
                         (4, 0, 0, 100))


class ApprovalTests(unittest.TestCase):
    def test_blockers_when_incomplete(self):
        s = synthetic(SEGMENTS)
        blockers = approval_blockers(s, "")
        text = " ".join(blockers)
        for fragment in ("reviewer identifier", "not reviewed", "requiring confirmation", "critical"):
            self.assertIn(fragment, text)
        with self.assertRaises(ApprovalError):
            approve(s, "dr_test", attestation_confirmed=True)
        self.assertEqual(s.transcript["review_status"], "pending_review")

    def test_attestation_and_reviewer_required(self):
        s = synthetic(SEGMENTS)
        resolve_everything(s)
        with self.assertRaises(ApprovalError) as ctx:
            approve(s, "dr_test", attestation_confirmed=False)
        self.assertIn("attestation", ctx.exception.blockers[0])
        with self.assertRaises(ApprovalError):
            approve(s, "x", attestation_confirmed=True)  # invalid reviewer id

    def test_successful_explicit_approval(self):
        s = synthetic(SEGMENTS)
        resolve_everything(s)
        self.assertEqual(approval_blockers(s, "dr_test"), [])
        t = approve(s, "dr_test", attestation_confirmed=True)
        self.assertEqual(t["review_status"], "clinician_approved")
        self.assertEqual(t["approval"]["approved_by"], "dr_test")
        self.assertIn("not authenticated", t["approval"]["authentication"])
        validate_transcript(t)
        with self.assertRaises(ReviewError):
            s.edit_segment("seg_0000", "changed", "dr_test")  # read-only after approval

    def test_approval_cannot_be_forged_in_json(self):
        t = analyze_transcript(make_transcript(SEGMENTS))
        t["review_status"] = "clinician_approved"
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(t)
        t["approval"] = {"approved_by": "x", "approved_at": "now", "attestation": "", "authentication": ""}
        with self.assertRaises(TranscriptValidationError):
            validate_transcript(t)

    def test_no_automatic_approval_anywhere(self):
        s = synthetic(SEGMENTS)
        resolve_everything(s)
        self.assertEqual(s.transcript["review_status"], "in_review")  # resolving everything is not approval


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "reviews"

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_draft_export(self):
        s = synthetic(SEGMENTS)
        s.edit_segment("seg_0000", "مرحبا يا دكتورة", "dr_test")
        p1, p2 = export_review(s, self.out), export_review(s, self.out)
        self.assertNotEqual(p1, p2)  # never overwrites
        data = json.loads(p1.read_text(encoding="utf-8"))
        validate_transcript(data)
        self.assertEqual(data["review_status"], "in_review")
        self.assertIn("in_review", p1.name)

    def test_approved_export_requires_approval(self):
        with self.assertRaises(ReviewError):
            export_approved(synthetic(SEGMENTS), self.out)

    def test_approved_export_and_documentation_input(self):
        s = synthetic(SEGMENTS)
        _, w = [x for x in s.guardrail_warnings("seg_0002") if x[1]["type"] == "medical_term_near_miss"][0]
        s.accept_suggestion("seg_0002", w["id"], 0, "dr_test")
        resolve_everything(s)
        approve(s, "dr_test", attestation_confirmed=True)
        tp, hp = export_approved(s, self.out)
        approved = json.loads(tp.read_text(encoding="utf-8"))
        validate_transcript(approved)
        handoff = json.loads(hp.read_text(encoding="utf-8"))
        self.assertEqual(handoff["source_transcript"]["sha256"], sha(tp))
        self.assertIn("provisional", handoff["contract_status"])
        for seg, src in zip(handoff["segments"], approved["segments"]):
            self.assertEqual(set(seg) - {"source_ref"}, {"id", "start", "end", "text", "lang", "corrected"})
            self.assertEqual((seg["id"], seg["text"], seg["corrected"]), (src["id"], src["text"], src["corrected"]))
            self.assertEqual(seg["source_ref"]["segment_id"], src["id"])
            self.assertEqual((seg["source_ref"]["audio_start"], seg["source_ref"]["audio_end"]),
                             (src["start"], src["end"]))
        self.assertEqual(handoff["segments"][2]["text"], "باخد أتورفاستاتين بالليل")
        self.assertTrue(handoff["confirmed_findings"])

    def test_refuses_audio_folder(self):
        s = synthetic(SEGMENTS)
        with self.assertRaises(ReviewError):
            export_review(s, Path(self.tmp.name) / "sample_audio")


if __name__ == "__main__":
    unittest.main()
