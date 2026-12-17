"""Re-derive a symptom from its source before a draft may display it."""

from .claims import ClinicianOrder, KneePain
from .recognizers import recognize_clinician_order, recognize_knee_pain


def verifies_symptom(claim: KneePain, sources: dict[int, dict]) -> bool:
    segment = sources.get(claim.segment_id)
    if (
        segment is None
        or segment["id"] != claim.segment_id
        or segment.get("speaker") != "patient"
        or segment["lang"] != "ar"
    ):
        return False
    # Re-read the whole source, not just the submitted span: an isolated
    # substring could exclude a prior negation or a following qualification.
    expected = recognize_knee_pain(segment["text"], segment["id"])
    return expected is not None and claim == expected


def verifies_order(claim: ClinicianOrder, sources: dict[int, dict]) -> bool:
    segment = sources.get(claim.segment_id)
    if (
        segment is None
        or segment["id"] != claim.segment_id
        or segment.get("speaker") != "doctor"
        or segment["lang"] != "ar"
    ):
        return False
    expected = recognize_clinician_order(segment["text"], segment["id"])
    return expected is not None and claim == expected
