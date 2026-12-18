"""Strict schema validation and cross-document consistency checks.

Design notes:
* Schemas are loaded from a fixed directory by whitelisted name only, so a
  caller can never influence which file is read (no path traversal).
* Issue messages never echo input values. Transcripts and notes contain patient
  data, and these messages end up in logs and the audit trail.
* JSON Schema covers structure; code covers rules a schema cannot express
  (unique ids, time ordering, cross-document references). Semantic checks run
  only after the structural check passed, so they can rely on the shapes.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Mapping

from jsonschema import Draft202012Validator, SchemaError

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "schemas"
_SCHEMA_FILES: Mapping[str, str] = {
    "transcript": "transcript.schema.json",
    "note": "note.schema.json",
    "referral": "referral.schema.json",
}
MAX_ISSUES = 50
_MAX_DEPTH = 32
_MAX_NODES = 200_000


@dataclass(frozen=True)
class ValidationIssue:
    """One problem found in a document; ``path`` is a JSON pointer."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


class SchemaValidationError(ValueError):
    """Raised by the ``ensure_*`` helpers; carries every collected issue."""

    def __init__(self, issues: list[ValidationIssue]):
        self.issues = tuple(issues)
        head = "; ".join(str(i) for i in self.issues[:3])
        more = f" (+{len(self.issues) - 3} more)" if len(self.issues) > 3 else ""
        super().__init__(f"{len(self.issues)} validation issue(s): {head}{more}")


class SchemaLoadError(RuntimeError):
    """A bundled schema file is missing or malformed (a deployment bug)."""


def _json_problem(data: Any) -> str | None:
    """Describe why ``data`` is not plain, finite, bounded JSON (else None)."""
    nodes = 0
    stack: list[tuple[Any, int]] = [(data, 0)]
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > _MAX_NODES:
            return "document too large"
        if depth > _MAX_DEPTH:
            return "document nested too deeply"
        if value is None or isinstance(value, (str, bool, int)):
            continue
        if isinstance(value, float):
            if not math.isfinite(value):
                return "non-finite number"
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
        elif isinstance(value, dict):
            if not all(isinstance(key, str) for key in value):
                return "non-string object key"
            stack.extend((item, depth + 1) for item in value.values())
        else:
            return f"unsupported type {type(value).__name__}"
    return None


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    filename = _SCHEMA_FILES.get(name)
    if filename is None:
        raise ValueError("unknown schema name")
    try:
        schema = json.loads((SCHEMA_DIR / filename).read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, ValueError, SchemaError) as exc:
        raise SchemaLoadError(f"cannot load schema {name!r}") from exc
    return Draft202012Validator(schema)


def _pointer(path: Any) -> str:
    return "/" + "/".join(str(part) for part in path)


def _describe(error: Any) -> str:
    """Build a message from the schema side only, never from the input value."""
    if error.validator in ("required", "additionalProperties"):
        return str(error.message)  # names a property, never a value
    expected = json.dumps(error.validator_value, ensure_ascii=False)
    return f"violates '{error.validator}' (expected {expected[:80]})"


# --------------------------------------------------------------------------
# Semantic rules (run only on structurally valid documents)
# --------------------------------------------------------------------------
def _transcript_rules(doc: Mapping[str, Any]) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    seen: set[int] = set()
    for i, seg in enumerate(doc["segments"]):
        if seg["id"] in seen:
            issues.append(ValidationIssue(f"/segments/{i}/id", "duplicate segment id"))
        seen.add(seg["id"])
        if seg["end"] < seg["start"]:
            issues.append(ValidationIssue(f"/segments/{i}/end", "end precedes start"))
    return issues


def _note_rules(doc: Mapping[str, Any]) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    seen: set[int] = set()
    for si, section in enumerate(doc["sections"]):
        for ti, statement in enumerate(section["statements"]):
            if statement["id"] in seen:
                issues.append(ValidationIssue(f"/sections/{si}/statements/{ti}/id", "duplicate statement id"))
            seen.add(statement["id"])
    approval = doc.get("approval")
    if approval is not None:
        try:
            stamp = re.sub(r"\.[0-9]+(?=Z$)", "", approval["decided_at"])
            datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            issues.append(ValidationIssue("/approval/decided_at", "not a valid calendar timestamp"))
    return issues


def _referral_rules(doc: Mapping[str, Any]) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    seen: set[str] = set()
    for i, entry in enumerate(doc["service"]["codes"]):
        if entry["authority"] in seen:
            issues.append(ValidationIssue(f"/service/codes/{i}/authority", "duplicate authority"))
        seen.add(entry["authority"])
    return issues


_SEMANTIC: Mapping[str, Callable[[Mapping[str, Any]], list[ValidationIssue]]] = {
    "transcript": _transcript_rules,
    "note": _note_rules,
    "referral": _referral_rules,
}


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
def validate(name: str, data: Any) -> list[ValidationIssue]:
    """Return all issues for ``data`` against schema ``name`` (empty = valid).

    Bad *data* never raises; only an unknown schema ``name`` raises ValueError.
    """
    validator = _validator(name)
    problem = _json_problem(data)
    if problem:
        return [ValidationIssue("/", problem)]
    issues = sorted(
        (ValidationIssue(_pointer(e.absolute_path), _describe(e)) for e in validator.iter_errors(data)),
        key=lambda issue: (issue.path, issue.message),
    )
    if issues:
        return issues[:MAX_ISSUES]
    return _SEMANTIC[name](data)


def ensure_valid(name: str, data: Any) -> Any:
    """Return ``data`` unchanged if valid, else raise SchemaValidationError."""
    issues = validate(name, data)
    if issues:
        raise SchemaValidationError(issues)
    return data


def check_consistency(
    transcript: Any, note: Any = None, referral: Any = None
) -> list[ValidationIssue]:
    """Validate each document, then check rules that span documents.

    * every document shares the transcript's ``encounter_id``;
    * every ``source_ids`` entry in the note exists in the transcript.
    """
    documents = [("transcript", transcript), ("note", note), ("referral", referral)]
    present = [(label, doc) for label, doc in documents if doc is not None]
    issues: list[ValidationIssue] = []
    for label, doc in present:
        issues.extend(ValidationIssue(f"{label}:{i.path}", i.message) for i in validate(label, doc))
    if issues:
        return issues[:MAX_ISSUES]

    for label, doc in present[1:]:
        if doc["encounter_id"] != transcript["encounter_id"]:
            issues.append(ValidationIssue(f"{label}:/encounter_id", "does not match transcript"))
    if note is not None:
        known = {seg["id"] for seg in transcript["segments"]}
        for si, section in enumerate(note["sections"]):
            for ti, statement in enumerate(section["statements"]):
                if not set(statement["source_ids"]) <= known:
                    issues.append(
                        ValidationIssue(f"note:/sections/{si}/statements/{ti}/source_ids", "references unknown segment")
                    )
    return issues


def ensure_consistent(transcript: Any, note: Any = None, referral: Any = None) -> None:
    """Raise SchemaValidationError unless all given documents are valid and consistent."""
    issues = check_consistency(transcript, note, referral)
    if issues:
        raise SchemaValidationError(issues)
