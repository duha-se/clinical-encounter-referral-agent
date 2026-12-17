"""Export of reviewed / approved transcripts (never overwrites anything).

* export_review()    any status -> <encounter>_review_<status>_<stamp>.json
* export_approved()  approved only -> <encounter>_approved_<stamp>.json
                      + <encounter>_documentation_input_<stamp>.json

The documentation input is a PROVISIONAL hand-off contract for the Medical
Documentation Agent (pending team agreement). It keeps the shared segment
fields (id, start, end, text, lang, corrected) and a source reference for every
segment, so generated notes can cite the transcript and the audio interval.

`confirmed_findings` lists the flagged WORDING a clinician confirmed. Confirming it
says "this is what was said", not "this interpretation is right": the polarity, the
statement type and the links between terms come from automatic rules. They are exported
only under `inferred`, marked `clinically_verified: false`.
Files are written into a separate `reviews/` folder; the original transcript,
the transcript with warnings and the audio are never written to.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from encounter import ENCOUNTER_ID_RE  # noqa: E402
from transcript_validation import PROJECT_ROOT, validate_transcript  # noqa: E402

from .session import ReviewError, ReviewSession  # noqa: E402

HANDOFF_CONTRACT_VERSION = "0.2.0-provisional"
SHARED_SEGMENT_FIELDS = ("id", "start", "end", "text", "lang", "corrected")


def default_output_dir(session: ReviewSession) -> Path:
    if session.source_path:
        return session.source_path.parent / "reviews"
    return PROJECT_ROOT / "data" / "transcripts" / session.transcript["encounter_id"] / "reviews"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + secrets.token_hex(3)


def _protected(session: ReviewSession) -> set[Path]:
    paths = set()
    if session.source_path:
        paths |= {session.source_path, session.source_path.parent / "transcript.json",
                  session.source_path.parent / "transcript_with_warnings.json"}
    return {p.resolve() for p in paths}


def _in_encounter_folder(path: Path) -> bool:
    """<...>/sample_audio/encounters/<encounter id>/...: where the team app stores its encounters."""
    parts = path.parts
    rest = parts[len(parts) - parts[::-1].index("sample_audio"):]
    return len(rest) > 2 and rest[0] == "encounters" and bool(ENCOUNTER_ID_RE.match(rest[1]))


def _write(path: Path, data: dict, protected: set[Path]) -> Path:
    path = path.resolve()
    if path in protected:
        raise ReviewError(f"Refusing to write over a source transcript: {path}")
    if "sample_audio" in path.parts and not _in_encounter_folder(path):
        raise ReviewError("Refusing to write into the audio/benchmark folder.")
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite existing file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return p.name  # outside the project: do not write local folder names into shared files


def export_review(session: ReviewSession, out_dir: str | Path | None = None) -> Path:
    t = session.to_dict()
    validate_transcript(t)
    out = Path(out_dir) if out_dir else default_output_dir(session)
    name = f"{t['encounter_id']}_review_{t['review_status']}_{_stamp()}.json"
    return _write(out / name, t, _protected(session))


def _inferred_meaning(w: dict) -> dict:
    """The guardrails' reading of a flagged phrase, labelled as what it is: an unverified inference."""
    d = w.get("details", {})
    assessed = d.get("polarity") in ("affirmed", "negated", "uncertain")
    return {"polarity": d["polarity"] if assessed else "not_assessed",
            "statement_type": d.get("statement_type"),
            "negation_cue": d.get("negation_cue"), "uncertainty_cue": d.get("uncertainty_cue"),
            "scope_note": d.get("scope_note"), "related_segment_ids": d.get("related_segment_ids") or [],
            "method": "rule_based", "clinically_verified": False}


def build_documentation_input(t: dict, transcript_file: str, transcript_sha256: str) -> dict:
    if t["review_status"] != "clinician_approved":
        raise ReviewError("Only an approved transcript can be handed to the Documentation Agent.")
    findings = []
    for s in t["segments"]:
        for w in s["warnings"]:
            if w.get("source") == "guardrails" and w.get("review_status") in ("confirmed", "corrected"):
                d = w.get("details", {})
                findings.append({
                    "warning_id": w["id"], "type": w["type"], "status": w["review_status"],
                    "category": d.get("category") or (d.get("term") or {}).get("category"),
                    "term_id": (d.get("term") or d.get("allergen") or {}).get("term_id"),
                    "confirmed": "wording_only", "inferred": _inferred_meaning(w),
                    "flagged_text": w["text"], "segment_id": s["id"], "current_segment_text": s["text"],
                    "original_segment_text": s["original_text"], "audio_start": s["start"], "audio_end": s["end"],
                    # The flagged words may have been replaced by an accepted suggestion.
                    "flagged_text_in_current_text": w["text"] in s["text"],
                    "resolution": w.get("resolution", {}).get("action")})
    return {
        "contract_version": HANDOFF_CONTRACT_VERSION,
        "contract_status": "provisional - pending agreement with the Documentation Agent owner",
        "data_classification": t.get("data_classification"),
        "encounter_id": t["encounter_id"],
        "language": t["language"]["code"],
        "source_transcript": {"file": transcript_file, "sha256": transcript_sha256},
        "approval": {k: t["approval"][k] for k in ("approved_by", "approved_at", "authentication")},
        "segments": [{**{k: s[k] for k in SHARED_SEGMENT_FIELDS},
                      "source_ref": {"transcript_file": transcript_file, "segment_id": s["id"],
                                     "audio_file": t["audio"]["file"], "audio_sha256": t["audio"]["sha256"],
                                     "audio_start": s["start"], "audio_end": s["end"],
                                     **({"whisper": s["source"]["whisper"]} if "source" in s else {})}}
                     for s in t["segments"] if s["text"].strip()],
        "segments_marked_not_speech": [s["id"] for s in t["segments"] if not s["text"].strip()],
        "confirmed_findings": findings,
        "provenance": {"asr_model": t["asr"]["model"], "asr_device": t["asr"]["device_used"],
                       "guardrails_version": (t.get("guardrails") or {}).get("version"),
                       "lexicon_version": (t.get("guardrails") or {}).get("lexicon_version")},
        "note": ("Use segments[].text (clinician-reviewed). original ASR text stays in the source transcript. "
                 "confirmed_findings confirm wording only: never take confirmed_findings[].inferred as a clinical fact; "
                 "read the cited segment."),
    }


def export_approved(session: ReviewSession, out_dir: str | Path | None = None) -> tuple[Path, Path]:
    t = session.to_dict()
    if t["review_status"] != "clinician_approved":
        raise ReviewError("The transcript is not approved yet.")
    validate_transcript(t)
    out = Path(out_dir) if out_dir else default_output_dir(session)
    stamp = _stamp()
    protected = _protected(session)
    transcript_path = _write(out / f"{t['encounter_id']}_approved_{stamp}.json", t, protected)
    sha = hashlib.sha256(transcript_path.read_bytes()).hexdigest()
    handoff = build_documentation_input(t, _rel(transcript_path), sha)
    handoff_path = _write(out / f"{t['encounter_id']}_documentation_input_{stamp}.json", handoff, protected)
    return transcript_path, handoff_path
