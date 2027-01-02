"""Internal evidence for claims; no new fields in the shared note schema."""

from dataclasses import dataclass
from typing import Literal

Duration = Literal["two_days", "two_weeks", "month"]
Side = Literal["left", "right"]


@dataclass(frozen=True)
class KneePain:
    """A first-person report, tied to a complete clause and original offsets.
    side is set only when the clause itself names exactly one side."""

    segment_id: int
    start: int
    end: int  # exclusive
    duration: Duration | None
    side: Side | None = None


@dataclass(frozen=True)
class AllergyReport:
    """A first-person medication allergy reported by the patient, not clinically verified."""

    segment_id: int
    start: int
    end: int  # exclusive
    allergens: tuple[str, ...]  # exact substrings of the original segment text
    reaction: str | None = None  # the patient's own sentence about a reaction to one of them
    reaction_segment_id: int | None = None  # set only when that sentence is the next segment


ImagingExam = Literal["knee_mri", "knee_xray"]


@dataclass(frozen=True)
class ClinicianOrder:
    """An explicitly requested exam and its original, exclusive source span."""

    segment_id: int
    start: int
    end: int
    exam: ImagingExam
