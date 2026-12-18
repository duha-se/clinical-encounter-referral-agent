"""Patient consent (transcription/consent.py): required everywhere, bound to one encounter, session and recording."""
from __future__ import annotations

import gc
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

import consent  # noqa: E402
import handoff  # noqa: E402
import review_flow as rf  # noqa: E402
from consent import ConsentError  # noqa: E402
from encounter import Encounter  # noqa: E402
from pipeline import PipelineError, run_pipeline  # noqa: E402
from recorder import ingest  # noqa: E402
from team_guardrails import transcript_review_guardrail  # noqa: E402
from tests.consent_helper import consented_encounter  # noqa: E402
from tests.local_data import SAMPLE_AUDIO, require  # noqa: E402
from tests.test_pipeline import V2_AUDIO, fake_engine_factory  # noqa: E402
from tests.test_review_flow import ACTOR, FlowTestCase, review_everything, wait  # noqa: E402
from transcribe import transcribe_file  # noqa: E402

KEY = "session-a"


class RecordTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "encounters"
        self.enc = Encounter.create(self.base)

    def grant(self, enc=None, source="upload", key=KEY):
        return consent.grant(enc or self.enc, recorded_by="dr_a", source=source, language="he", session_key=key)

    def assertRefused(self, code, enc=None, **kw):
        with self.assertRaises(ConsentError) as ctx:
            consent.require(enc or self.enc, **kw)
        self.assertEqual(ctx.exception.code, code)

    def test_nothing_is_granted_by_default(self):
        self.assertRefused("consent_required")
        with self.assertRaises(ConsentError):
            consent.require(None)

    def test_record_says_what_it_is_and_what_it_is_not(self):
        r = self.grant()
        self.assertEqual((r["encounter_id"], r["status"], r["recorded_by"], r["notice_version"], r["recording_source"]),
                         (self.enc.id, "granted", "dr_a", consent.NOTICE_VERSION, "upload"))
        self.assertEqual(r["attestation"]["type"], "clinician_recorded")
        self.assertFalse(r["attestation"]["patient_identity_verified"] or r["attestation"]["patient_signature"])
        self.assertNotIn(KEY, consent.path_of(self.enc).read_text())  # only a hash of the session key
        self.assertEqual(consent.path_of(self.enc).stat().st_mode & 0o077, 0)
        self.assertEqual(consent.start_arguments(self.enc), {"consent": True, "recorded_by": "dr_a"})
        self.assertEqual(consent.start_arguments(self.enc, session_key=KEY), {"consent": True, "recorded_by": "dr_a"})
        with self.assertRaises(ConsentError) as ctx:
            consent.start_arguments(self.enc, session_key="another session")
        self.assertEqual(ctx.exception.code, "consent_mismatch")

    def test_bound_to_encounter_session_and_source(self):
        self.grant()
        consent.require(self.enc, source="upload", session_key=KEY)
        self.assertRefused("consent_mismatch", session_key="session-b")
        self.assertRefused("consent_mismatch", source="microphone")
        other = Encounter.create(self.base)
        shutil.copy(consent.path_of(self.enc), consent.path_of(other))  # copied from another encounter
        self.assertRefused("consent_required", enc=other)

    def test_damaged_outdated_or_linked_record_is_no_consent(self):
        record = self.grant()
        path = consent.path_of(self.enc)
        for text in ("", "[]", "{", json.dumps({**record, "status": "maybe"}), json.dumps({**record, "notice_version": "old"})):
            with self.subTest(text[:20]):
                path.write_text(text, encoding="utf-8")
                self.assertRefused("consent_required")
        elsewhere = self.base / "c.json"
        elsewhere.write_text(json.dumps(record), encoding="utf-8")
        path.unlink()
        path.symlink_to(elsewhere)
        self.assertRefused("consent_required")

    def test_never_granted_twice_or_after_the_end(self):
        self.grant()
        with self.assertRaises(ConsentError):
            self.grant()
        self.assertTrue(consent.end(self.enc, "withdrawn", by="dr_a", reason="patient_withdrew"))
        self.assertFalse(consent.end(self.enc, "superseded", by="dr_a", reason="x"))
        self.assertRefused("consent_withdrawn")
        with self.assertRaises(ConsentError):
            self.grant()
        with self.assertRaises(ConsentError):
            consent.start_arguments(self.enc)

    def test_one_recording_only(self):
        self.grant()
        consent.bind_recording(self.enc, "a" * 64)
        consent.bind_recording(self.enc, "a" * 64)
        with self.assertRaises(ConsentError) as ctx:
            consent.bind_recording(self.enc, "b" * 64)
        self.assertEqual(ctx.exception.code, "recording_changed")

    def test_withdrawal_is_never_overwritten_by_a_running_job(self):
        for _ in range(30):
            enc = consented_encounter(self.base)
            threads = [threading.Thread(target=lambda: self._quiet(consent.bind_recording, enc, "a" * 64)),
                       threading.Thread(target=lambda: consent.end(enc, "withdrawn", by="dr", reason="r"))]
            [t.start() for t in threads], [t.join() for t in threads]
            self.assertRefused("consent_withdrawn", enc=enc)

    @staticmethod
    def _quiet(fn, *args):
        try:
            fn(*args)
        except ConsentError:
            pass


class DirectCallTests(unittest.TestCase):
    """The backend refuses by itself; no screen is involved."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "encounters"

    def engine(self, calls):
        return fake_engine_factory(calls=calls)

    def test_ingest_stores_no_audio_without_consent(self):
        enc = Encounter.create(self.base)
        with self.assertRaises(ConsentError):
            ingest(V2_AUDIO, enc, source_kind="upload")
        self.assertEqual(sorted(p.name for p in enc.root.iterdir()), ["metadata.json"])

    def test_pipeline_never_reaches_whisper_without_consent(self):
        withdrawn = consented_encounter(self.base)
        consent.end(withdrawn, "withdrawn", by="dr", reason="r")
        for enc, code in ((Encounter.create(self.base), "consent_required"), (withdrawn, "consent_withdrawn"),
                          (consented_encounter(self.base, "microphone"), "consent_mismatch")):
            with self.subTest(code):
                calls = []
                with self.assertRaises(PipelineError) as ctx:
                    run_pipeline(enc, V2_AUDIO, source_kind="upload", engine_factory=self.engine(calls))
                self.assertEqual((ctx.exception.code, calls), (code, []))
                self.assertIsNone(enc.original_audio())

    def test_withdrawn_between_the_steps(self):
        for stage, whisper_calls in (("preprocess", 0), ("transcribe", 0)):
            with self.subTest(stage):
                enc, calls = consented_encounter(self.base), []

                def withdraw(name, info, enc=enc, stage=stage):
                    if name == stage and not info.get("waiting"):
                        consent.end(enc, "withdrawn", by="dr", reason="r")
                with self.assertRaises(PipelineError) as ctx:
                    run_pipeline(enc, V2_AUDIO, source_kind="upload", engine_factory=self.engine(calls), progress=withdraw)
                self.assertEqual((ctx.exception.code, len(calls)), ("consent_withdrawn", whisper_calls))

    def test_result_of_a_running_inference_is_discarded(self):
        require("arabic_visits")
        enc = consented_encounter(self.base)

        def engine(config):
            real = fake_engine_factory()(config)
            original = real.transcribe

            def transcribe(path):
                result = original(path)
                consent.end(enc, "withdrawn", by="dr", reason="r")  # during the inference
                return result
            real.transcribe = transcribe
            return real
        with self.assertRaises(PipelineError) as ctx:
            run_pipeline(enc, V2_AUDIO, source_kind="upload", engine_factory=engine)
        self.assertEqual(ctx.exception.code, "consent_withdrawn")
        self.assertFalse(enc.transcript.exists() or enc.transcript_with_warnings.exists())
        self.assertIsNotNone(enc.original_audio())  # nothing is deleted

    def test_transcribe_file_on_encounter_audio_and_the_cli(self):
        require("arabic_visits")
        enc = consented_encounter(self.base)
        ingest(V2_AUDIO, enc, source_kind="upload")
        consent.end(enc, "withdrawn", by="dr", reason="r")
        with self.assertRaises(ConsentError):
            transcribe_file(enc.processed_audio, "x", engine=mock.Mock())
        done = subprocess.run([sys.executable, str(ROOT / "transcription" / "transcribe.py"), "--audio", "a.wav",
                               "--encounter-id", "x", "--out", "/nonexistent/x.json", "--data-classification", "synthetic"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertIn("--consent-confirmed", done.stderr)


class WorkflowTests(FlowTestCase):
    def start(self, ws, kind="demo"):
        require("arabic_visits")  # the demo recording
        return self.flow.start(ws, SAMPLE_AUDIO / "visit_002" / "full_visit.wav", kind=kind, actor=ACTOR)

    def test_start_and_staging_need_consent(self):
        ws = rf.ReviewWorkspace()
        self.assertEqual(self.start(ws).code, "consent_required")
        with self.assertRaises(ConsentError):
            self.flow.stage_bytes(ws, b"RIFF")
        self.assertIsNone(ws.temp_dir)
        self.assertFalse((self.root / "encounters").exists())

    def test_confirmation_creates_one_encounter_and_one_audit_event(self):
        ws = self.consented()
        first = ws.encounter_id
        self.assertIsNone(self.flow.confirm_consent(ws, "demo", ACTOR, "ar"))  # double click
        self.assertEqual((ws.encounter_id, self.events(ws)), (first, ["consent_recorded"]))
        event = self.audit.events(first)[0]
        self.assertEqual((event.actor, event.details), (ACTOR, {
            "notice_version": consent.NOTICE_VERSION, "notice_language": "ar", "source": "demo",
            "attestation": "clinician_recorded", "patient_identity_verified": False}))
        self.assertEqual(self.flow.confirm_consent(rf.ReviewWorkspace(), "demo", "", "ar").code, "reviewer_invalid")
        self.assertEqual(self.flow.confirm_consent(rf.ReviewWorkspace(), "phone", ACTOR, "ar").code, "action_refused")

    def test_not_logged_means_not_given(self):
        ws = rf.ReviewWorkspace()
        with mock.patch.object(self.audit, "record", side_effect=RuntimeError("disk full")):
            self.assertEqual(self.flow.confirm_consent(ws, "demo", ACTOR, "ar").code, "audit_failed")
        self.assertEqual(self.start(ws).code, "consent_required")

    def test_consent_of_another_session_or_encounter_is_refused(self):
        a, b = self.consented(), rf.ReviewWorkspace()
        b.encounter = a.encounter  # a stolen encounter reference
        self.assertEqual(self.start(b).code, "consent_mismatch")
        self.assertEqual(self.start(a, "upload").code, "consent_mismatch")  # confirmed for another source
        self.assertIsNone(self.start(a))
        wait(self.flow, a)
        c = rf.ReviewWorkspace()
        c.encounter, c.session_key = a.encounter, a.session_key  # used once already
        self.assertEqual(self.start(c).code, "consent_required")

    def test_replacing_or_closing_ends_the_consent(self):
        for reason in ("recording_discarded", "source_changed"):
            ws = self.consented()
            enc = ws.encounter
            self.flow.stage_bytes(ws, b"first recording")
            temp = ws.temp_dir
            self.flow.release_consent(ws, ACTOR, reason)
            self.assertFalse(temp.exists())
            self.assertEqual(consent.read(enc)["status"], "superseded")
            self.assertEqual(self.audit.events(enc.id)[-1].details, {"reason": reason})
            self.assertEqual(self.start(ws).code, "consent_required")
        ws = self.consented()
        enc = ws.encounter
        new = self.flow.discard(ws)
        self.assertEqual((consent.read(enc)["status"], new.encounter), ("superseded", None))

    def test_duplicate_requests_start_one_job(self):
        ws = self.consented()
        self.assertIsNone(self.start(ws))
        self.assertEqual(self.start(ws).code, "already_processing")
        wait(self.flow, ws)
        self.assertEqual(self.start(ws).code, "finish_current")
        self.assertEqual(self.events(ws).count("transcription_started"), 1)

    def test_withdrawal_while_whisper_runs(self):
        self.flow.engine_factory = fake_engine_factory(delay=0.6)
        ws = self.consented()
        self.start(ws)
        while self.flow.job(ws).stage != "transcribe":
            pass
        self.assertEqual(self.flow.withdraw_consent(ws, ACTOR).code, "consent_withdrawn")
        job = self.jobs.get(ws.encounter_id)
        self.assertEqual((ws.phase, job.status), ("withdrawn", "running"))  # honestly still running
        last = self.audit.events(ws.encounter_id)[-1]
        self.assertEqual((last.event_type, last.details["job_running"]), ("consent_withdrawn", True))
        while job.status == "running":
            pass
        self.assertEqual(job.error.code, "consent_withdrawn")
        self.assertFalse(ws.encounter.transcript.exists())
        self.flow.refresh(ws)
        self.assertEqual((ws.phase, ws.session), ("withdrawn", None))
        self.assertEqual(self.flow.discard(ws).phase, "new")  # the clinician can continue with a new encounter

    def test_withdrawal_stops_review_approval_and_handoff(self):
        ws = self.transcribed()
        review_everything(self.flow, ws)
        session = ws.session
        self.flow.withdraw_consent(ws, ACTOR)
        ws.phase, ws.session = "review", session  # stale screen state
        seg = session.segments[0]
        self.assertEqual(self.flow.save_and_next(ws, seg["id"], "نص جديد", True, ACTOR).code, "consent_withdrawn")
        self.assertIn("consent", [c for c, _ in self.flow.blockers(ws, ACTOR, False)])
        fb, result = self.flow.approve_and_hand_off(ws, True, ACTOR, False)
        self.assertEqual((fb.code, result), ("consent_withdrawn", None))
        self.assertFalse(session.is_approved)

    def test_withdrawal_after_the_handoff_blocks_every_new_start(self):
        ws, result = self.approved()
        ref = handoff.audio_ref(ws.encounter, self.root)
        self.assertEqual(self.flow.withdraw_consent(ws, ACTOR).code, "consent_withdrawn")
        self.assertTrue(self.audit.events(ws.encounter_id)[-1].details["already_handed_off"])
        # a caller that still claims consent after the withdrawal: the module refuses on its own
        self.assertEqual(self.orch.start(ws.encounter_id, ref, consent=True, recorded_by=ACTOR).reasons, ("module_failed:transcriber",))
        ctx = mock.Mock(encounter_id=ws.encounter_id, transcript=result.encounter.transcript)
        self.assertEqual(len(transcript_review_guardrail(ctx)), 1)  # would block the rest, once it is registered
        self.assertTrue(ws.encounter.original_audio().is_file() and handoff.latest_approved(ws.encounter)[0].is_file())

    def test_withdrawal_works_without_the_audit_log(self):
        ws = self.transcribed()
        with mock.patch.object(self.audit, "record", side_effect=RuntimeError("disk full")):
            self.assertEqual(self.flow.withdraw_consent(ws, ACTOR).code, "withdrawn_not_logged")
        self.assertEqual(consent.read(ws.encounter)["status"], "withdrawn")

    def test_approved_files_without_consent_or_with_another_original_are_refused(self):
        ws, _ = self.approved()
        audio = ws.encounter.processed_audio
        handoff.load_approved(ws.encounter_id, audio)
        original = ws.encounter.original_audio()
        original.chmod(0o600)
        data = original.read_bytes()
        original.write_bytes(data + b"\0")
        with self.assertRaises(handoff.TranscriptNotApproved):
            handoff.load_approved(ws.encounter_id, audio)
        original.write_bytes(data)
        handoff.load_approved(ws.encounter_id, audio)
        consent.path_of(ws.encounter).unlink()
        with self.assertRaises(handoff.TranscriptNotApproved):
            handoff.load_approved(ws.encounter_id, audio)

    def test_audit_never_contains_text_names_or_paths(self):
        require("arabic_visits")
        ws = self.consented("upload")
        path = self.flow.stage_bytes(ws, V2_AUDIO.read_bytes())
        self.flow.start(ws, path, kind="upload", actor=ACTOR, display_name="Patient Name 1980.wav")
        wait(self.flow, ws)
        self.flow.withdraw_consent(ws, ACTOR)
        logged = json.dumps([[e.event_type, e.details] for e in self.audit.events(ws.encounter_id)], ensure_ascii=False)
        for secret in ("Patient Name", str(self.root), ws.session_key, "البنسليم"):
            self.assertNotIn(secret, logged)


class StorageTests(FlowTestCase):
    def test_encounters_folder_may_not_lead_out_of_the_audio_root(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.root / "encounters").symlink_to(outside)
        self.assertEqual(self.flow.confirm_consent(rf.ReviewWorkspace(), "demo", ACTOR, "ar").code, "storage_unsafe")
        self.assertEqual(list(outside.iterdir()), [])

    def test_output_is_not_written_through_a_link(self):
        enc = consented_encounter(self.root / "encounters")
        target = self.tmp / "victim.wav"
        enc.processed_audio.symlink_to(target)
        with self.assertRaises(Exception):
            ingest(V2_AUDIO, enc, source_kind="upload")
        self.assertFalse(target.exists())

    def test_files_carry_no_local_folder_names(self):
        ws, _ = self.approved()
        for path in handoff.latest_approved(ws.encounter):
            self.assertNotIn(str(self.tmp), path.read_text(encoding="utf-8"))
        self.assertEqual(ws.session.transcript["audio"]["file"], f"encounters/{ws.encounter_id}/audio_16k.wav")

    def test_temporary_copies_never_outlive_consent_or_session(self):
        require("arabic_visits")
        ws = self.consented("upload")
        self.flow.stage_bytes(ws, V2_AUDIO.read_bytes())
        self.assertEqual(self.flow.start(ws, ws.staged, kind="upload", actor="x").code, "reviewer_invalid")
        self.assertTrue(ws.staged)  # only the doctor ID was missing: the recording is not lost
        temp = ws.temp_dir
        consent.end(ws.encounter, "withdrawn", by=ACTOR, reason="r")
        self.assertEqual(self.flow.start(ws, ws.staged, kind="upload", actor=ACTOR).code, "consent_withdrawn")
        self.assertFalse(temp.exists())
        ws = self.consented("upload")
        self.flow.stage_bytes(ws, b"recorded, then the browser was closed")
        temp = ws.temp_dir
        del ws
        gc.collect()
        self.assertFalse(temp.exists())

        ws = self.consented("upload")
        path = self.flow.stage_bytes(ws, V2_AUDIO.read_bytes())
        temp = ws.temp_dir
        self.assertEqual((temp.stat().st_mode & 0o077, path.name), (0, "incoming"))
        self.flow.start(ws, path, kind="upload", actor=ACTOR)
        job = self.jobs.get(ws.encounter_id)
        while job.status == "running":  # nobody calls refresh(): the browser is gone
            pass
        self.assertFalse(temp.exists())


del FlowTestCase

if __name__ == "__main__":
    unittest.main()
