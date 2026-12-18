"""Local patient-consent record of one encounter (Person 1; educational prototype, synthetic data only).

What it is: the clinician's own statement that the (simulated) patient agreed to the notice shown on the
screen. It is NOT a signature, NOT a verified patient identity and NOT legally sufficient medical consent.
The record says so (`attestation`).

Where: `<encounter>/consent.json`, next to the recording it covers. Status:
  granted     recording, upload, transcription, review, approval and hand-off are possible
  superseded  the recording was discarded, or the source changed, before transcription
  withdrawn   the patient withdrew: nothing may be processed, approved or handed off any more
granted -> superseded | withdrawn. There is no way back: a new confirmation belongs to a new encounter.

Bound to: one encounter, one browser session (a hash of its random key), one source, and the SHA-256 of the
first recording that is ingested. So a consent can not be reused for another encounter, session or recording.

Enforced by require() in: review_flow (staging, start, every review action, approval, hand-off),
recorder.ingest, pipeline.run_pipeline (before and after Whisper), handoff.load_approved,
transcribe.transcribe_file (audio inside an encounter) and the Gradio backup.

Nothing is deleted on withdrawal: how long recordings are kept is a decision for the team.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path

from encounter import ENCOUNTER_ID_RE, Encounter, utc_now

FILE_NAME = "consent.json"
RECORD_VERSION = "1.0"
NOTICE_VERSION = "2026-12-16"      # change it whenever the wording of `review.consent.*` changes
NOTICE_LANGUAGES = ("ar", "he", "en")
SOURCES = ("microphone", "upload", "demo")
GRANTED, SUPERSEDED, WITHDRAWN = "granted", "superseded", "withdrawn"
RECORDER_RE = re.compile(r"[A-Za-z0-9_.@-]{2,64}")
ATTESTATION = {"type": "clinician_recorded", "patient_identity_verified": False, "patient_signature": False,
               "scope": "simulated patient, educational prototype; not a legally sufficient medical consent"}
_LOCK = threading.RLock()          # a withdrawal must never be overwritten by a running job


class ConsentError(RuntimeError):
    """`code`: consent_required | consent_withdrawn | consent_mismatch | recording_changed"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def session_hash(session_key: str) -> str:
    return hashlib.sha256(session_key.encode("utf-8")).hexdigest()


def path_of(encounter: Encounter) -> Path:
    return encounter.root / FILE_NAME


def _write(encounter: Encounter, record: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=encounter.root, prefix=".consent.", suffix=".tmp")  # created with mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path_of(encounter))
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read(encounter: Encounter) -> dict | None:
    """The stored record, or None. An unreadable or foreign record counts as no consent."""
    path = path_of(encounter)
    if path.is_symlink() or not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("encounter_id") != encounter.id:
        return None
    return record


def grant(encounter: Encounter, *, recorded_by: str, source: str, language: str, session_key: str) -> dict:
    """Record the clinician's confirmation for a NEW encounter. Never replaces an existing record."""
    if not isinstance(recorded_by, str) or not RECORDER_RE.fullmatch(recorded_by):
        raise ValueError("invalid recorder label")
    if source not in SOURCES or language not in NOTICE_LANGUAGES or not session_key:
        raise ValueError("invalid consent input")
    with _LOCK:
        if path_of(encounter).exists() or path_of(encounter).is_symlink() or encounter.original_audio() is not None:
            raise ConsentError("consent_mismatch")
        now = utc_now()
        record = {"record_version": RECORD_VERSION, "encounter_id": encounter.id, "status": GRANTED,
                  "confirmed_at": now, "recorded_by": recorded_by, "notice_version": NOTICE_VERSION,
                  "notice_language": language, "recording_source": source, "recording_sha256": None,
                  "session_sha256": session_hash(session_key), "attestation": dict(ATTESTATION),
                  "ended_at": None, "ended_by": None, "end_reason": None,
                  "history": [{"status": GRANTED, "at": now, "by": recorded_by}]}
        _write(encounter, record)
        return record


def require(encounter: Encounter | None, *, source: str | None = None, session_key: str | None = None) -> dict:
    """The valid record, or ConsentError. Call it again at every step: consent can end at any time."""
    record = read(encounter) if encounter is not None else None
    if record is None:
        raise ConsentError("consent_required")
    if record.get("status") == WITHDRAWN:
        raise ConsentError("consent_withdrawn")
    if record.get("status") != GRANTED or record.get("notice_version") != NOTICE_VERSION:
        raise ConsentError("consent_required")
    if source is not None and record.get("recording_source") != source:
        raise ConsentError("consent_mismatch")
    if session_key is not None and record.get("session_sha256") != session_hash(session_key):
        raise ConsentError("consent_mismatch")
    return record


def bind_recording(encounter: Encounter, sha256: str) -> None:
    """Tie the consent to the first recording; any other recording is refused."""
    with _LOCK:
        record = require(encounter)
        if record.get("recording_sha256") not in (None, sha256):
            raise ConsentError("recording_changed")
        if record["recording_sha256"] is None:
            record["recording_sha256"] = sha256
            _write(encounter, record)


def end(encounter: Encounter, status: str, *, by: str, reason: str) -> bool:
    """Supersede or withdraw. Returns False when there is nothing left to end. Withdrawal also ends a superseded
    consent; nothing ends a withdrawn one."""
    if status not in (SUPERSEDED, WITHDRAWN):
        raise ValueError("invalid consent status")
    with _LOCK:
        record = read(encounter)
        if record is None or record.get("status") == WITHDRAWN or record.get("status") == status:
            return False
        now = utc_now()
        record.update(status=status, ended_at=now, ended_by=by, end_reason=reason)
        record.setdefault("history", []).append({"status": status, "at": now, "by": by, "reason": reason})
        _write(encounter, record)
        return True


def audit_details(record: dict) -> dict:
    """Codes only, for the team audit log: no transcript, no file name, no patient data."""
    return {"notice_version": record["notice_version"], "notice_language": record["notice_language"],
            "source": record["recording_source"], "attestation": record["attestation"]["type"],
            "patient_identity_verified": False}


def start_arguments(encounter: Encounter, *, session_key: str | None = None) -> dict:
    """Arguments for `Orchestrator.start(..., consent=True, recorded_by=...)` (team contract v1.1).

    `consent` is True only because a valid record exists right now (granted, current notice, not withdrawn, and of
    this session when `session_key` is given); otherwise ConsentError is raised and nothing may be started.
    `recorded_by` is the clinician who confirmed that consent, re-checked against the label format."""
    record = require(encounter, session_key=session_key)
    recorded_by = record.get("recorded_by")
    if not isinstance(recorded_by, str) or not RECORDER_RE.fullmatch(recorded_by):
        raise ConsentError("consent_required")
    return {"consent": True, "recorded_by": recorded_by}


def require_for_audio(path: str | Path) -> None:
    """Audio stored inside an encounter needs that encounter's consent, whichever function opens it."""
    folder = Path(path).resolve().parent
    if ENCOUNTER_ID_RE.match(folder.name):
        require(Encounter(folder.name, folder))
