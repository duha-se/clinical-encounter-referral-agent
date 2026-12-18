"""A scripted walk-through of one visit (Person 4): for demos, and as a reference for the real screens.

It drives the real orchestrator with whatever modules are wired (meant for the demo modules, which return a
low-confidence sentence and a pending suggestion on purpose). Three steps are *supposed* to be blocked, to show
the safety checks. The last one shows that the doctor, not the script, chooses the service and answers the Form 17
question: the referral itself is made on the Referral page.
A step that does not behave as expected does not advance, so the screen shows what went wrong.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path

from core.orchestrator import Encounter, Orchestrator, StepResult

DEMO_AUDIO = "demo_visit.wav"
DEMO_CORRECTION = (1, "عندي وجع بالركبة اليسرى من أسبوعين")  # segment id, corrected text
DEMO_SUGGESTION_ID = 2


@dataclass(frozen=True)
class DemoStep:
    id: str
    expect_ok: bool


STEPS = (
    DemoStep("start_without_consent", False),
    DemoStep("start_with_consent", True),
    DemoStep("draft_note", True),
    DemoStep("approve_too_early", False),
    DemoStep("correct_sentence", True),
    DemoStep("redraft_note", True),
    DemoStep("review_suggestion", True),
    DemoStep("approve_note", True),
    DemoStep("issue_referral", False),
)


@dataclass(frozen=True)
class DemoOutcome:
    step: DemoStep
    result: StepResult
    as_expected: bool


def ensure_demo_audio(audio_root: Path) -> None:
    """Create the fixed placeholder file inside the audio root (demo modules never decode it)."""
    path = Path(audio_root) / DEMO_AUDIO
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(b"RIFF")


class DemoRun:
    """One pass through ``STEPS``. Create a new one to start over."""

    def __init__(self, orchestrator: Orchestrator, doctor_id: str) -> None:
        self._orch = orchestrator
        self.doctor_id = doctor_id
        self.encounter_id = "demo_" + secrets.token_hex(4)
        self.encounter: Encounter | None = None
        self.index = 0
        self.skipped: set[str] = set()

    @property
    def finished(self) -> bool:
        return self.index >= len(STEPS)

    @property
    def next_step(self) -> DemoStep | None:
        return None if self.finished else STEPS[self.index]

    def advance(self) -> DemoOutcome:
        if self.finished:
            raise IndexError("the demo is finished")
        step = STEPS[self.index]
        result = getattr(self, "_" + step.id)()
        as_expected = result.ok == step.expect_ok
        if as_expected:
            self.index += 1
            self._skip_review_without_suggestion()
        return DemoOutcome(step, result, as_expected)

    def _skip_review_without_suggestion(self) -> None:
        """A drafter may produce no suggestion; then there is nothing to review."""
        step = self.next_step
        if step is None or step.id != "review_suggestion":
            return
        statements = (st for sec in self.encounter.note["sections"] for st in sec["statements"])
        if not any(st["kind"] == "suggestion" for st in statements):
            self.skipped.add(step.id)
            self.index += 1

    # ---- the steps -------------------------------------------------------
    def _start(self, consent: bool) -> StepResult:
        ensure_demo_audio(self._orch.audio_root)
        result = self._orch.start(self.encounter_id, DEMO_AUDIO, consent=consent, recorded_by=self.doctor_id)
        if result.ok:
            self.encounter = result.encounter
        return result

    def _start_without_consent(self) -> StepResult:
        return self._start(consent=False)

    def _start_with_consent(self) -> StepResult:
        return self._start(consent=True)

    def _draft_note(self) -> StepResult:
        return self._orch.draft_note(self.encounter)

    def _approve_too_early(self) -> StepResult:
        return self._orch.decide_note(self.encounter, "approved", self.doctor_id)

    def _correct_sentence(self) -> StepResult:
        return self._orch.correct_segment(self.encounter, *DEMO_CORRECTION, self.doctor_id)

    def _redraft_note(self) -> StepResult:
        return self._orch.draft_note(self.encounter)

    def _review_suggestion(self) -> StepResult:
        return self._orch.review_suggestion(self.encounter, DEMO_SUGGESTION_ID, "accepted", self.doctor_id)

    def _approve_note(self) -> StepResult:
        return self._orch.decide_note(self.encounter, "approved", self.doctor_id)

    def _issue_referral(self) -> StepResult:
        # No service and no Form 17 answer: the doctor chooses them on the Referral page, so this is blocked on purpose.
        return self._orch.refer(self.encounter, self.doctor_id)
