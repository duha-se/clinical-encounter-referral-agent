"""Approval gate. Enforced in Python; the UI only reflects these checks.

Approval requires ALL of:
  * a valid reviewer identifier and an explicit attestation
  * every segment marked reviewed
  * every guardrail warning that requires confirmation, and every critical
    warning, resolved (confirmed / corrected / dismissed with a reason)
  * every mandatory or critical finding in the CURRENT text has a warning (a text
    changed without re-analysis cannot be approved)
  * the transcript passes JSON Schema + runtime validation, including the
    approval-consistency rules in transcript_validation.approval_problems

This is a synthetic-data educational prototype: the reviewer identifier is
NOT authenticated. The approval block records that explicitly.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from guardrails import missing_blocking_segments  # noqa: E402
from transcript_validation import (  # noqa: E402
    TranscriptValidationError,
    content_sha256,
    open_blocking_warnings,
    unverified_speakers,
    validate_transcript,
)

from .session import ReviewError, ReviewSession, check_reviewer  # noqa: E402

ATTESTATION = ("I reviewed every segment against the audio and resolved every warning that requires "
               "confirmation. Synthetic-data educational prototype; not for clinical use.")
AUTHENTICATION = "none (synthetic-data prototype: reviewer identifier is self-declared, not authenticated)"


class ApprovalError(ReviewError):
    def __init__(self, blockers: list[str]):
        self.blockers = blockers
        super().__init__("Approval blocked:\n  - " + "\n  - ".join(blockers))


def approval_blockers(session: ReviewSession, reviewer: str | None) -> list[str]:
    t = session.transcript
    blockers = []
    try:
        check_reviewer(reviewer)
    except ReviewError as exc:
        blockers.append(str(exc))
    if session.is_approved:
        blockers.append("The transcript is already approved.")
    unreviewed = [s["id"] for s in t["segments"] if s["review"]["status"] != "reviewed"]
    if unreviewed:
        blockers.append(f"{len(unreviewed)} segment(s) not reviewed (first: {', '.join(unreviewed[:3])}).")
    if not any(s["text"].strip() for s in t["segments"]):
        blockers.append("No segment contains speech; there is nothing to approve.")
    blocking = open_blocking_warnings(t)
    mandatory = [w for _, w in blocking if w.get("requires_confirmation")]
    critical = [w for _, w in blocking if w.get("severity") == "critical"]
    if mandatory:
        blockers.append(f"{len(mandatory)} warning(s) requiring confirmation are unresolved.")
    if critical:
        blockers.append(f"{len(critical)} critical warning(s) are unresolved.")
    try:
        validate_transcript(t)
    except TranscriptValidationError as exc:
        blockers.append(f"Validation failed: {'; '.join(exc.problems[:3])}")
        return blockers
    speakers = unverified_speakers(t)
    if speakers:
        blockers.append(f"{len(speakers)} segment(s) without a verified speaker (first: {', '.join(speakers[:3])}).")
    stale = missing_blocking_segments(t)
    if stale:
        blockers.append(f"The medical warnings are out of date for {', '.join(stale[:3])}: re-analyze and review again.")
    return blockers


def approve(session: ReviewSession, reviewer: str, *, attestation_confirmed: bool) -> dict:
    """Explicit approval. Raises ApprovalError listing every blocker."""
    blockers = approval_blockers(session, reviewer)
    if not attestation_confirmed:
        blockers.insert(0, "The reviewer must explicitly confirm the attestation.")
    if blockers:
        raise ApprovalError(blockers)
    by = check_reviewer(reviewer)
    candidate = copy.deepcopy(session.transcript)
    at = session.clock()
    candidate["review_status"] = "clinician_approved"
    candidate["approval"] = {"approved_by": by, "approved_at": at, "attestation": ATTESTATION,
                             "authentication": AUTHENTICATION, "checks": {**session.progress(), "content_sha256": content_sha256(candidate)}}
    candidate["review_log"].append({"event": "transcript_approved", "at": at, "by": by})
    validate_transcript(candidate)  # includes approval-consistency rules
    session.transcript = candidate
    return session.to_dict()
