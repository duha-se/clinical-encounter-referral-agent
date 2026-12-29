"""One error shape for every failure: ``{"error": <code>, "reasons": [<code>, ...]}``.

Codes only. Nothing from the transcript, the note or a request body is ever put into an error, because it may be
patient data.
"""
from __future__ import annotations

from typing import Sequence

_BAD_REQUEST = frozenset({"consent_required", "invalid_decided_by", "invalid_audio_ref", "invalid_decision"})
_NOT_FOUND = frozenset({"unknown_segment", "unknown_statement"})


class ApiError(Exception):
    def __init__(self, status: int, error: str, reasons: Sequence[str] = ()):
        super().__init__(error)
        self.status, self.error, self.reasons = status, error, tuple(reasons)


def status_for(reasons: Sequence[str]) -> int:
    """HTTP status for a refused step, from the orchestrator's first reason code.

    409 the encounter is in the wrong state; 400 the request itself is invalid; 404 unknown segment or statement;
    502 a module failed or timed out; 422 a guardrail blocked the step or a module refused on purpose.
    """
    first = reasons[0] if reasons else ""
    if first.startswith("invalid_state:"):
        return 409
    if first in _BAD_REQUEST:
        return 400
    if first in _NOT_FOUND:
        return 404
    if first.startswith("module_failed:"):
        return 502
    return 422


def step_rejected(reasons: Sequence[str]) -> ApiError:
    reasons = tuple(reasons) or ("step_rejected",)
    return ApiError(status_for(reasons), "step_rejected", reasons)
