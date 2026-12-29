"""Adapter: full Rafiq transcript (0.1.0) -> team pipeline transcript (1.0).

Two transcript formats exist in this repository, on purpose:

* ``schemas/transcript.schema.json`` (version ``1.0``) is the team contract that
  ``core/orchestrator.py`` validates. It is small and strict: segment ``id``,
  ``start``, ``end``, ``text``, ``lang``, ``corrected`` and optional ``speaker``
  and ``confidence``. Unknown fields are rejected.
* ``schemas/transcript_review.schema.json`` (version ``0.1.0``) is the full
  transcription format used by the review app: original ASR text, word
  timestamps, Whisper confidence signals, medical guardrail warnings, review
  log and approval.

This module maps the full format onto the team contract without inventing
anything. The mapping is lossy; the fields the contract cannot hold are listed
in ``transcription/INTEGRATION.md``.

=============  ===============================================================
team field     source
=============  ===============================================================
id             numeric part of the stable segment id (``seg_0007`` -> ``7``)
start, end     copied
text           copied. A segment whose text is blank is skipped (the contract
               requires visible text). Over-long text raises; it is never cut.
lang           copied (``ar`` / ``en`` / ``he`` in both formats)
corrected      copied
confidence     ``confidence.mean_word_probability``: the mean of Whisper's word
               probabilities, a decoder score, not a calibrated probability
               that the text is correct. Omitted (never guessed, never 1.0)
               when Whisper reported none, and when the clinician changed the
               text: the score belongs to the words Whisper heard
speaker        the role the clinician verified in the review (doctor, patient
               or unknown; automatic speaker identification only proposes).
               Omitted when no role was verified (older transcripts); the
               orchestrator treats a missing speaker as ``unknown``
=============  ===============================================================

Error messages never contain transcript text (the orchestrator logs only the
exception type, but callers may log messages).
"""
from __future__ import annotations

import math
import re
from typing import Any

from transcript_validation import validate_transcript

TEAM_SCHEMA_VERSION = "1.0"
TEAM_MAX_TEXT = 4000
TEAM_MAX_SEGMENTS = 2000
_TEAM_ENCOUNTER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SEGMENT_ID = re.compile(r"seg_([0-9]{4})")


class ContractError(ValueError):
    """The transcript cannot be expressed in the team contract."""


def segment_number(segment_id: str) -> int:
    """``seg_0007`` -> ``7``. The inverse is ``transcribe.segment_id``."""
    m = _SEGMENT_ID.fullmatch(segment_id) if isinstance(segment_id, str) else None
    if m is None:
        raise ContractError("segment id does not follow the seg_NNNN pattern")
    return int(m.group(1))


def _confidence(seg: dict[str, Any]) -> float | None:
    value = (seg.get("confidence") or {}).get("mean_word_probability")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None


def to_team_transcript(transcript: dict[str, Any], encounter_id: str | None = None) -> dict[str, Any]:
    """Return a NEW dict in the team transcript contract (schema version 1.0).

    ``transcript`` must be a valid full transcript; it is validated first and is
    not modified.
    """
    validate_transcript(transcript)
    eid = transcript["encounter_id"] if encounter_id is None else encounter_id
    if not isinstance(eid, str) or not _TEAM_ENCOUNTER_ID.fullmatch(eid):
        raise ContractError("encounter id is not valid in the team contract")

    segments: list[dict[str, Any]] = []
    for seg in transcript["segments"]:
        text = seg["text"]
        if not text.strip():
            continue
        if len(text) > TEAM_MAX_TEXT:
            raise ContractError("a segment is longer than the team contract allows")
        out: dict[str, Any] = {
            "id": segment_number(seg["id"]),
            "start": float(seg["start"]),
            "end": float(seg["end"]),
            "text": text,
            "lang": seg["lang"],
            "corrected": bool(seg["corrected"]),
        }
        conf = _confidence(seg) if text == seg["original_text"] else None
        if conf is not None:
            out["confidence"] = conf
        sp = seg.get("speaker") or {}
        if sp.get("status") in ("confirmed", "corrected"):  # only a role the clinician verified is passed on
            out["speaker"] = sp["role"]
        segments.append(out)

    if not segments:
        raise ContractError("no speech was recognised in the recording")
    if len(segments) > TEAM_MAX_SEGMENTS:
        raise ContractError("too many segments for the team contract")
    return {"schema_version": TEAM_SCHEMA_VERSION, "encounter_id": eid, "segments": segments}
