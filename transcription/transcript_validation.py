"""Validation of Rafiq transcript.json documents (JSON Schema + runtime checks).

Kept free of torch/whisper imports so that downstream steps (guardrails,
review, export) can validate transcripts without loading the ASR stack.
transcribe.py re-exports these names for backward compatibility.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from jsonschema import Draft202012Validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "schemas" / "transcript_review.schema.json"

# Runtime-check tolerances (seconds).
TS_EPS = 0.01                 # rounding noise
AUDIO_END_TOLERANCE = 0.05    # timestamps may not exceed the audio by more
WORD_OUTSIDE_ERROR = 1.0      # word this far outside its segment = corrupt


class TranscriptValidationError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Transcript validation failed:\n  - " + "\n  - ".join(problems))


_VALIDATOR: Draft202012Validator | None = None


def schema_validator() -> Draft202012Validator:
    global _VALIDATOR
    if _VALIDATOR is None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        _VALIDATOR = Draft202012Validator(schema)
    return _VALIDATOR


def _warning_problems(t: dict, s: dict, duration: float, seen_ids: set[str]) -> list[str]:
    problems = []
    n_words = len(s["words"])
    for k, w in enumerate(s["warnings"]):
        where = f"{s['id']} warning {k}"
        wid = w.get("id")
        if wid is not None:
            if wid in seen_ids:
                problems.append(f"{where}: duplicate warning id {wid}")
            seen_ids.add(wid)
        if n_words and any(i >= n_words for i in w.get("word_indices", [])):
            problems.append(f"{where}: word index out of range (segment has {n_words} words)")
        if "start" in w and "end" in w:
            if w["end"] < w["start"] - TS_EPS:
                problems.append(f"{where}: end < start")
            if w["end"] > duration + AUDIO_END_TOLERANCE:
                problems.append(f"{where}: beyond audio duration")
    return problems


def runtime_problems(t: dict) -> list[str]:
    """Checks JSON Schema cannot express: ordering, boundaries, uniqueness."""
    problems = []
    try:
        datetime.fromisoformat(t["created_at"])
    except (ValueError, TypeError):
        problems.append(f"created_at is not ISO-8601: {t.get('created_at')!r}")

    duration = t["audio"]["duration_seconds"]
    segs = t["segments"]
    ids = [s["id"] for s in segs]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        problems.append(f"duplicate segment ids: {dupes}")

    prev = None
    warning_ids: set[str] = set()
    for s in segs:
        sid = s["id"]
        if s["end"] < s["start"] - TS_EPS:
            problems.append(f"{sid}: end {s['end']} < start {s['start']}")
        if s["end"] > duration + AUDIO_END_TOLERANCE:
            problems.append(f"{sid}: end {s['end']} beyond audio duration {duration}")
        if prev is not None:
            if s["start"] < prev["start"]:
                problems.append(f"{sid}: segments not in time order (after {prev['id']})")
            elif s["start"] < prev["end"] - TS_EPS:
                problems.append(f"{sid}: overlaps {prev['id']} ({s['start']} < {prev['end']})")
        prev = s

        for i, w in enumerate(s["words"]):
            if w["end"] < w["start"] - TS_EPS:
                problems.append(f"{sid} word {i}: end < start")
            if w["end"] > duration + AUDIO_END_TOLERANCE:
                problems.append(f"{sid} word {i}: beyond audio duration")
            if (w["start"] < s["start"] - WORD_OUTSIDE_ERROR
                    or w["end"] > s["end"] + WORD_OUTSIDE_ERROR):
                problems.append(f"{sid} word {i}: more than {WORD_OUTSIDE_ERROR}s outside its segment")
        starts = [w["start"] for w in s["words"]]
        if starts != sorted(starts):
            problems.append(f"{sid}: words not in time order")

        if not s["corrected"] and s["text"] != s["original_text"]:
            problems.append(f"{sid}: text differs from original_text but corrected=false")
        if s["lang"] != t["language"]["code"] and s.get("lang_source") != "clinician":
            problems.append(f"{sid}: lang '{s['lang']}' differs from recording language "
                            f"'{t['language']['code']}' without a clinician source")
        problems += _warning_problems(t, s, duration, warning_ids)
        if s["corrected"] and "correction" not in s:
            problems.append(f"{sid}: corrected=true without correction metadata")
    problems += segmentation_problems(t)
    problems += approval_problems(t)
    return problems


def segmentation_problems(t: dict) -> list[str]:
    """The review units must contain every Whisper word exactly once, in order, with unchanged text."""
    block, segs = t.get("segmentation"), t["segments"]
    if block is None:
        return ["segment source without a segmentation block"] if any("source" in s for s in segs) else []
    squash = lambda parts: "".join("".join(p.split()) for p in parts)  # noqa: E731
    problems, whisper = [], block["whisper_segments"]
    if squash(w["text"] for w in whisper) != squash([t["asr"]["raw_text"]]):
        problems.append("segmentation: the Whisper segments do not match asr.raw_text")
    if squash(s["original_text"] for s in segs) != squash(w["text"] for w in whisper):
        problems.append("segmentation: recognized text was lost, added or reordered")
    used = []
    for s in segs:
        count = 0
        for part in s.get("source", {}).get("whisper", []):
            first, last = part.get("first_word"), part.get("last_word")
            if (first is None) != (last is None) or (first is not None and last < first):
                problems.append(f"{s['id']}: invalid source word range")
                continue
            used += [(part["segment"], None)] if first is None else [(part["segment"], k) for k in range(first, last + 1)]
            count += 0 if first is None else last - first + 1
        if count != len(s["words"]):
            problems.append(f"{s['id']}: source does not match its words")
    expected = [(i, k) for i, w in enumerate(whisper) for k in (range(w["word_count"]) if w["word_count"] else (None,))]
    if used != expected:
        problems.append("segmentation: source references do not cover the Whisper output exactly once")
    return problems


def open_blocking_warnings(t: dict) -> list[tuple[str, dict]]:
    """Guardrail warnings that still block approval (mandatory or critical, unresolved)."""
    return [(s["id"], w) for s in t["segments"] for w in s["warnings"]
            if w.get("source") == "guardrails" and w.get("review_status", "open") == "open"
            and (w.get("requires_confirmation") or w.get("severity") == "critical")]


def content_sha256(t: dict) -> str:
    """Fingerprint of what an approval covers: the segments' identity, time, text and language."""
    # The verified speaker role is part of what is approved (only where the unit has a `speaker` block, so
    # transcripts approved before speaker identification keep their fingerprint).
    content = [t["encounter_id"], t["audio"]["sha256"],
               [[s[k] for k in ("id", "start", "end", "text", "lang", "corrected")]
                + ([s["speaker"]["role"]] if "speaker" in s else []) for s in t["segments"]]]
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def approval_problems(t: dict) -> list[str]:
    """An approved transcript must satisfy the approval gate (defence in depth:
    a document cannot be marked approved by editing JSON alone)."""
    if t.get("review_status") != "clinician_approved":
        return []
    problems = []
    if "approval" not in t:
        problems.append("clinician_approved without an approval block")
    approved = (t.get("approval", {}).get("checks") or {}).get("content_sha256")
    if approved is not None and approved != content_sha256(t):
        problems.append("the content differs from what the clinician approved")
    unreviewed = [s["id"] for s in t["segments"] if s.get("review", {}).get("status") != "reviewed"]
    if unreviewed:
        problems.append(f"clinician_approved with unreviewed segments: {unreviewed[:5]}")
    blocking = open_blocking_warnings(t)
    if blocking:
        problems.append(f"clinician_approved with {len(blocking)} unresolved mandatory/critical warnings")
    unverified = unverified_speakers(t)
    if unverified:
        problems.append(f"clinician_approved with unverified speakers: {unverified[:5]}")
    return problems


def unverified_speakers(t: dict) -> list[str]:
    """Spoken units whose speaker the clinician has not verified (only for transcripts with speaker data)."""
    if "speakers" not in t:
        return []
    return [s["id"] for s in t["segments"] if s["text"].strip()
            and (s.get("speaker") or {}).get("status") not in ("confirmed", "corrected")]


def validate_transcript(t: dict) -> None:
    """Raise TranscriptValidationError listing every schema and runtime problem."""
    schema_errors = [f"schema: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
                     for e in sorted(schema_validator().iter_errors(t), key=lambda e: list(e.absolute_path))]
    if schema_errors:  # runtime checks assume a schema-valid structure
        raise TranscriptValidationError(schema_errors)
    problems = runtime_problems(t)
    if problems:
        raise TranscriptValidationError(problems)
