"""Seeded random operation sequences: safety invariants must hold after every step."""
from __future__ import annotations

import copy
import random

from core.orchestrator import Encounter, State, TransientModuleError
from core.validate_schemas import check_consistency
from tests.fixtures import mock_note_drafter, mock_referral_service, mock_transcriber
from tests.harness import OrchestratorTestCase

DOCTOR = "dr_fuzz"
OPS = ("start", "start_bad", "start_no_consent", "draft", "review", "edit", "approve", "reject", "bad_decision",
       "correct", "correct_bad", "refer", "complete")


class StateMachineFuzzTests(OrchestratorTestCase):
    def faulty_modules(self, rng: random.Random):
        def transcriber(eid, path):
            roll = rng.random()
            if roll < 0.1:
                raise RuntimeError("asr down")
            if roll < 0.2:
                raise TransientModuleError()
            doc = mock_transcriber(eid, path)
            if roll < 0.5:
                doc["segments"][1].update(confidence=0.2, corrected=False)  # exercises the low-confidence guardrail
            return doc

        def drafter(transcript):
            roll = rng.random()
            note = mock_note_drafter(transcript)
            if roll < 0.1:
                raise RuntimeError("llm down")
            if roll < 0.2:
                note.update(status="approved", approval={"decided_by": "model", "decided_at": "2026-12-07T10:00:00Z"})
            elif roll < 0.3:
                note["sections"][0]["statements"][0]["source_ids"] = [99]
            elif roll < 0.4:
                note["sections"][1]["statements"][0]["review_status"] = "accepted"  # a module may not pre-review
            return note

        def referrals(note, transcript):
            roll = rng.random()
            if roll < 0.15:
                raise RuntimeError("catalog down")
            referral = mock_referral_service(note, transcript, rng.choice((1, 2, 3)))
            if roll < 0.3:
                referral["encounter_id"] = "enc_other"
            return referral

        return transcriber, drafter, referrals

    def check_invariants(self, enc: Encounter, eid: str) -> None:
        note, referral = enc.note, enc.referral
        if enc.state in (State.NOTE_APPROVED, State.REFERRAL_READY, State.COMPLETED):
            self.assertEqual((note["status"], note["approval"]["decided_by"]), ("approved", DOCTOR))
            pending = [st["id"] for sec in note["sections"] for st in sec["statements"]
                       if st["kind"] == "suggestion" and st.get("review_status", "pending") == "pending"]
            self.assertEqual(pending, [], "an approved note must have no unreviewed suggestion")
        if enc.state == State.NOTE_DRAFTED:
            self.assertEqual(note["status"], "draft")
            self.assertNotIn("approval", note)
        if enc.state == State.NOTE_REJECTED:
            self.assertEqual(note["status"], "rejected")
        if enc.state in (State.CREATED, State.TRANSCRIBED):
            self.assertIsNone(note)
        if enc.state == State.CREATED:
            self.assertIsNone(enc.transcript)
        if referral is not None:
            self.assertEqual(enc.state, State.REFERRAL_READY)
            self.assertTrue(referral["doctor_approved"])
            self.assertEqual(referral["encounter_id"], eid)
        if enc.transcript is not None:
            self.assertEqual(check_consistency(enc.transcript, note, referral), [])

    @staticmethod
    def natural_op(rng: random.Random, enc: Encounter) -> str:
        """The step a doctor would take next; mixed with random ops so deep states are reached."""
        return {
            State.CREATED: "start",
            State.TRANSCRIBED: "draft",
            State.NOTE_DRAFTED: rng.choice(("review", "approve", "approve", "reject", "correct", "edit")),
            State.NOTE_REJECTED: "draft",
            State.NOTE_APPROVED: rng.choice(("refer", "refer", "complete")),
        }.get(enc.state, rng.choice(OPS))

    def run_sequence(self, seed: int, steps: int = 20) -> None:
        rng = random.Random(seed)
        eid = f"fz_{seed}"
        transcriber, drafter, referrals = self.faulty_modules(rng)
        orch = self.build(transcriber=transcriber, drafter=drafter, referrals=referrals)
        enc = Encounter(eid)
        doctor = self.doctor(DOCTOR)
        for step in range(steps):
            op = self.natural_op(rng, enc) if rng.random() < 0.6 else rng.choice(OPS)
            before = (enc.state, copy.deepcopy(enc.transcript), copy.deepcopy(enc.note), copy.deepcopy(enc.referral))
            events_before = len(self.audit.events(eid, limit=10_000))
            if op in ("start", "start_bad", "start_no_consent"):
                result = orch.start(eid, "visit.wav" if op != "start_bad" else "missing.wav",
                                    consent=op != "start_no_consent", recorded_by="dr_levi")
                if result.ok:
                    enc = result.encounter
            elif op == "draft":
                result = orch.draft_note(enc)
            elif op == "review":
                result = orch.review_suggestion(enc, rng.choice((2, 2, 99)), rng.choice(("accepted", "rejected", "maybe")), doctor)
            elif op == "edit":
                result = orch.edit_statement(enc, rng.choice((1, 2, 3, 99)), rng.choice(("edited text", "  ")), doctor)
            elif op in ("approve", "reject"):
                result = orch.decide_note(enc, "approved" if op == "approve" else "rejected", doctor)
            elif op == "bad_decision":
                result = orch.decide_note(enc, rng.choice(("maybe", "")), doctor)
            elif op == "correct":
                result = orch.correct_segment(enc, rng.randrange(3), "corrected text", doctor)
            elif op == "correct_bad":
                result = orch.correct_segment(enc, rng.choice((99, -1)), rng.choice(("x", "  ")), doctor)
            elif op == "refer":
                result = orch.refer(enc)
            else:
                result = orch.complete_without_referral(enc, doctor)
            label = f"seed={seed} step={step} op={op}"
            self.assertGreater(len(self.audit.events(eid, limit=10_000)), events_before, f"{label}: every step must be audited")
            if not result.ok and op not in ("start", "start_bad", "start_no_consent"):
                self.assertEqual((enc.state, enc.transcript, enc.note, enc.referral), before, f"{label}: failed step changed state")
            self.check_invariants(enc, eid)

    def test_random_sequences_preserve_invariants(self):
        for seed in range(25):
            with self.subTest(seed=seed):
                self.run_sequence(seed)
        status = self.audit.verify_chain()
        self.assertTrue(status.ok)
        self.assertEqual(status.checked, len(self.audit.events(limit=10_000)))

    def test_sequences_actually_reach_every_state(self):
        # Guards the fuzzer itself: if it never reaches deep states the invariants prove little.
        reached: set[State] = set()
        original = Encounter.__setattr__

        def spy(self, name, value):
            if name == "state":
                reached.add(value)
            original(self, name, value)

        Encounter.__setattr__ = spy  # type: ignore[method-assign]
        try:
            for seed in range(25):
                self.run_sequence(seed)
        finally:
            Encounter.__setattr__ = original  # type: ignore[method-assign]
        self.assertEqual(reached, set(State))
