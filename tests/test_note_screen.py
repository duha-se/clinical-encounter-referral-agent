"""Draft-review screen (Person 2): ``ui/note_screen.py``.

Drives ``render(ctx)`` through ``streamlit.testing.v1.AppTest`` with a real
Orchestrator, synthetic fixtures and a temporary audit database (never
``data/audit.db``). One smoke test runs the real ``app.py`` in demo mode.
All data is synthetic.
"""
from __future__ import annotations

import copy
import importlib.util
import inspect
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.audit_log import AuditLog
from core.orchestrator import Encounter, Orchestrator, OrchestratorConfig, State, StepResult
from documentation_agent.draft_note import draft_note as p2_draft_note
from i18n.loader import Translator
from tests.fixtures import (
    mock_note_drafter,
    mock_referral_service,
    mock_transcriber,
    valid_transcript,
)

APP = Path(__file__).resolve().parents[1] / "app.py"
DOCTOR = "dr_test"
SECRET = "SECRET-PATIENT-TEXT-123"
# The real P2 draft of valid_transcript() (RAFIQ_NOTE_LANGUAGE=en): one cited statement, no suggestion.
P2_KNEE = "Patient reports knee pain for two weeks"


def _start(orch, encounter_id, audio_ref):
    """Contract v1.0 start(), or v1.1 start() which also records consent under the doctor label."""
    if "consent" in inspect.signature(orch.start).parameters:
        return orch.start(encounter_id, audio_ref, consent=True, recorded_by=DOCTOR)
    return orch.start(encounter_id, audio_ref)


def review_hint_key() -> str:
    """Contract v1.1 (audited edit_statement + v1.1 note schema) shows the edit hint; v1.0 keeps the legacy hint."""
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "note.schema.json").read_text(encoding="utf-8"))
    v11 = hasattr(Orchestrator, "edit_statement") and schema["properties"]["schema_version"]["const"] == "1.1"
    return "edit_hint" if v11 else "correction_hint"


def _screen_script() -> None:
    """Run as a Streamlit script by AppTest; dependencies come from session state."""
    import streamlit as st

    from i18n.loader import Translator
    from ui.layout import ScreenContext
    from ui.note_screen import render

    deps = st.session_state["_test_deps"]
    tr = Translator(st.session_state.get("_test_lang", "en"))
    render(ScreenContext(tr=tr, orchestrator=deps["orch"], audit=deps["audit"], state=st.session_state))


def _low_confidence_transcriber(encounter_id, audio_path):
    doc = mock_transcriber(encounter_id, audio_path)
    doc["segments"][1].update(corrected=False, confidence=0.3)
    return doc


def _markup_transcriber(encounter_id, audio_path):
    doc = mock_transcriber(encounter_id, audio_path)
    doc["segments"][1]["text"] = "عندي **وجع** <b>بالركبة</b>"
    return doc


def _markup_drafter(transcript):
    note = mock_note_drafter(transcript)
    note["sections"][0]["statements"][0]["text"] = "Knee **pain** <i>two weeks</i>"
    return note


def _leaky_drafter(transcript):
    raise ValueError(SECRET)


class _RaisingOrchestrator:
    """Stands in for an orchestrator whose audit write fails (an exception escapes a step)."""

    def draft_note(self, enc):
        raise RuntimeError(SECRET)

    def decide_note(self, enc, decision, decided_by):
        raise RuntimeError(SECRET)


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "streamlit not installed")
class NoteScreenTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "visit.wav").write_bytes(b"RIFF")
        self.audit = AuditLog(self.root / "audit.db")
        env = mock.patch.dict(os.environ, {"RAFIQ_NOTE_LANGUAGE": "en"})
        env.start()
        self.addCleanup(env.stop)

    # ---- helpers ---------------------------------------------------------
    def orch(self, *, transcriber=mock_transcriber, drafter=mock_note_drafter):
        return Orchestrator(transcriber=transcriber, note_drafter=drafter, referral_service=mock_referral_service,
                            audit=self.audit, config=OrchestratorConfig(audio_root=self.root))

    def transcribed(self, orch):
        result = _start(orch, "enc_ui_001", "visit.wav")
        self.assertTrue(result.ok, result.reasons)
        return result.encounter

    def drafted(self, orch):
        enc = self.transcribed(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        return enc

    def approved(self, orch):
        enc = self.drafted(orch)
        self.assertTrue(orch.decide_note(enc, "approved", DOCTOR).ok)
        return enc

    def app(self, orch, enc, lang="en"):
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_function(_screen_script, default_timeout=30)
        at.session_state["_test_deps"] = {"orch": orch, "audit": self.audit}
        at.session_state["_test_lang"] = lang
        at.session_state["doctor_id"] = DOCTOR
        at.session_state["encounter"] = enc
        return at.run()

    @staticmethod
    def label(key, lang="en"):
        from ui.note_screen import LABELS
        return LABELS[lang][key]

    @staticmethod
    def texts(at):
        return [t.value for t in at.text]

    @staticmethod
    def rich_output(at):
        """Everything rendered through Markdown (anything that is not st.text)."""
        groups = (at.markdown, at.caption, at.subheader, at.info, at.error, at.warning, at.success)
        return " ".join(str(el.value) for group in groups for el in group)

    def button_keys(self, at):
        return {b.key for b in at.button}

    def assert_clean(self, at):
        self.assertFalse(at.exception, [e.value for e in at.exception])

    # ---- no encounter / no draft ----------------------------------------
    def test_no_encounter_shows_common_message_and_no_actions(self):
        at = self.app(self.orch(), None)
        self.assert_clean(at)
        self.assertEqual([i.value for i in at.info], [Translator("en").t("common.no_encounter")])
        self.assertEqual(len(at.button), 0)

    def test_created_encounter_without_transcript_has_no_actions(self):
        at = self.app(self.orch(), Encounter("enc_ui_002"))
        self.assert_clean(at)
        self.assertIn(self.label("transcript_first"), [i.value for i in at.info])
        self.assertEqual(len(at.button), 0)

    # ---- transcribed: explicit draft ---------------------------------------
    def test_transcribed_offers_explicit_draft_only(self):
        orch = self.orch()
        enc = self.transcribed(orch)
        at = self.app(orch, enc)
        self.assert_clean(at)
        self.assertEqual(self.button_keys(at), {"note_draft"})
        self.assertEqual(at.session_state["encounter"].state, State.TRANSCRIBED)  # nothing drafted on render

    def test_draft_success_sets_encounter_and_shows_review(self):
        orch = self.orch()
        enc = self.transcribed(orch)
        at = self.app(orch, enc)
        at.button(key="note_draft").click().run()
        self.assert_clean(at)
        new = at.session_state["encounter"]
        self.assertEqual(new.state, State.NOTE_DRAFTED)
        self.assertEqual(enc.state, State.TRANSCRIBED)  # the screen never mutates the stored encounter
        self.assertEqual(self.button_keys(at), {"note_approve", "note_reject"})
        self.assertIn("כאב בברך כשבועיים", self.texts(at))

    def test_draft_blocked_shows_sanitized_reason_and_stays(self):
        orch = self.orch(drafter=_leaky_drafter)
        enc = self.transcribed(orch)
        before = copy.deepcopy(enc)
        at = self.app(orch, enc)
        at.button(key="note_draft").click().run()
        self.assert_clean(at)
        tr = Translator("en")
        self.assertEqual([e.value for e in at.error], [tr.t("error.blocked", reasons=tr.t("reason.module_failed"))])
        self.assertIs(at.session_state["encounter"], enc)
        self.assertEqual(enc, before)
        self.assertNotIn(SECRET, self.rich_output(at) + " ".join(self.texts(at)))

    def test_unexpected_exception_shows_generic_error_only(self):
        orch = self.orch()
        enc = self.transcribed(orch)
        at = self.app(_RaisingOrchestrator(), enc)
        at.button(key="note_draft").click().run()
        self.assert_clean(at)
        self.assertEqual([e.value for e in at.error], [Translator("en").t("error.generic")])
        self.assertIs(at.session_state["encounter"], enc)
        self.assertEqual(enc.state, State.TRANSCRIBED)
        self.assertNotIn(SECRET, self.rich_output(at) + " ".join(self.texts(at)))

    # ---- drafted: real sources beside each statement ------------------------
    def test_drafted_shows_statements_with_their_real_sources(self):
        orch = self.orch()
        enc = self.drafted(orch)
        at = self.app(orch, enc)
        self.assert_clean(at)
        texts = self.texts(at)
        segments = {s["id"]: s for s in enc.transcript["segments"]}
        for section in enc.note["sections"]:
            for statement in section["statements"]:
                self.assertIn(statement["text"], texts)
                for sid in statement["source_ids"]:
                    self.assertIn(segments[sid]["text"], texts)  # the corrected transcript text, verbatim
        # Source 1 is the patient, corrected by the doctor; source 2 is the doctor, not reviewed.
        self.assertIn(f"#1 · {self.label('speaker_patient')} · {self.label('corrected')}", texts)
        self.assertIn(f"#2 · {self.label('speaker_doctor')} · Not marked corrected", texts)
        # The suggestion cites nothing and says so; segment 0 is cited by no statement.
        self.assertIn(self.label("no_sources"), texts)
        self.assertNotIn(segments[0]["text"], texts)
        self.assertIn(self.label(review_hint_key()), [i.value for i in at.info])

    def test_note_and_source_text_never_go_through_markdown(self):
        orch = self.orch(transcriber=_markup_transcriber, drafter=_markup_drafter)
        enc = self.drafted(orch)
        at = self.app(orch, enc)
        self.assert_clean(at)
        texts = self.texts(at)
        self.assertIn("Knee **pain** <i>two weeks</i>", texts)
        self.assertIn("عندي **وجع** <b>بالركبة</b>", texts)
        rich = self.rich_output(at)
        for fragment in ("pain", "<i>", "<b>", "وجع"):
            self.assertNotIn(fragment, rich)

    # ---- drafted: decisions ------------------------------------------------
    def test_approve_success_records_the_sidebar_doctor(self):
        orch = self.orch(drafter=p2_draft_note)
        enc = self.drafted(orch)
        at = self.app(orch, enc)
        at.button(key="note_approve").click().run()
        self.assert_clean(at)
        new = at.session_state["encounter"]
        self.assertEqual(new.state, State.NOTE_APPROVED)
        self.assertEqual(new.note["approval"]["decided_by"], DOCTOR)
        self.assertEqual(enc.state, State.NOTE_DRAFTED)
        approvals = [e for e in self.audit.events("enc_ui_001") if e.event_type == "note_approved"]
        self.assertEqual([e.actor for e in approvals], [DOCTOR])
        self.assertEqual(len(at.button), 0)  # read-only after approval; no referral triggered
        self.assertIsNone(new.referral)

    def test_reject_success_then_offers_redraft(self):
        orch = self.orch()
        enc = self.drafted(orch)
        at = self.app(orch, enc)
        at.button(key="note_reject").click().run()
        self.assert_clean(at)
        self.assertEqual(at.session_state["encounter"].state, State.NOTE_REJECTED)
        self.assertEqual(self.button_keys(at), {"note_draft"})
        self.assertEqual(at.button(key="note_draft").label, self.label("redraft"))

    def test_redraft_after_rejection(self):
        orch = self.orch()
        enc = self.drafted(orch)
        self.assertTrue(orch.decide_note(enc, "rejected", DOCTOR).ok)
        at = self.app(orch, enc)
        at.button(key="note_draft").click().run()
        self.assert_clean(at)
        self.assertEqual(at.session_state["encounter"].state, State.NOTE_DRAFTED)

    def test_approve_blocked_shows_reason_and_stays_drafted(self):
        orch = self.orch(transcriber=_low_confidence_transcriber, drafter=p2_draft_note)
        enc = self.drafted(orch)
        before = copy.deepcopy(enc)
        at = self.app(orch, enc)
        at.button(key="note_approve").click().run()
        self.assert_clean(at)
        tr = Translator("en")
        expected = tr.t("error.blocked", reasons=tr.t("reason.low_confidence_uncorrected"))
        self.assertEqual([e.value for e in at.error], [expected])
        self.assertIs(at.session_state["encounter"], enc)
        self.assertEqual(enc, before)
        self.assertEqual(self.button_keys(at), {"note_approve", "note_reject"})

    def test_decision_uses_ctx_doctor_id_only(self):
        recorded = []

        class Spy:
            def decide_note(self, enc, decision, decided_by):
                recorded.append((decision, decided_by))
                return StepResult(False, ("invalid_decision",), enc)

        orch = self.orch()
        enc = self.drafted(orch)
        at = self.app(Spy(), enc)
        at.button(key="note_reject").click().run()
        self.assertEqual(recorded, [("rejected", DOCTOR)])

    def test_both_decisions_in_one_run_fail_closed(self):
        calls = []

        class Spy:
            def decide_note(self, enc, decision, decided_by):
                calls.append(decision)
                return StepResult(True, (), enc)

        orch = self.orch()
        enc = self.drafted(orch)
        at = self.app(Spy(), enc)
        at.button(key="note_approve").click()
        at.button(key="note_reject").click()
        at.run()
        self.assert_clean(at)
        tr = Translator("en")
        self.assertEqual([e.value for e in at.error], [tr.t("error.blocked", reasons=tr.t("reason.invalid_decision"))])
        self.assertEqual(calls, [])
        self.assertIs(at.session_state["encounter"], enc)
        self.assertEqual(enc.state, State.NOTE_DRAFTED)

    # ---- read-only states ----------------------------------------------------
    def test_approved_referral_ready_and_completed_are_read_only(self):
        orch = self.orch(drafter=p2_draft_note)
        approved = self.approved(orch)
        ready = self.approved(self.orch(drafter=p2_draft_note))
        self.assertTrue(orch.refer(ready).ok)
        completed = self.approved(self.orch(drafter=p2_draft_note))
        self.assertTrue(orch.complete_without_referral(completed, DOCTOR).ok)
        for enc in (approved, ready, completed):
            with self.subTest(enc.state):
                at = self.app(orch, enc)
                self.assert_clean(at)
                self.assertEqual(len(at.button), 0)
                self.assertIn(self.label("read_only"), [i.value for i in at.info])
                self.assertIn(P2_KNEE, self.texts(at))

    # ---- languages ---------------------------------------------------------
    def test_every_language_renders_with_its_own_labels(self):
        from ui.note_screen import LABELS

        self.assertEqual(set(LABELS), {"ar", "en", "he"})
        self.assertEqual(set(LABELS["ar"]), set(LABELS["en"]))
        self.assertEqual(set(LABELS["he"]), set(LABELS["en"]))
        orch = self.orch()
        enc = self.drafted(orch)
        for lang in ("ar", "en", "he"):
            with self.subTest(lang):
                at = self.app(orch, enc, lang=lang)
                self.assert_clean(at)
                self.assertEqual(at.button(key="note_approve").label, Translator(lang).t("common.approve"))
                self.assertIn(self.label(review_hint_key(), lang), [i.value for i in at.info])


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "streamlit not installed")
class NoteScreenAppSmokeTest(unittest.TestCase):
    """The real app.py: registered note route, real P2 draft_note, then approval. Scratch audit DB."""

    def test_draft_and_approve_through_real_app(self):
        from streamlit.testing.v1 import AppTest
        import streamlit as st

        from core import wiring
        from documentation_agent.draft_note import draft_note

        env = {"RAFIQ_DEMO": "1", "RAFIQ_NOTE_LANGUAGE": "en"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {**env, "RAFIQ_AUDIT_DB": str(Path(tmp) / "audit.db"), "RAFIQ_AUDIO_ROOT": tmp}
        ):
            self.assertIs(wiring.load_modules().note_drafter, draft_note)  # the real P2 module, not the stub
            st.cache_resource.clear()
            self.addCleanup(st.cache_resource.clear)
            transcript = valid_transcript()
            at = AppTest.from_file(str(APP), default_timeout=30)
            at.session_state["encounter"] = Encounter("enc_001", State.TRANSCRIBED, transcript)
            at.session_state["page"] = "note"
            at.session_state["lang"] = "en"
            at.session_state["doctor_id"] = DOCTOR
            at.run()
            self.assertFalse(at.exception, [e.value for e in at.exception])
            self.assertNotIn(Translator("en").t("common.not_wired"), [i.value for i in at.info])

            at.button(key="note_draft").click().run()
            self.assertFalse(at.exception, [e.value for e in at.exception])
            drafted = at.session_state["encounter"]
            self.assertEqual(drafted.state, State.NOTE_DRAFTED)
            self.assertEqual(drafted.note["sections"], [{"name": "chief_complaint", "statements": [
                {"id": 1, "text": "Patient reports knee pain for two weeks",
                 "kind": "patient_statement", "source_ids": [1]}]}])
            texts = [t.value for t in at.text]
            self.assertIn("Patient reports knee pain for two weeks", texts)
            self.assertIn("#1 · Patient · Corrected by doctor", texts)
            self.assertIn(transcript["segments"][1]["text"], texts)  # the cited source, verbatim
            for uncited in (transcript["segments"][0]["text"], transcript["segments"][2]["text"]):
                self.assertNotIn(uncited, texts)

            at.button(key="note_approve").click().run()
            self.assertFalse(at.exception, [e.value for e in at.exception])
            approved = at.session_state["encounter"]
            self.assertEqual(approved.state, State.NOTE_APPROVED)
            self.assertEqual(approved.note["approval"]["decided_by"], DOCTOR)
            self.assertIsNone(approved.referral)
            events = [e.event_type for e in AuditLog(Path(tmp) / "audit.db").events("enc_001")]
            self.assertIn("note_drafted", events)
            self.assertIn("note_approved", events)
            self.assertNotIn("referral_created", events)


if __name__ == "__main__":
    unittest.main()
