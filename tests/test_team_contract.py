"""Transcription module <-> team orchestrator integration.

* team_contract.to_team_transcript: full transcript (0.1.0) -> team contract (1.0),
  checked with the team's own validator (core.validate_schemas).
* core.wiring picks up transcription.transcribe.transcribe.
* transcribe() refuses anything that is not a clinician-approved review (it never runs Whisper);
  the approved path is covered in tests/test_review_flow.py.
"""
from __future__ import annotations

import copy
import importlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

from core import wiring  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import Orchestrator, OrchestratorConfig, State  # noqa: E402
from core.validate_schemas import validate  # noqa: E402
from team_contract import ContractError, segment_number, to_team_transcript  # noqa: E402
from tests.fixtures import mock_note_drafter, mock_referral_service  # noqa: E402
from tests.local_data import require  # noqa: E402
from transcript_validation import TranscriptValidationError  # noqa: E402

SAMPLE_AUDIO = ROOT / "data" / "sample_audio"
V2_TRANSCRIPT = ROOT / "data" / "transcripts" / "visit_002" / "transcript.json"
V2_WITH_WARNINGS = ROOT / "data" / "transcripts" / "visit_002" / "transcript_with_warnings.json"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class ContractMappingTests(unittest.TestCase):
    def setUp(self):
        require("arabic_transcripts")
        self.full = load(V2_TRANSCRIPT)

    def test_stored_transcripts_map_to_a_valid_team_document(self):
        for path in (V2_TRANSCRIPT, V2_WITH_WARNINGS):
            with self.subTest(path.name):
                full = load(path)
                doc = to_team_transcript(full, "enc_v2")
                self.assertEqual(validate("transcript", doc), [])
                self.assertEqual(doc["schema_version"], "1.0")
                self.assertEqual(doc["encounter_id"], "enc_v2")
                self.assertEqual(len(doc["segments"]), len(full["segments"]))

    def test_mapping_copies_text_and_times_without_changes(self):
        doc = to_team_transcript(self.full, "enc_v2")
        for src, out in zip(self.full["segments"], doc["segments"]):
            self.assertEqual(out["id"], segment_number(src["id"]))
            self.assertEqual(out["text"], src["text"])
            self.assertEqual((out["start"], out["end"]), (src["start"], src["end"]))
            self.assertEqual(out["lang"], src["lang"])
            self.assertIs(out["corrected"], src["corrected"])
            self.assertNotIn("speaker", out)  # Whisper does not identify speakers
            self.assertEqual(out.get("confidence"), src["confidence"]["mean_word_probability"])

    def test_input_is_not_modified_and_output_is_a_new_dict(self):
        before = copy.deepcopy(self.full)
        doc = to_team_transcript(self.full, "enc_v2")
        self.assertEqual(self.full, before)
        doc["segments"][0]["text"] = "changed"
        self.assertEqual(self.full, before)

    def test_missing_word_probability_is_omitted_not_guessed(self):
        self.full["segments"][0]["confidence"]["mean_word_probability"] = None
        self.full["segments"][0]["confidence"]["min_word_probability"] = None
        self.full["segments"][0]["words"] = []
        doc = to_team_transcript(self.full, "enc_v2")
        self.assertNotIn("confidence", doc["segments"][0])
        self.assertEqual(validate("transcript", doc), [])

    def test_corrected_flag_is_carried_over(self):
        seg = self.full["segments"][3]
        seg["text"], seg["corrected"] = seg["text"] + " ", True
        seg["correction"] = {"edited_by": "dr_test", "edited_at": "2026-12-12T10:00:00+00:00", "method": "manual"}
        doc = to_team_transcript(self.full, "enc_v2")
        self.assertIs(doc["segments"][3]["corrected"], True)
        self.assertEqual(doc["segments"][3]["text"], seg["text"])  # the corrected text, not the ASR original

    def test_blank_segments_are_skipped_and_ids_stay_stable(self):
        self.full["segments"][1]["text"] = "   "
        self.full["segments"][1]["original_text"] = "   "
        self.full["segments"][1]["words"] = []
        try:
            doc = to_team_transcript(self.full, "enc_v2")
        except TranscriptValidationError:
            self.skipTest("full schema rejects blank segments before mapping")
        ids = [s["id"] for s in doc["segments"]]
        self.assertNotIn(1, ids)
        self.assertEqual(ids[:2], [0, 2])
        self.assertEqual(validate("transcript", doc), [])

    def test_no_speech_raises_without_echoing_text(self):
        for seg in self.full["segments"]:
            seg["text"] = seg["original_text"] = " "
            seg["words"] = []
        with self.assertRaises((ContractError, TranscriptValidationError)):
            to_team_transcript(self.full, "enc_v2")

    def test_over_long_text_raises_instead_of_truncating(self):
        long_text = "ا" * 4001
        with mock.patch("team_contract.validate_transcript"):
            self.full["segments"][0]["text"] = long_text
            with self.assertRaises(ContractError) as cm:
                to_team_transcript(self.full, "enc_v2")
        self.assertNotIn(long_text[:20], str(cm.exception))

    def test_invalid_encounter_ids_are_rejected(self):
        for bad in ("", "a.b", "../x", "x" * 65, "مريض", 7):
            with self.subTest(repr(bad)), self.assertRaises(ContractError):
                to_team_transcript(self.full, bad)

    def test_encounter_id_defaults_to_the_transcript_id(self):
        self.assertEqual(to_team_transcript(self.full)["encounter_id"], self.full["encounter_id"])

    def test_invalid_full_transcript_is_rejected(self):
        del self.full["segments"][0]["original_text"]
        with self.assertRaises(TranscriptValidationError):
            to_team_transcript(self.full, "enc_v2")

    def test_segment_number(self):
        self.assertEqual(segment_number("seg_0000"), 0)
        self.assertEqual(segment_number("seg_0123"), 123)
        for bad in ("seg_1", "0007", "seg_00x7", 7, None):
            with self.subTest(repr(bad)), self.assertRaises(ContractError):
                segment_number(bad)


class WiringTests(unittest.TestCase):
    def test_wiring_uses_the_real_transcriber(self):
        tmod = importlib.import_module("transcription.transcribe")
        modules = wiring.load_modules(demo=True)
        self.assertIs(modules.transcriber, tmod.transcribe)


class EntryPointTests(unittest.TestCase):
    """transcribe() never runs Whisper and never returns an unreviewed transcript.
    The approved path (review -> approval -> Orchestrator.start) is covered in tests/test_review_flow.py."""

    def setUp(self):
        self.tmod = importlib.import_module("transcription.transcribe")
        import handoff
        self.handoff = handoff

    def test_raw_audio_is_refused_without_running_whisper(self):
        with mock.patch.object(self.tmod, "transcribe_file") as tf, \
                self.assertRaises(self.handoff.TranscriptNotApproved):
            self.tmod.transcribe("enc_v2", SAMPLE_AUDIO / "visit_002" / "full_visit.wav")
        tf.assert_not_called()

    def test_refusal_through_the_orchestrator_is_a_clean_module_failure(self):
        require("arabic_visits")  # the orchestrator checks the audio reference before calling the module
        with tempfile.TemporaryDirectory() as tmp:
            audit = AuditLog(Path(tmp) / "audit.db")
            orch = Orchestrator(transcriber=self.tmod.transcribe, note_drafter=mock_note_drafter,
                                referral_service=mock_referral_service, audit=audit,
                                config=OrchestratorConfig(audio_root=SAMPLE_AUDIO))
            t0 = time.perf_counter()
            result = orch.start("enc_v2", "visit_002/full_visit.wav", consent=True, recorded_by="dr_test")
            self.assertLess(time.perf_counter() - t0, 5.0)
            self.assertFalse(result.ok)
            self.assertEqual(result.reasons, ("module_failed:transcriber",))
            self.assertEqual(audit.events("enc_v2")[-1].details["error"], "TranscriptNotApproved")
            self.assertIs(result.encounter.state, State.CREATED)


if __name__ == "__main__":
    unittest.main()
