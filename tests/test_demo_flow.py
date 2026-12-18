"""Tests for core.demo_flow: the scripted visit that the demo screen drives."""
from __future__ import annotations

from core import demo_modules
from core.demo_flow import DEMO_AUDIO, STEPS, DemoRun, ensure_demo_audio
from core.orchestrator import State
from core.validate_schemas import check_consistency
from i18n.loader import LANGUAGES, load_catalog
from services_guide.referral import build_referral
from tests.harness import OrchestratorTestCase


class DemoFlowTests(OrchestratorTestCase):
    def demo_orch(self, **overrides):
        modules = dict(transcriber=demo_modules.demo_transcribe, drafter=demo_modules.demo_draft_note,
                       referrals=build_referral)  # the real module: it never picks a service for the doctor
        modules.update(overrides)
        return self.build(**modules)

    def test_review_is_skipped_when_the_drafter_has_no_suggestion(self):
        from documentation_agent.draft_note import draft_note

        run = DemoRun(self.demo_orch(drafter=draft_note), "dr.demo")
        for _ in STEPS:
            if run.finished:
                break
            self.assertTrue(run.advance().as_expected)
        self.assertTrue(run.finished)
        self.assertEqual(run.skipped, {"review_suggestion"})
        self.assertEqual(run.encounter.state, State.NOTE_APPROVED)

    def test_full_run_with_the_demo_modules(self):
        run = DemoRun(self.demo_orch(), "dr.demo")
        outcomes = []
        while not run.finished:
            outcomes.append(run.advance())
        self.assertTrue(all(o.as_expected for o in outcomes))
        self.assertEqual([o.step.id for o in outcomes], [s.id for s in STEPS])
        self.assertEqual([o.result.ok for o in outcomes], [s.expect_ok for s in STEPS])
        # The last step is blocked on purpose: the doctor chooses the service on the Referral page, so nothing is created here.
        self.assertEqual(run.encounter.state, State.NOTE_APPROVED)
        self.assertIsNone(run.encounter.referral)
        self.assertEqual(check_consistency(run.encounter.transcript, run.encounter.note, None), [])

    def test_the_three_blocked_steps_show_the_right_reasons(self):
        run = DemoRun(self.demo_orch(), "dr.demo")
        reasons = {}
        while not run.finished:
            outcome = run.advance()
            if not outcome.step.expect_ok:
                reasons[outcome.step.id] = outcome.result.reasons
        self.assertEqual(reasons, {"start_without_consent": ("consent_required",),
                                   "approve_too_early": ("low_confidence_uncorrected", "suggestions_unreviewed"),
                                   "issue_referral": ("form17_answer_required",)})

    def test_audit_trail_of_a_full_run(self):
        run = DemoRun(self.demo_orch(), "dr.demo")
        while not run.finished:
            run.advance()
        types = self.event_types(run.encounter_id)
        for expected in ("step_rejected", "consent_recorded", "transcript_created", "note_drafted", "guardrail_blocked",
                         "segment_corrected", "note_invalidated", "suggestion_reviewed", "note_approved", "module_refused"):
            self.assertIn(expected, types)
        approved = next(e for e in self.audit.events(run.encounter_id) if e.event_type == "note_approved")
        self.assertEqual(approved.actor, "dr.demo")
        self.assertTrue(self.audit.verify_chain().ok)

    def test_a_step_that_misbehaves_does_not_advance(self):
        # With the plain mock modules the transcript has no low-confidence sentence, so "approve too early" is NOT blocked.
        # Using a drafter without suggestions would also change behaviour; here we only check the "not as expected" path.
        def no_suggestion_drafter(t):
            note = demo_modules.demo_draft_note(t)
            note["sections"][1]["statements"][0].update(kind="doctor_statement", source_ids=[2])
            note["sections"][1]["statements"][0].pop("references")
            note["sections"][1]["statements"][0].pop("review_status")
            return note
        def confident(eid, path):
            doc = demo_modules.demo_transcribe(eid, path)
            doc["segments"][1]["confidence"] = 0.99
            return doc
        run = DemoRun(self.demo_orch(transcriber=confident, drafter=no_suggestion_drafter), "dr.demo")
        run.advance(); run.advance(); run.advance()          # consent blocked, start, draft
        outcome = run.advance()                              # approve too early: succeeds, which was not expected
        self.assertEqual((outcome.step.id, outcome.result.ok, outcome.as_expected), ("approve_too_early", True, False))
        self.assertEqual(run.index, 3)                       # did not advance

    def test_cannot_advance_past_the_end(self):
        run = DemoRun(self.demo_orch(), "dr.demo")
        while not run.finished:
            run.advance()
        self.assertIsNone(run.next_step)
        with self.assertRaises(IndexError):
            run.advance()

    def test_encounter_id_is_valid_and_unique_per_run(self):
        ids = {DemoRun(self.demo_orch(), "dr.demo").encounter_id for _ in range(20)}
        self.assertEqual(len(ids), 20)
        self.assertTrue(all(i.startswith("demo_") and len(i) == 13 for i in ids))

    def test_the_placeholder_audio_stays_inside_the_audio_root(self):
        target = self.root / "other_audio_root"
        ensure_demo_audio(target)
        ensure_demo_audio(target)  # idempotent
        self.assertEqual([p.name for p in target.iterdir()], [DEMO_AUDIO])

    def test_a_bad_doctor_label_blocks_the_steps_that_need_one(self):
        run = DemoRun(self.demo_orch(), "bad id")
        outcome = run.advance()                      # consent step: blocked anyway, so this "works"
        self.assertTrue(outcome.as_expected)
        outcome = run.advance()                      # start with a bad recorded_by is rejected
        self.assertEqual((outcome.result.ok, outcome.result.reasons, outcome.as_expected), (False, ("invalid_decided_by",), False))


class DemoTranslationTests(OrchestratorTestCase):
    def test_every_step_and_label_is_translated(self):
        keys = [f"demo.step_{s.id}" for s in STEPS] + ["nav.demo", "demo.intro", "demo.run_next", "demo.restart", "demo.result_ok",
                "demo.result_blocked", "demo.finished", "demo.card_title", "demo.card_service", "demo.card_codes", "demo.card_where",
                "demo.card_bring", "demo.card_cost", "demo.card_coverage", "demo.card_appointment", "demo.card_support"]
        for lang in LANGUAGES:
            catalog = load_catalog(lang)
            self.assertEqual([k for k in keys if k not in catalog], [], lang)
