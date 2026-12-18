"""The only way a transcript leaves the transcription module: clinician-approved, verified.

``transcribe.transcribe(encounter_id, audio_path)`` (the team entry point called
by ``core.orchestrator.Orchestrator.start``) delegates here. It does NOT run
Whisper. It returns the team-contract transcript (schema 1.0) of the most recent
transcript review that a clinician approved for exactly this encounter and this
audio file. Otherwise it raises, and the orchestrator fails the step with
``module_failed:transcriber``.

Why: the team state machine lets the note drafter run as soon as an encounter
is TRANSCRIBED. If ``start`` could return raw ASR output, an unreviewed
transcript, with unresolved medication, allergy, dosage or negation warnings,
could reach the documentation agent. Whisper runs earlier, in the background
job of the review screen, so the orchestrator call is fast and never hits its
30-second module timeout.

Checks (all of them, every time; nothing is trusted from a previous call):
  * the encounter has a valid, not withdrawn consent record (consent.py);
  * the audio path is ``<encounters>/<encounter_id>/audio_16k.wav`` and the
    encounter id has the module's format;
  * the newest ``reviews/<id>_approved_*.json`` exists and passes
    ``validate_transcript``, which includes the approval gate: every segment
    reviewed, no unresolved mandatory or critical warning, approval block present;
  * ``review_status == clinician_approved`` and the encounter id matches;
  * the SHA-256 of the audio file equals ``audio.sha256`` recorded in the transcript;
  * the approval carries the fingerprint of the content it covers, and every
    mandatory finding in the approved text has a (resolved) warning;
  * the hand-off file written with the approval exists, its checksum matches
    the approved transcript, and it carries the same segments.

Error messages never contain transcript text.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import consent
from encounter import ENCOUNTER_ID_RE, Encounter, EncounterError
from guardrails import missing_blocking_segments
from team_contract import to_team_transcript
from transcript_validation import TranscriptValidationError, validate_transcript

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROCESSED_AUDIO_NAME = "audio_16k.wav"


class TranscriptNotApproved(RuntimeError):
    """No valid clinician-approved transcript exists for this encounter and audio."""


def audio_root() -> Path:
    """Same rule as ``app.py``: ``RAFIQ_AUDIO_ROOT`` or ``data/sample_audio``."""
    return Path(os.environ.get("RAFIQ_AUDIO_ROOT") or PROJECT_ROOT / "data" / "sample_audio")


def encounters_base(root: Path | None = None) -> Path:
    """Encounter folders live inside the orchestrator's audio root (it only accepts audio there)."""
    return (root or audio_root()) / "encounters"


def check_encounters_base(root: Path | None = None) -> Path:
    """The encounters folder, refusing a symbolic link that leads out of the audio root."""
    base = encounters_base(root)
    if not base.resolve().is_relative_to((root or audio_root()).resolve()):
        raise EncounterError("the encounters folder is outside the audio root")
    return base


def audio_ref(encounter: Encounter, root: Path | None = None) -> str:
    """The relative reference passed to ``Orchestrator.start``."""
    return encounter.processed_audio.resolve().relative_to((root or audio_root()).resolve()).as_posix()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def latest_approved(encounter: Encounter) -> tuple[Path, Path] | None:
    """(approved transcript, documentation hand-off) of the newest approval, or None."""
    reviews = encounter.reviews
    if not reviews.is_dir():
        return None
    approved = sorted(reviews.glob(f"{encounter.id}_approved_*.json"))
    if not approved:
        return None
    path = approved[-1]
    stamp = path.name[len(f"{encounter.id}_approved_"):]
    return path, reviews / f"{encounter.id}_documentation_input_{stamp}"


def load_approved(encounter_id: str, audio_path: str | Path) -> dict:
    """Return the verified, clinician-approved full transcript (schema 0.1.0)."""
    if not isinstance(encounter_id, str) or not ENCOUNTER_ID_RE.match(encounter_id):
        raise TranscriptNotApproved("encounter was not created by the transcription screen")
    audio = Path(audio_path).resolve()
    if audio.name != PROCESSED_AUDIO_NAME or audio.parent.name != encounter_id:
        raise TranscriptNotApproved("audio does not belong to this encounter")
    try:
        encounter = Encounter.open(encounter_id, base=audio.parent.parent)
    except EncounterError as exc:
        raise TranscriptNotApproved("unknown encounter") from exc
    try:
        record = consent.require(encounter)
    except consent.ConsentError as exc:
        raise TranscriptNotApproved(f"no valid consent for this encounter ({exc.code})") from exc
    found = latest_approved(encounter)
    if found is None:
        raise TranscriptNotApproved("the transcript has not been approved by a clinician")
    approved_path, handoff_path = found
    try:
        transcript = json.loads(approved_path.read_text(encoding="utf-8"))
        validate_transcript(transcript)
    except (OSError, ValueError, TranscriptValidationError) as exc:
        raise TranscriptNotApproved("the approved transcript is invalid") from exc
    if transcript.get("review_status") != "clinician_approved" or transcript["encounter_id"] != encounter_id:
        raise TranscriptNotApproved("the transcript is not approved for this encounter")
    if "content_sha256" not in (transcript["approval"].get("checks") or {}):  # its value is checked by the validation
        raise TranscriptNotApproved("the approval is not bound to its content")
    if missing_blocking_segments(transcript):
        raise TranscriptNotApproved("the approved text has medical content that was never reviewed")
    original = encounter.original_audio()
    if original is None or original.is_symlink() or record["recording_sha256"] != _sha256(original):
        raise TranscriptNotApproved("the original recording is not the one the consent covers")
    if transcript["audio"]["sha256"] != _sha256(audio):
        raise TranscriptNotApproved("the audio changed after the transcript was approved")
    try:
        handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TranscriptNotApproved("the hand-off record is missing") from exc
    if handoff.get("source_transcript", {}).get("sha256") != _sha256(approved_path):
        raise TranscriptNotApproved("the approved transcript changed after approval")
    covered = [(s.get("id"), s.get("text")) for s in handoff.get("segments", [])]
    if covered != [(s["id"], s["text"]) for s in transcript["segments"] if s["text"].strip()]:
        raise TranscriptNotApproved("the hand-off record does not match the approved transcript")
    return transcript


def approved_contract(encounter_id: str, audio_path: str | Path) -> dict:
    """Team-contract (1.0) view of the verified, approved transcript."""
    return to_team_transcript(load_approved(encounter_id, audio_path), encounter_id)
