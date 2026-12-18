"""End-to-end flows over mock modules and a real audit log."""
from __future__ import annotations

import sqlite3
import threading

from core.orchestrator import State
from tests.fixtures import mock_note_drafter, mock_referral_service, mock_transcriber, valid_note, valid_transcript
from tests.harness import EID, OrchestratorTestCase


class EndToEndTests(OrchestratorTestCase):
    def test_happy_path_audit_trail_and_privacy(self):
        orch = self.build()
        enc = self.started(orch)
        for step in (orch.draft_note, lambda e: orch.review_suggestion(e, 2, "accepted", self.dr), lambda e: orch.decide_note(e, "approved", self.dr), orch.refer):
            self.assertTrue(step(enc).ok)
        self.assertEqual(enc.state, State.REFERRAL_READY)
        self.assertEqual(self.event_types(), ["consent_recorded", "transcript_created", "note_drafted", "suggestion_reviewed",
                                              "note_approved", "referral_created"])
        status = self.audit.verify_chain()
        self.assertEqual((status.ok, status.checked), (True, 6))
        approved = next(e for e in self.audit.events(EID) if e.event_type == "note_approved")
        self.assertEqual((approved.actor, approved.source_ids), ("dr_levi", (1, 2)))
        # No patient text may reach the audit log.
        leaked = [seg["text"] for seg in valid_transcript()["segments"]]
        leaked += [st["text"] for sec in valid_note()["sections"] for st in sec["statements"]]
        raw = self.audit_text()
        self.assertFalse([t for t in leaked if t in raw])

    def test_handoff_types_flow_through(self):
        for handoff in (1, 2, 3):
            with self.subTest(handoff):
                orch = self.build(referrals=lambda n, t, h=handoff: mock_referral_service(n, t, h))
                enc = self.approved(orch)
                self.assertTrue(orch.refer(enc).ok)
                self.assertEqual(enc.referral["handoff_type"], handoff)

    def test_block_then_recover_flow(self):
        def low_confidence(eid, p):
            doc = mock_transcriber(eid, p)
            doc["segments"][1].update(confidence=0.3, corrected=False)
            return doc
        orch = self.build(transcriber=low_confidence)
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertFalse(orch.decide_note(enc, "approved", self.dr).ok)       # blocked
        self.assertTrue(orch.correct_segment(enc, 1, "عندي وجع بالركبة اليسرى", self.dr).ok)
        self.assertEqual((enc.state, enc.note), (State.TRANSCRIBED, None))      # stale note discarded
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertTrue(orch.review_suggestion(enc, 2, "accepted", self.dr).ok)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
        self.assertTrue(orch.refer(enc).ok)
        self.assertEqual(self.event_types(), [
            "consent_recorded", "transcript_created", "note_drafted", "guardrail_blocked", "segment_corrected",
            "note_invalidated", "note_drafted", "suggestion_reviewed", "note_approved", "referral_created"])
        self.assertTrue(self.audit.verify_chain().ok)

    def test_drafter_outage_then_recovery(self):
        calls = {"n": 0}
        def outage_then_ok(transcript):
            calls["n"] += 1
            if calls["n"] == 1:  # a plain error is not transient, so no retry within the call
                raise ConnectionError("model unreachable")
            return mock_note_drafter(transcript)
        orch = self.build(drafter=outage_then_ok)
        enc = self.started(orch)
        result = orch.draft_note(enc)
        self.assertEqual((result.ok, result.reasons, enc.state), (False, ("module_failed:note_drafter",), State.TRANSCRIBED))
        self.assertTrue(orch.draft_note(enc).ok)  # doctor retries later
        self.assertEqual(self.event_types(), ["consent_recorded", "transcript_created", "module_failed", "note_drafted"])

    def test_no_referral_path(self):
        orch = self.build()
        enc = self.approved(orch)
        self.assertTrue(orch.complete_without_referral(enc, self.dr).ok)
        self.assertEqual(self.event_types()[-1], "completed_without_referral")

    def test_encounters_are_isolated_in_one_audit_log(self):
        orch = self.build()
        a, b = self.started(orch, "enc_a"), self.started(orch, "enc_b")
        orch.draft_note(a)
        self.assertEqual(self.event_types("enc_a"), ["consent_recorded", "transcript_created", "note_drafted"])
        self.assertEqual(self.event_types("enc_b"), ["consent_recorded", "transcript_created"])
        self.assertEqual((a.transcript["encounter_id"], b.transcript["encounter_id"]), ("enc_a", "enc_b"))
        self.assertTrue(self.audit.verify_chain().ok)

    def test_audit_tampering_after_the_fact_is_detected(self):
        orch = self.build()
        enc = self.approved(orch)
        orch.refer(enc)
        raw = sqlite3.connect(self.audit.path)
        self.addCleanup(raw.close)
        raw.execute("DROP TRIGGER audit_no_update")
        raw.execute("UPDATE audit_events SET actor='someone_else' WHERE event_type='note_approved'")
        raw.commit()
        status = self.audit.verify_chain()
        approved_id = next(e.id for e in self.audit.events(EID) if e.event_type == "note_approved")
        self.assertEqual((status.ok, status.broken_at), (False, approved_id))


HOSTILE = ["'); DROP TABLE audit_events; --", "<script>alert(1)</script>", "\u202e reversed \u202c", "{0} {name} %s ${x}", "../../etc/passwd"]


class MultilingualAndHostileInputTests(OrchestratorTestCase):
    def test_mixed_language_encounter_with_english_note(self):
        def transcriber(eid, p):
            doc = mock_transcriber(eid, p)
            doc["segments"][0].update(lang="he", text="מה מפריע לך היום?")
            doc["segments"][2].update(lang="en", text="We need a knee MRI and an orthopedic referral")
            return doc

        def drafter(t):
            note = mock_note_drafter(t)
            note["language"] = "en"
            return note

        orch = self.build(transcriber=transcriber, drafter=drafter)
        enc = self.started(orch)
        for step in (orch.draft_note, lambda e: orch.review_suggestion(e, 2, "accepted", self.dr), lambda e: orch.decide_note(e, "approved", self.dr), orch.refer):
            self.assertTrue(step(enc).ok)
        self.assertEqual((enc.note["language"], enc.state), ("en", State.REFERRAL_READY))

    def test_hostile_text_is_inert_everywhere(self):
        def transcriber(eid, p):
            doc = mock_transcriber(eid, p)
            for seg, text in zip(doc["segments"], HOSTILE):
                seg["text"] = text
            return doc

        def drafter(t):
            note = mock_note_drafter(t)
            for st, text in zip((s for sec in note["sections"] for s in sec["statements"]), HOSTILE[::-1]):
                st["text"] = text
            return note

        orch = self.build(transcriber=transcriber, drafter=drafter)
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertTrue(orch.correct_segment(enc, 0, HOSTILE[0], self.dr).ok)
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertTrue(orch.review_suggestion(enc, 2, "accepted", self.dr).ok)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
        self.assertTrue(orch.refer(enc).ok)
        raw = self.audit_text()
        self.assertFalse([t for t in HOSTILE if t in raw])
        self.assertTrue(self.audit.verify_chain().ok)
        count = sqlite3.connect(self.audit.path).execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        self.assertEqual(count, len(self.audit.events()))

    def test_segment_text_length_boundary(self):
        def long_text(n):
            def transcriber(eid, p):
                doc = mock_transcriber(eid, p)
                doc["segments"][0]["text"] = "a" * n
                return doc
            return transcriber
        self.assertTrue(self.build(transcriber=long_text(4000)).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)
        self.assertFalse(self.build(transcriber=long_text(4001)).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)

    def test_extra_fields_from_any_module_are_blocked(self):
        def with_extra(factory):
            def wrapper(*args):
                doc = factory(*args)
                doc["debug_dump"] = "model reasoning"
                return doc
            return wrapper

        self.assertFalse(self.build(transcriber=with_extra(mock_transcriber)).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)
        orch = self.build(drafter=with_extra(mock_note_drafter))
        self.assertFalse(orch.draft_note(self.started(orch)).ok)
        orch = self.build(referrals=with_extra(mock_referral_service))
        enc = self.approved(orch)
        self.assertEqual((orch.refer(enc).ok, enc.state), (False, State.NOTE_APPROVED))


class RejectionLoopTests(OrchestratorTestCase):
    def test_reject_redraft_reject_redraft_approve(self):
        orch = self.build()
        enc = self.started(orch)
        for _ in range(2):
            self.assertTrue(orch.draft_note(enc).ok)
            self.assertTrue(orch.decide_note(enc, "rejected", self.dr).ok)
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertTrue(orch.review_suggestion(enc, 2, "accepted", self.dr).ok)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
        self.assertTrue(orch.refer(enc).ok)
        self.assertEqual(self.event_types().count("note_rejected"), 2)
        self.assertEqual(self.event_types().count("note_drafted"), 3)
        self.assertTrue(self.audit.verify_chain().ok)


class ConcurrentEncountersTests(OrchestratorTestCase):
    def test_parallel_encounters_do_not_interfere(self):
        orch = self.build()
        outcomes: dict[str, list[bool]] = {}
        errors: list[Exception] = []
        doctors = {n: self.doctor(f"dr_{n}") for n in range(8)}

        def run(n: int) -> None:
            eid = f"enc_t{n}"
            try:
                enc = orch.start(eid, "visit.wav", consent=True, recorded_by="dr_levi").encounter
                oks = [orch.draft_note(enc).ok, orch.review_suggestion(enc, 2, "accepted", doctors[n]).ok,
                       orch.decide_note(enc, "approved", doctors[n]).ok, orch.refer(enc).ok]
                outcomes[eid] = oks + [enc.state == State.REFERRAL_READY, enc.referral["encounter_id"] == eid]
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), 8)
        self.assertTrue(all(all(v) for v in outcomes.values()), outcomes)
        for n in range(8):
            self.assertEqual(self.event_types(f"enc_t{n}"), ["consent_recorded", "transcript_created", "note_drafted",
                                                             "suggestion_reviewed", "note_approved", "referral_created"])
            approved = next(e for e in self.audit.events(f"enc_t{n}") if e.event_type == "note_approved")
            self.assertEqual(approved.actor, f"dr_{n}")
        status = self.audit.verify_chain()
        self.assertEqual((status.ok, status.checked), (True, 48))
