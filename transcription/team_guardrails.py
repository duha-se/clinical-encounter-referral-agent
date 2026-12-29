"""Optional orchestrator guardrail (Person 1). NOT registered: needs Person 4's approval.

Register by changing one line in ``app.py`` (see transcription/INTEGRATION.md):

    Orchestrator(..., extra_guardrails=(transcript_review_guardrail,))

and adding ``reason.transcript_review_required`` to the three i18n catalogs.

What it adds, defence in depth on top of ``transcribe()`` (which already refuses
unapproved transcripts): at every orchestrator checkpoint, the encounter's
transcript must still correspond to the clinician-approved review on disk.
* every segment id exists in the approved review, with the same timestamps;
* a segment that is NOT marked ``corrected`` has exactly the approved text.
  A doctor's later correction through ``Orchestrator.correct_segment`` sets
  ``corrected = true`` and is allowed (it is audited by the orchestrator).
Violations carry codes and ids only, never transcript text. Any error inside
counts as a block (the orchestrator fails closed on guardrail exceptions).
"""
from __future__ import annotations

from typing import Any

from encounter import Encounter, EncounterError
from handoff import PROCESSED_AUDIO_NAME, TranscriptNotApproved, encounters_base, load_approved
from team_contract import segment_number

GUARDRAIL = "transcript_review_required"


def _violation(reason: str) -> Any:
    from core.orchestrator import Violation  # imported lazily: transcription/ does not depend on core/
    return Violation(GUARDRAIL, reason)


def transcript_review_guardrail(ctx: Any) -> list[Any]:
    transcript = ctx.transcript
    try:
        enc = Encounter.open(ctx.encounter_id, base=encounters_base())
        approved = load_approved(ctx.encounter_id, enc.root / PROCESSED_AUDIO_NAME)
    except (EncounterError, TranscriptNotApproved):
        return [_violation("no clinician-approved transcript review for this encounter")]
    reviewed = {segment_number(s["id"]): s for s in approved["segments"]}
    problems = []
    for seg in transcript["segments"]:
        ref = reviewed.get(seg["id"])
        if ref is None or (seg["start"], seg["end"]) != (ref["start"], ref["end"]):
            problems.append(seg["id"])
        elif not seg["corrected"] and seg["text"] != ref["text"]:
            problems.append(seg["id"])
    if problems:
        return [_violation(f"segments {problems[:20]} differ from the approved transcript review")]
    return []

