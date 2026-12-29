"""Request bodies. Strict: unknown fields are refused, lengths are capped, the decision is a fixed set.

These models check the *shape* only. Whether a step is allowed is decided by the orchestrator.
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

DecidedBy = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.@-]{1,64}$")]
Text = Annotated[str, Field(min_length=1, max_length=4000)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StartVisit(_Body):
    audio_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    consent: StrictBool
    recorded_by: DecidedBy


class SegmentCorrection(_Body):
    text: Text
    decided_by: DecidedBy


class StatementEdit(_Body):
    text: Text
    decided_by: DecidedBy


class SuggestionReview(_Body):
    decision: Literal["accepted", "rejected"]
    decided_by: DecidedBy


class NoteDecision(_Body):
    decision: Literal["approved", "rejected"]
    decided_by: DecidedBy


class ReferralCreate(_Body):
    service_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
    needs_form17: StrictBool  # required, no default: the doctor must answer Yes or No
    decided_by: DecidedBy


class Complete(_Body):
    decided_by: DecidedBy
