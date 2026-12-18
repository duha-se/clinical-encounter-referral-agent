"""Unit/integration tests for core.orchestrator using mock modules."""
from __future__ import annotations

import os
import threading

from core.audit_log import AuditLogError
from core.orchestrator import Encounter, OrchestratorConfig, State, TransientModuleError, Violation
from tests.fixtures import mock_note_drafter, mock_referral_service, mock_transcriber, valid_referral
from tests.harness import EID, FIXED, OrchestratorTestCase


class StartTests(OrchestratorTestCase):
    def test_happy_path(self):
        enc = self.started(self.build())
        self.assertEqual((enc.state, len(enc.transcript["segments"])), (State.TRANSCRIBED, 3))
        self.assertEqual(self.event_types(), ["consent_recorded", "transcript_created"])

    def test_unsafe_audio_refs_never_reach_the_transcriber(self):
        outside = self.root / "outside.wav"
        outside.write_bytes(b"x")
        try:
            os.symlink(outside, self.audio_root / "link.wav")
            refs = ["link.wav"]
        except OSError:
            refs = []
        refs += ["../outside.wav", str(outside), "visit.txt", "missing.wav", "visit.wav\x00", "", None, 5, "a" * 513, "."]
        orch = self.build()
        for ref in refs:
            with self.subTest(repr(ref)[:30]):
                result = orch.start(EID, ref, consent=True, recorded_by="dr_levi")
                self.assertEqual((result.ok, result.reasons, result.encounter.state), (False, ("invalid_audio_ref",), State.CREATED))
        self.assertEqual(self.calls["transcriber"], 0)
        self.assertEqual(set(self.event_types()), {"step_rejected"})

    def test_invalid_encounter_id_raises(self):
        orch = self.build()
        for bad in ("", "../x", "a b", "enc\n", None, 7):
            with self.subTest(repr(bad)), self.assertRaises(ValueError):
                orch.start(bad, "visit.wav", consent=True, recorded_by="dr_levi")

    def test_malformed_transcripts_are_blocked(self):
        def no_segments(eid, p):
            doc = mock_transcriber(eid, p)
            del doc["segments"]
            return doc

        def other_encounter(eid, p):
            doc = mock_transcriber(eid, p)
            doc["encounter_id"] = "enc_999"
            return doc

        def dup_ids(eid, p):
            doc = mock_transcriber(eid, p)
            doc["segments"][1]["id"] = 0
            return doc

        for label, module in (("none", lambda e, p: None), ("empty", lambda e, p: {}), ("text", lambda e, p: "oops"),
                              ("no segments", no_segments), ("other encounter", other_encounter), ("dup ids", dup_ids)):
            with self.subTest(label):
                result = self.build(transcriber=module).start(EID, "visit.wav", consent=True, recorded_by="dr_levi")
                self.assertEqual((result.ok, result.reasons, result.encounter.state), (False, ("schema_consistency",), State.CREATED))
        self.assertEqual(set(self.event_types()), {"consent_recorded", "guardrail_blocked"})

    def test_module_failure_is_contained_and_message_not_logged(self):
        def boom(eid, p):
            raise RuntimeError("SECRET-PHI in message")
        result = self.build(transcriber=boom).start(EID, "visit.wav", consent=True, recorded_by="dr_levi")
        self.assertEqual((result.ok, result.reasons), (False, ("module_failed:transcriber",)))
        self.assertIn('"error": "RuntimeError"', self.audit_text())
        self.assertNotIn("SECRET", self.audit_text())

    def test_retry_policy(self):
        def flaky_once():
            state = {"n": 0}
            def fn(eid, p):
                state["n"] += 1
                if state["n"] == 1:
                    raise TransientModuleError()
                return mock_transcriber(eid, p)
            return fn

        self.assertTrue(self.build(transcriber=flaky_once()).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)
        self.assertEqual(self.calls["transcriber"], 2)

        self.calls["transcriber"] = 0
        def always_transient(eid, p):
            raise TransientModuleError()
        self.assertFalse(self.build(transcriber=always_transient).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)
        self.assertEqual(self.calls["transcriber"], 2)  # 1 try + 1 retry

        self.calls["transcriber"] = 0
        def permanent(eid, p):
            raise ValueError("bad")
        self.assertFalse(self.build(transcriber=permanent).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)
        self.assertEqual(self.calls["transcriber"], 1)  # non-transient errors are not retried


class GuardrailTests(OrchestratorTestCase):
    def draft_with(self, mutate):
        def drafter(transcript):
            note = mock_note_drafter(transcript)
            mutate(note)
            return note
        orch = self.build(drafter=drafter)
        return orch, self.started(orch)

    def test_module_cannot_self_approve(self):
        def approve(note):
            note["status"] = "approved"
            note["approval"] = {"decided_by": "model", "decided_at": "2026-12-07T10:00:00Z"}
        orch, enc = self.draft_with(approve)
        result = orch.draft_note(enc)
        self.assertEqual((result.ok, result.reasons, enc.state, enc.note), (False, ("draft_is_unapproved",), State.TRANSCRIBED, None))

    def test_missing_or_garbage_notes_blocked(self):
        for label, module in (("none", lambda t: None), ("string", lambda t: "x"), ("empty", lambda t: {})):
            with self.subTest(label):
                orch = self.build(drafter=module)
                result = orch.draft_note(self.started(orch))
                self.assertEqual((result.ok, result.reasons), (False, ("schema_consistency",)))

    def test_unknown_source_segment_blocked(self):
        orch, enc = self.draft_with(lambda n: n["sections"][0]["statements"][0].update(source_ids=[99]))
        self.assertEqual(orch.draft_note(enc).reasons, ("schema_consistency",))

    def test_speaker_attribution(self):
        orch, enc = self.draft_with(lambda n: n["sections"][0]["statements"][0].update(source_ids=[0]))  # patient claim cites doctor
        self.assertEqual(orch.draft_note(enc).reasons, ("speaker_attribution",))
        orch, enc = self.draft_with(lambda n: n["sections"][2]["statements"][0].update(source_ids=[1]))  # doctor claim cites patient
        self.assertEqual(orch.draft_note(enc).reasons, ("speaker_attribution",))
        orch, enc = self.draft_with(lambda n: n["sections"][0]["statements"][0].update(source_ids=[0, 1]))  # mixed is fine
        self.assertTrue(orch.draft_note(enc).ok)

    def test_low_confidence_blocks_approval_until_corrected(self):
        def low(eid, p):
            doc = mock_transcriber(eid, p)
            doc["segments"][1].update(confidence=0.3, corrected=False)
            return doc
        orch = self.build(transcriber=low)
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        result = orch.decide_note(enc, "approved", self.dr)
        self.assertEqual((result.ok, result.reasons, enc.state),
                         (False, ("low_confidence_uncorrected", "suggestions_unreviewed"), State.NOTE_DRAFTED))
        self.assertNotIn("approval", enc.note)
        self.assertTrue(orch.decide_note(enc, "rejected", self.dr).ok)  # rejecting is never blocked by it

    def test_confidence_exactly_at_threshold_passes(self):
        def edge(eid, p):
            doc = mock_transcriber(eid, p)
            doc["segments"][1].update(confidence=0.6, corrected=False)
            return doc
        orch = self.build(transcriber=edge)
        enc = self.started(orch)
        orch.draft_note(enc)
        self.assertTrue(orch.review_suggestion(enc, 2, "accepted", self.dr).ok)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)

    def test_extra_guardrails_block_and_fail_closed(self):
        def deny(ctx):
            return [Violation("custom_rule", "denied")] if ctx.checkpoint == "after_draft" else []
        orch = self.build(extra=(deny,))
        enc = self.started(orch)
        self.assertEqual(orch.draft_note(enc).reasons, ("custom_rule",))

        def broken(ctx):
            raise KeyError("boom")
        orch = self.build(extra=(broken,))
        self.assertEqual(orch.start(EID, "visit.wav", consent=True, recorded_by="dr_levi").reasons, ("broken",))

    def test_modules_cannot_mutate_retained_state(self):
        retained = {}
        def evil(transcript):
            transcript["segments"].clear()  # mutate our input
            note = mock_note_drafter({"encounter_id": EID})
            retained["note"] = note
            return note
        orch = self.build(drafter=evil)
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        retained["note"]["status"] = "approved"  # mutate after returning
        self.assertEqual((len(enc.transcript["segments"]), enc.note["status"]), (3, "draft"))


class WorkflowTests(OrchestratorTestCase):
    def test_out_of_order_calls_are_rejected(self):
        orch = self.build()
        fresh = Encounter(EID)
        transcribed = self.started(orch)
        drafted = self.drafted(orch)
        approved = self.approved(orch)
        cases = [
            ("draft", orch.draft_note, fresh, "created"),
            ("decide", lambda e: orch.decide_note(e, "approved", self.dr), transcribed, "transcribed"),
            ("refer", orch.refer, transcribed, "transcribed"),
            ("correct", lambda e: orch.correct_segment(e, 1, "x", self.dr), approved, "note_approved"),
            ("complete", lambda e: orch.complete_without_referral(e, self.dr), drafted, "note_drafted"),
        ]
        for label, call, enc, state in cases:
            with self.subTest(label):
                before = enc.state
                result = call(enc)
                self.assertEqual((result.ok, result.reasons, enc.state), (False, (f"invalid_state:{state}",), before))
        self.assertIn("step_rejected", self.event_types())

    def test_invalid_decisions_are_rejected(self):
        orch = self.build()
        enc = self.drafted(orch)
        for decision in ("maybe", "", None, "APPROVED", ["approved"]):
            with self.subTest(repr(decision)):
                result = orch.decide_note(enc, decision, self.dr)
                self.assertEqual((result.ok, result.reasons, enc.state), (False, ("invalid_decision",), State.NOTE_DRAFTED))

    def test_approval_is_written_by_code(self):
        orch = self.build()
        enc = self.approved(orch)
        self.assertEqual(enc.note["status"], "approved")
        self.assertEqual(enc.note["approval"], {"decided_by": "dr_levi", "decided_at": "2026-12-07T12:00:00Z"})

    def test_rejection_allows_redraft_but_never_referral(self):
        orch = self.build()
        enc = self.drafted(orch)
        self.assertTrue(orch.decide_note(enc, "rejected", self.dr).ok)
        self.assertEqual(enc.state, State.NOTE_REJECTED)
        self.assertEqual(orch.refer(enc).reasons, ("referral_requires_approved_note",))
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertEqual((enc.state, "approval" in enc.note), (State.NOTE_DRAFTED, False))

    def test_correction_updates_segment_and_invalidates_note(self):
        orch = self.build()
        enc = self.drafted(orch)
        self.assertTrue(orch.correct_segment(enc, 2, "تصحيح من الطبيب", self.dr).ok)
        seg = enc.transcript["segments"][2]
        self.assertEqual((seg["text"], seg["corrected"]), ("تصحيح من الطبيب", True))
        self.assertEqual((enc.state, enc.note), (State.TRANSCRIBED, None))
        self.assertEqual(self.event_types()[-2:], ["segment_corrected", "note_invalidated"])
        self.assertNotIn("تصحيح", self.audit_text())

    def test_bad_corrections_change_nothing(self):
        orch = self.build()
        enc = self.drafted(orch)
        original = enc.transcript["segments"][1]["text"]
        for seg_id, text in ((99, "x"), (True, "x"), ("1", "x"), (-1, "x"), (None, "x"),
                             (1, "   "), (1, 5), (1, None), (1, "a" * 4001)):
            with self.subTest((seg_id, str(text)[:5])):
                self.assertFalse(orch.correct_segment(enc, seg_id, text, self.dr).ok)
        self.assertEqual((enc.transcript["segments"][1]["text"], enc.state), (original, State.NOTE_DRAFTED))

    def test_referral_blocked_before_approval_and_module_not_called(self):
        orch = self.build()
        enc = self.drafted(orch)
        result = orch.refer(enc)
        self.assertEqual((result.ok, result.reasons, enc.state), (False, ("referral_requires_approved_note",), State.NOTE_DRAFTED))
        self.assertEqual(self.calls["referrals"], 0)

    def test_referral_flag_is_set_by_code(self):
        orch = self.build()  # mock service returns doctor_approved=False
        enc = self.approved(orch)
        self.assertTrue(orch.refer(enc).ok)
        self.assertEqual((enc.state, enc.referral["doctor_approved"]), (State.REFERRAL_READY, True))

    def test_bad_referrals_are_blocked_and_state_kept(self):
        def other_encounter(note, t):
            ref = mock_referral_service(note, t)
            ref["encounter_id"] = "enc_999"
            return ref
        def incomplete(note, t):
            ref = mock_referral_service(note, t)
            del ref["service"]
            return ref
        def handoff2_without_contact(note, t):
            ref = valid_referral(2)
            ref["encounter_id"] = note["encounter_id"]
            del ref["booking_contact"]
            return ref
        for label, module in (("none", lambda n, t: None), ("other encounter", other_encounter),
                              ("incomplete", incomplete), ("handoff 2 w/o contact", handoff2_without_contact)):
            with self.subTest(label):
                orch = self.build(referrals=module)
                enc = self.approved(orch)
                result = orch.refer(enc)
                self.assertEqual((result.ok, result.reasons, enc.state, enc.referral), (False, ("schema_consistency",), State.NOTE_APPROVED, None))

    def test_referral_module_failure(self):
        def boom(n, t):
            raise RuntimeError("down")
        orch = self.build(referrals=boom)
        enc = self.approved(orch)
        result = orch.refer(enc)
        self.assertEqual((result.ok, result.reasons, enc.state), (False, ("module_failed:referral_service",), State.NOTE_APPROVED))

    def test_complete_without_referral(self):
        orch = self.build()
        enc = self.approved(orch)
        self.assertTrue(orch.complete_without_referral(enc, self.dr).ok)
        self.assertEqual(enc.state, State.COMPLETED)
        self.assertFalse(orch.refer(enc).ok)


class AuditFailClosedTests(OrchestratorTestCase):
    class FlakyAudit:
        def __init__(self, inner, fail_on):
            self.inner, self.fail_on = inner, fail_on

        def record(self, eid, stage, event, **kwargs):
            if event == self.fail_on:
                raise AuditLogError("disk full")
            return self.inner.record(eid, stage, event, **kwargs)

    def test_unauditable_step_does_not_change_state(self):
        for step, fail_on in (("draft", "note_drafted"), ("approve", "note_approved")):
            with self.subTest(step):
                orch = self.build(audit=self.FlakyAudit(self.audit, fail_on))
                enc = self.started(orch) if step == "draft" else self.reviewed(orch)
                before = (enc.state, enc.note)
                with self.assertRaises(AuditLogError):
                    orch.draft_note(enc) if step == "draft" else orch.decide_note(enc, "approved", self.dr)
                self.assertEqual((enc.state, enc.note), before)

    def test_unauditable_start_raises(self):
        orch = self.build(audit=self.FlakyAudit(self.audit, "transcript_created"))
        with self.assertRaises(AuditLogError):
            orch.start(EID, "visit.wav", consent=True, recorded_by="dr_levi")


class DeciderIdTests(OrchestratorTestCase):
    """Decision steps need a well-formed decided_by label; it is recorded, not authenticated."""

    BAD = ("dr levi", "", None, 5, "x" * 65, "dr\n", "dr/levi", ["dr"], "../x", "<b>dr</b>")

    def test_every_decision_step_rejects_a_bad_label(self):
        orch = self.build()
        for bad in self.BAD:
            for step in ("decide", "correct", "complete"):
                with self.subTest(f"{bad!r} / {step}"):
                    enc = self.approved(orch) if step == "complete" else self.drafted(orch)
                    before = (enc.state, enc.note, enc.transcript)
                    result = {"decide": lambda: orch.decide_note(enc, "approved", bad),
                              "correct": lambda: orch.correct_segment(enc, 1, "x", bad),
                              "complete": lambda: orch.complete_without_referral(enc, bad)}[step]()
                    self.assertEqual((result.ok, result.reasons), (False, ("invalid_decided_by",)))
                    self.assertEqual((enc.state, enc.note, enc.transcript), before)
        self.assertIn("step_rejected", self.event_types())
        self.assertNotIn("dr levi", self.audit_text())  # a rejected label is never written to the log

    def test_valid_labels_are_recorded_as_the_actor(self):
        orch = self.build()
        enc = self.approved(orch)
        orch.complete_without_referral(enc, "dr.a@clinic-1")
        actors = {e.event_type: e.actor for e in self.audit.events(EID)}
        self.assertEqual((actors["note_approved"], actors["completed_without_referral"]), ("dr_levi", "dr.a@clinic-1"))

    def test_system_steps_need_no_label(self):
        orch = self.build()
        enc = self.approved(orch)
        self.assertTrue(orch.refer(enc).ok)


class TimeoutTests(OrchestratorTestCase):
    def setUp(self):
        super().setUp()
        self.release = threading.Event()
        self.addCleanup(self.release.set)  # frees any deliberately hung worker threads

    def hung(self, *args):
        self.release.wait(10)
        return mock_transcriber(args[0], args[1]) if len(args) == 2 else None

    def test_hung_module_times_out_without_changing_state_or_retrying(self):
        orch = self.build(transcriber=self.hung, timeout=0.2)
        result = orch.start(EID, "visit.wav", consent=True, recorded_by="dr_levi")
        self.assertEqual((result.ok, result.reasons, result.encounter.state), (False, ("module_failed:transcriber",), State.CREATED))
        self.assertEqual(self.calls["transcriber"], 1)  # not retried
        self.assertIn('"error": "ModuleTimeout"', self.audit_text())

    def test_late_result_is_ignored_and_slot_is_released(self):
        orch = self.build(transcriber=self.hung, timeout=0.2, max_inflight=1)
        self.assertFalse(orch.start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)
        self.release.set()  # the abandoned call now finishes; its result must be discarded
        for _ in range(100):
            if orch._slots.acquire(blocking=False):
                orch._slots.release()
                break
            threading.Event().wait(0.02)
        else:
            self.fail("slot was never released")
        self.assertTrue(self.build(max_inflight=1).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)

    def test_slow_but_in_time_module_succeeds(self):
        def slow(eid, path):
            threading.Event().wait(0.05)
            return mock_transcriber(eid, path)
        self.assertTrue(self.build(transcriber=slow, timeout=2).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)

    def test_all_slots_busy_fails_fast_without_spawning(self):
        orch = self.build(transcriber=self.hung, timeout=0.1, max_inflight=1)
        self.assertFalse(orch.start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)           # leaves one hung call holding the only slot
        before = threading.active_count()
        result = orch.start("enc_002", "visit.wav", consent=True, recorded_by="dr_levi")
        self.assertEqual((result.ok, result.reasons), (False, ("module_failed:transcriber",)))
        self.assertEqual(threading.active_count(), before)           # nothing new was started
        self.assertIn('"error": "ModuleBusy"', self.audit_text())
        self.assertEqual(self.calls["transcriber"], 1)

    def test_errors_and_transient_retries_cross_the_thread_boundary(self):
        def boom(eid, path):
            raise RuntimeError("SECRET-PHI")
        result = self.build(transcriber=boom).start(EID, "visit.wav", consent=True, recorded_by="dr_levi")
        self.assertEqual(result.reasons, ("module_failed:transcriber",))
        self.assertIn('"error": "RuntimeError"', self.audit_text())
        self.assertNotIn("SECRET", self.audit_text())

        state = {"n": 0}
        def flaky(eid, path):
            state["n"] += 1
            if state["n"] == 1:
                raise TransientModuleError()
            return mock_transcriber(eid, path)
        self.assertTrue(self.build(transcriber=flaky).start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)

    def test_system_exit_inside_a_module_is_contained(self):
        def quitter(eid, path):
            raise SystemExit(1)
        result = self.build(transcriber=quitter).start(EID, "visit.wav", consent=True, recorded_by="dr_levi")
        self.assertEqual((result.ok, result.reasons), (False, ("module_failed:transcriber",)))

    def test_config_validation(self):
        base = {"audio_root": self.audio_root}
        bad_values = [("module_timeout_seconds", v) for v in (0, -1, float("nan"), float("inf"), True, "5", 3601)]
        bad_values += [("max_inflight_calls", v) for v in (0, -1, True, 1.5)]
        bad_values += [("max_retries", v) for v in (-1, 6, True, 1.5)]
        bad_values += [("low_confidence_threshold", v) for v in (-0.1, 1.1, float("nan"), True, None)]
        for field, value in bad_values:
            with self.subTest((field, value)), self.assertRaises(ValueError):
                OrchestratorConfig(**base, **{field: value})
        OrchestratorConfig(**base, module_timeout_seconds=0.5, max_inflight_calls=1, max_retries=0, low_confidence_threshold=0)


class ConsentTests(OrchestratorTestCase):
    def test_no_consent_means_nothing_runs(self):
        orch = self.build()
        for consent in (False, None, 0, 1, "yes", "True", [True]):
            with self.subTest(repr(consent)):
                result = orch.start(EID, "visit.wav", consent=consent, recorded_by="dr_levi")
                self.assertEqual((result.ok, result.reasons, result.encounter.state), (False, ("consent_required",), State.CREATED))
        self.assertEqual(self.calls["transcriber"], 0)
        self.assertEqual(set(self.event_types()), {"step_rejected"})

    def test_consent_is_recorded_before_any_module_is_called(self):
        order = []
        def transcriber(eid, path):
            order.append([e.event_type for e in self.audit.events(eid)])
            return mock_transcriber(eid, path)
        orch = self.build(transcriber=transcriber)
        self.assertTrue(orch.start(EID, "visit.wav", consent=True, recorded_by="dr.levi").ok)
        self.assertEqual(order, [["consent_recorded"]])
        self.assertEqual(self.audit.events(EID)[0].actor, "dr.levi")

    def test_bad_recorded_by_is_rejected_before_consent_is_logged(self):
        orch = self.build()
        for bad in ("dr levi", "", None, "x" * 65):
            with self.subTest(repr(bad)):
                result = orch.start(EID, "visit.wav", consent=True, recorded_by=bad)
                self.assertEqual(result.reasons, ("invalid_decided_by",))
        self.assertNotIn("consent_recorded", self.event_types())
        self.assertEqual(self.calls["transcriber"], 0)

    def test_consent_is_logged_even_if_the_transcriber_then_fails(self):
        def boom(eid, path):
            raise RuntimeError("down")
        orch = self.build(transcriber=boom)
        self.assertFalse(orch.start(EID, "visit.wav", consent=True, recorded_by="dr_levi").ok)
        self.assertEqual(self.event_types(), ["consent_recorded", "module_failed"])

    def test_keyword_only_so_it_cannot_be_skipped_by_accident(self):
        orch = self.build()
        with self.assertRaises(TypeError):
            orch.start(EID, "visit.wav")  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            orch.start(EID, "visit.wav", True, "dr_levi")  # type: ignore[misc]


class SuggestionReviewTests(OrchestratorTestCase):
    def suggestion(self, enc):
        return next(st for sec in enc.note["sections"] for st in sec["statements"] if st["id"] == 2)

    def test_pending_suggestion_blocks_approval_until_reviewed(self):
        orch = self.build()
        enc = self.drafted(orch)
        result = orch.decide_note(enc, "approved", self.dr)
        self.assertEqual((result.ok, result.reasons), (False, ("suggestions_unreviewed",)))
        self.assertTrue(orch.review_suggestion(enc, 2, "rejected", self.dr).ok)   # rejecting also counts as reviewed
        self.assertEqual(self.suggestion(enc)["review_status"], "rejected")
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)

    def test_review_is_audited_without_text(self):
        orch = self.build()
        enc = self.drafted(orch)
        orch.review_suggestion(enc, 2, "accepted", "dr.a")
        event = next(e for e in self.audit.events(EID) if e.event_type == "suggestion_reviewed")
        self.assertEqual((event.actor, event.details), ("dr.a", {"statement_id": 2, "decision": "accepted"}))
        self.assertNotIn("meniscal", self.audit_text())

    def test_invalid_review_requests_change_nothing(self):
        orch = self.build()
        enc = self.drafted(orch)
        cases = [(2, "maybe", self.dr, "invalid_decision"), (2, None, self.dr, "invalid_decision"),
                 (1, "accepted", self.dr, "unknown_statement"),      # a patient statement is not a suggestion
                 (99, "accepted", self.dr, "unknown_statement"), (True, "accepted", self.dr, "unknown_statement"),
                 ("2", "accepted", self.dr, "unknown_statement"), (None, "accepted", self.dr, "unknown_statement"),
                 (2, "accepted", "bad id", "invalid_decided_by")]
        for statement_id, decision, who, reason in cases:
            with self.subTest((statement_id, decision, who)):
                before = (enc.state, str(enc.note))
                result = orch.review_suggestion(enc, statement_id, decision, who)
                self.assertEqual((result.ok, result.reasons), (False, (reason,)))
                self.assertEqual((enc.state, str(enc.note)), before)

    def test_only_a_drafted_note_can_be_reviewed(self):
        orch = self.build()
        for enc in (self.started(orch), self.approved(orch)):
            result = orch.review_suggestion(enc, 2, "accepted", self.dr)
            self.assertEqual((result.ok, result.reasons[0].split(":")[0]), (False, "invalid_state"))

    def test_a_module_cannot_pre_review_or_pre_edit(self):
        for label, mutate in (("accepted", lambda st: st.update(review_status="accepted")),
                              ("rejected", lambda st: st.update(review_status="rejected")),
                              ("edited flag", lambda st: st.update(edited=True))):
            with self.subTest(label):
                def drafter(t, mutate=mutate):
                    note = mock_note_drafter(t)
                    mutate(note["sections"][1]["statements"][0])
                    return note
                orch = self.build(drafter=drafter)
                result = orch.draft_note(self.started(orch))
                self.assertEqual((result.ok, result.reasons), (False, ("draft_is_unapproved",)))

    def test_missing_review_status_counts_as_pending(self):
        def drafter(t):
            note = mock_note_drafter(t)
            del note["sections"][1]["statements"][0]["review_status"]
            return note
        orch = self.build(drafter=drafter)
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        self.assertEqual(orch.decide_note(enc, "approved", self.dr).reasons, ("suggestions_unreviewed",))

    def test_rejecting_the_note_does_not_need_the_review(self):
        orch = self.build()
        enc = self.drafted(orch)
        self.assertTrue(orch.decide_note(enc, "rejected", self.dr).ok)


class EditStatementTests(OrchestratorTestCase):
    def test_doctor_edit_is_applied_flagged_and_audited_by_hash(self):
        orch = self.build()
        enc = self.drafted(orch)
        self.assertTrue(orch.edit_statement(enc, 1, "כאב בברך שמאל כשבועיים", "dr.a").ok)
        st = enc.note["sections"][0]["statements"][0]
        self.assertEqual((st["text"], st["edited"], st["source_ids"]), ("כאב בברך שמאל כשבועיים", True, [1]))
        event = next(e for e in self.audit.events(EID) if e.event_type == "statement_edited")
        self.assertEqual((event.actor, event.source_ids, event.details["statement_id"]), ("dr.a", (1,), 1))
        self.assertNotIn("שמאל", self.audit_text())

    def test_editing_a_reviewed_suggestion_sends_it_back_to_pending(self):
        orch = self.build()
        enc = self.reviewed(orch)
        self.assertTrue(orch.edit_statement(enc, 2, "Probable meniscal tear", self.dr).ok)
        self.assertEqual(enc.note["sections"][1]["statements"][0]["review_status"], "pending")
        self.assertEqual(orch.decide_note(enc, "approved", self.dr).reasons, ("suggestions_unreviewed",))

    def test_invalid_edits_change_nothing(self):
        orch = self.build()
        enc = self.drafted(orch)
        cases = [(1, "   ", self.dr), (1, "", self.dr), (1, None, self.dr), (1, 5, self.dr), (1, "a" * 2001, self.dr),
                 (99, "x", self.dr), (True, "x", self.dr), ("1", "x", self.dr), (1, "x", "bad id"), (1, "x", None)]
        for statement_id, text, who in cases:
            with self.subTest((statement_id, str(text)[:6], who)):
                before = (enc.state, str(enc.note))
                self.assertFalse(orch.edit_statement(enc, statement_id, text, who).ok)
                self.assertEqual((enc.state, str(enc.note)), before)

    def test_edit_only_while_the_note_is_a_draft(self):
        orch = self.build()
        for enc in (self.started(orch), self.approved(orch)):
            result = orch.edit_statement(enc, 1, "x", self.dr)
            self.assertEqual((result.ok, result.reasons[0].split(":")[0]), (False, "invalid_state"))

    def test_hostile_text_in_an_edit_stays_inert(self):
        orch = self.build()
        enc = self.drafted(orch)
        payload = "'); DROP TABLE audit_events; --<script>alert(1)</script>"
        self.assertTrue(orch.edit_statement(enc, 1, payload, self.dr).ok)
        self.assertNotIn(payload, self.audit_text())
        self.assertTrue(self.audit.verify_chain().ok)
