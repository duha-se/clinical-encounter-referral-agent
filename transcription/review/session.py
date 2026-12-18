"""Review state and clinician corrections (framework-independent).

A ReviewSession owns a private deep copy of one transcript. Every mutating
action requires a reviewer identifier, is recorded in the append-only
`review_log`, and keeps original_text, asr.raw_text, word timestamps and
segment IDs untouched.

Rules enforced here (not in the UI):
  * medical suggestions are applied only by an explicit accept_suggestion()
  * editing or resetting a segment invalidates its segment review and re-runs the
    medical guardrails on the CURRENT text (guardrails.refresh_after_edit):
    new findings are added as open, findings that are no longer true leave the
    active warnings (a full copy stays in review_log, event warning_superseded),
    and a resolution survives only when the clause it is about did not change.
    Adjacent segments whose findings depended on the edited one are updated too
  * an edit never resolves a warning, and a failed edit changes nothing
  * a segment cannot be marked reviewed while it has unresolved mandatory or
    critical warnings
  * dismissing a warning requires a written reason (no silent dismissal)
  * an approved transcript is read-only
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from rapidfuzz.distance import Levenshtein

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from guardrails import missing_blocking_segments, norm, refresh_after_edit, warning_summary  # noqa: E402
from transcript_validation import open_blocking_warnings, validate_transcript  # noqa: E402

GUARDRAILS = "guardrails"
REVIEWER_ID_RE = re.compile(r"^[A-Za-z0-9_.@-]{2,64}$")
NON_SPEECH_NOTE = "not speech"
_TRAILING_PUNCT = re.compile(r"^(.*?)([\s.,،؛;:!?؟]*)$", re.S)


class ReviewError(ValueError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def check_reviewer(reviewer: str | None) -> str:
    r = (reviewer or "").strip()
    if not REVIEWER_ID_RE.match(r):
        raise ReviewError("A reviewer identifier is required (2-64 characters: letters, digits, _ . @ -).")
    return r


def is_blocking(w: dict) -> bool:
    return w.get("source") == GUARDRAILS and (w.get("requires_confirmation") or w.get("severity") == "critical")


class ReviewSession:
    def __init__(self, transcript: dict, *, source_path: str | Path | None = None,
                 clock: Callable[[], str] = utc_now):
        validate_transcript(transcript)
        self.transcript = copy.deepcopy(transcript)
        self.source_path = Path(source_path).resolve() if source_path else None
        self.source_sha256 = (hashlib.sha256(self.source_path.read_bytes()).hexdigest()
                              if self.source_path else None)
        self.clock = clock
        self.last_changes: dict[str, int] = {}  # counts of the last edit, for the team audit log
        self._superseded: dict[tuple[str, str], dict] = {}
        for s in self.transcript["segments"]:
            s.setdefault("review", {"status": "unreviewed", "reviewed_by": None, "reviewed_at": None})
        self.transcript.setdefault("review_log", [])

    @classmethod
    def from_file(cls, path: str | Path, **kw) -> "ReviewSession":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")), source_path=path, **kw)

    # ------------------------------------------------------------------ access
    @property
    def segments(self) -> list[dict]:
        return self.transcript["segments"]

    @property
    def is_approved(self) -> bool:
        return self.transcript["review_status"] == "clinician_approved"

    def segment(self, segment_id: str) -> dict:
        for s in self.segments:
            if s["id"] == segment_id:
                return s
        raise ReviewError(f"Unknown segment id: {segment_id}")

    def warning(self, segment_id: str, warning_id: str) -> dict:
        for w in self.segment(segment_id)["warnings"]:
            if w.get("id") == warning_id:
                if w.get("source") != GUARDRAILS:
                    raise ReviewError("Only guardrail warnings can be resolved")
                return w
        raise ReviewError(f"Unknown warning {warning_id} in {segment_id}")

    def guardrail_warnings(self, segment_id: str | None = None) -> list[tuple[dict, dict]]:
        segs = [self.segment(segment_id)] if segment_id else self.segments
        return [(s, w) for s in segs for w in s["warnings"] if w.get("source") == GUARDRAILS]

    def to_dict(self) -> dict:
        return copy.deepcopy(self.transcript)

    # ---------------------------------------------------------------- internals
    def _log(self, event: str, by: str, segment_id: str | None = None, warning_id: str | None = None,
             **details) -> None:
        entry = {"event": event, "at": self.clock(), "by": by}
        if segment_id:
            entry["segment_id"] = segment_id
        if warning_id:
            entry["warning_id"] = warning_id
        if details:
            entry["details"] = details
        self.transcript["review_log"].append(entry)

    def _begin(self, reviewer: str | None) -> str:
        if self.is_approved:
            raise ReviewError("This transcript is approved and read-only.")
        by = check_reviewer(reviewer)
        if self.transcript["review_status"] == "pending_review":
            self.transcript["review_status"] = "in_review"
            self._log("review_started", by)
        return by

    def _unreview(self, seg: dict, by: str, reason: str) -> bool:
        if seg["review"]["status"] != "reviewed":
            return False
        seg["review"] = {"status": "unreviewed", "reviewed_by": None, "reviewed_at": None}
        self._log("segment_review_invalidated", by, seg["id"], reason=reason)
        return True

    def _reopen(self, segment_id: str, w: dict, by: str, reason: str) -> tuple[str, dict | None]:
        """Open a resolved warning again; returns the decision that was withdrawn."""
        previous, resolution = w.get("review_status", "open"), w.pop("resolution", None)
        if previous != "open":
            w["review_status"] = "open"
            self._log("warning_resolution_invalidated", by, segment_id, w["id"], previous_status=previous,
                      previous_resolution=resolution, reason=reason)
        return previous, resolution

    def _refresh(self, seg: dict, before: dict, by: str, reason: str, keep_ids: frozenset = frozenset()) -> None:
        """Re-run the guardrails after `seg` changed and record every consequence."""
        changes = refresh_after_edit(self.transcript, self.segments.index(seg), before, keep_ids=keep_ids)
        self._unreview(seg, by, reason)
        for sid, w in changes.reopened:
            self._reopen(sid, w, by, reason)
        for sid, w in changes.superseded:
            previous, resolution = self._reopen(sid, w, by, reason)
            self._superseded[(sid, w["id"])] = w
            self._log("warning_superseded", by, sid, w["id"], reason=reason, previous_status=previous,
                      previous_resolution=resolution, warning=copy.deepcopy(w))
        for sid, w in changes.added:
            self._log("warning_added", by, sid, w["id"], type=w["type"], severity=w["severity"], text=w["text"],
                      requires_confirmation=w["requires_confirmation"])
        changed = changes.added + changes.superseded + changes.reopened
        neighbours = {sid for sid, w in changed if sid != seg["id"] and is_blocking(w)}
        reopened_segments = sum([self._unreview(self.segment(sid), by, f"{reason} ({seg['id']})")
                                 for sid in sorted(neighbours)])
        if "guardrails" in self.transcript:
            self.transcript["guardrails"]["summary"] = warning_summary(self.transcript)
        self.last_changes = {"warnings_added": len(changes.added), "warnings_superseded": len(changes.superseded),
                             "warnings_reopened": len(changes.reopened), "other_segments_reopened": reopened_segments}

    @contextmanager
    def _atomic(self) -> Iterator[None]:
        """All or nothing: if any part of an edit fails, the transcript is exactly as it was before."""
        snapshot, superseded = copy.deepcopy(self.transcript), dict(self._superseded)
        try:
            yield
            validate_transcript(self.transcript)
        except Exception as exc:
            self.transcript, self._superseded = snapshot, superseded
            if isinstance(exc, ReviewError):
                raise
            raise ReviewError(f"The change was not saved ({type(exc).__name__}).") from exc

    def _set_text(self, seg: dict, new_text: str, by: str, method: str, note: str) -> None:
        if new_text == seg["original_text"]:
            seg["text"], seg["corrected"] = seg["original_text"], False
            seg.pop("correction", None)
        else:
            seg["text"], seg["corrected"] = new_text, True
            seg["correction"] = {"edited_by": by, "edited_at": self.clock(), "method": method}
            if note:
                seg["correction"]["note"] = note

    def _resolve(self, w: dict, status: str, action: str, by: str, note: str = "", **extra) -> None:
        if w.get("review_status", "open") != "open":
            raise ReviewError("Warning is already resolved. Edit or reset the segment to re-open it.")
        w["review_status"] = status
        w["resolution"] = {"action": action, "by": by, "at": self.clock(), **extra}
        if note:
            w["resolution"]["note"] = note

    # ------------------------------------------------------------- corrections
    def edit_segment(self, segment_id: str, new_text: str, reviewer: str, note: str = "") -> dict:
        seg = self.segment(segment_id)
        text = " ".join((new_text or "").split())
        if not text:
            raise ReviewError("Segment text cannot be empty. Use reset to restore the original.")
        if text == seg["text"]:
            return seg
        with self._atomic():
            by = self._begin(reviewer)
            before = copy.deepcopy(seg)
            self._set_text(seg, text, by, "manual", note)
            self._refresh(seg, before, by, "segment text edited")
            self._log("segment_edited", by, segment_id, before=before["text"], after=seg["text"])
        return seg

    def reset_segment(self, segment_id: str, reviewer: str) -> dict:
        seg = self.segment(segment_id)
        if seg["text"] == seg["original_text"] and not seg["corrected"]:
            return seg
        with self._atomic():
            by = self._begin(reviewer)
            before = copy.deepcopy(seg)
            self._set_text(seg, seg["original_text"], by, "manual", "")
            self._refresh(seg, before, by, "segment reset to original")
            self._log("segment_reset", by, segment_id, before=before["text"])
        return seg

    def mark_non_speech(self, segment_id: str, reviewer: str) -> dict:
        """The clinician heard no speech here: the invented text is left out of `text` (and so of the hand-off).
        Only for segments flagged as possible non-speech; original_text keeps what Whisper wrote."""
        seg = self.segment(segment_id)
        if not any(w["type"] == "possible_hallucination" for w in seg["warnings"]):
            raise ReviewError("Only a segment without a detected voice can be marked as not speech.")
        if seg["text"] == "":
            return seg
        with self._atomic():
            by = self._begin(reviewer)
            before = copy.deepcopy(seg)
            self._set_text(seg, "", by, "manual", NON_SPEECH_NOTE)
            self._refresh(seg, before, by, "segment marked as not speech")
            self._log("segment_marked_non_speech", by, segment_id, before=before["text"])
        return seg

    def refresh_guardrails(self, reviewer: str) -> list[str]:
        """Analyze segments whose text was changed outside this session (or before the guardrails
        followed edits). Returns the ids of the segments that were out of date; they need a new review."""
        if self.is_approved:
            raise ReviewError("This transcript is approved and read-only.")
        stale = missing_blocking_segments(self.transcript)
        if stale:
            with self._atomic():
                by = self._begin(reviewer)
                for sid in stale:
                    seg = self.segment(sid)
                    self._unreview(seg, by, "medical warnings were out of date")
                    self._refresh(seg, copy.deepcopy(seg), by, "medical warnings were out of date")
        return stale

    def mark_segment_reviewed(self, segment_id: str, reviewer: str, note: str = "") -> dict:
        seg = self.segment(segment_id)
        blocking = [w for w in seg["warnings"] if is_blocking(w) and w.get("review_status", "open") == "open"]
        if blocking:
            raise ReviewError(f"{len(blocking)} warning(s) in {segment_id} must be resolved before the "
                              "segment can be marked reviewed.")
        by = self._begin(reviewer)
        seg["review"] = {"status": "reviewed", "reviewed_by": by, "reviewed_at": self.clock()}
        # "Verified as heard" and "corrected" are different facts; neither changes `corrected`.
        self._log("segment_reviewed", by, segment_id,
                  text_status="corrected" if seg["corrected"] else "confirmed_as_transcribed",
                  **({"note": note} if note else {}))
        return seg

    # ------------------------------------------------------------- speakers
    SPEAKER_ROLES = ("doctor", "patient", "unknown")

    def _speakers(self) -> dict:
        sp = self.transcript.get("speakers")
        if sp is None:
            raise ReviewError("This transcript has no speaker data.")
        return sp

    @staticmethod
    def _verify(sp: dict, role: str, by: str, at: str, how: str) -> None:
        sp["role"] = role
        sp["status"] = "confirmed" if role == sp["proposed_role"] and role != "unknown" else "corrected"
        sp.update(verified_by=by, verified_at=at, verified_how=how)

    def set_speaker_role(self, cluster_id: str, role: str, reviewer: str) -> int:
        """The clinician decides who a detected voice is. Applies to that voice's units that were attributed with
        confidence (status `proposed`) and have no individual decision; flagged units are never changed here."""
        if role not in self.SPEAKER_ROLES:
            raise ReviewError("Unknown speaker role.")
        speakers = self._speakers()
        cluster = next((c for c in speakers["clusters"] if c["id"] == cluster_id), None)
        if cluster is None:
            raise ReviewError("Unknown speaker.")
        by = self._begin(reviewer)
        at = self.clock()
        cluster["role"] = role
        cluster["role_status"] = "confirmed" if role == cluster["proposed_role"] and role != "unknown" else "corrected"
        changed = 0
        for seg in self.segments:
            sp = seg.get("speaker") or {}
            if sp.get("cluster") == cluster_id and (sp.get("status") == "proposed" or sp.get("verified_how") == "speaker"):
                self._verify(sp, role, by, at, "speaker")
                changed += 1
        self._log("speaker_role_set", by, cluster=cluster_id, role=role, segments=changed,
                  proposed=cluster["proposed_role"])
        return changed

    def set_segment_speaker(self, segment_id: str, role: str, reviewer: str) -> dict:
        """The clinician decides who said one unit (required for mixed, uncertain, overlapping or extra-speaker units)."""
        if role not in self.SPEAKER_ROLES:
            raise ReviewError("Unknown speaker role.")
        self._speakers()
        seg = self.segment(segment_id)
        if not seg["text"].strip():
            raise ReviewError("This segment contains no speech.")
        by = self._begin(reviewer)
        sp = seg["speaker"]
        before = sp["status"]
        self._verify(sp, role, by, self.clock(), "segment")
        self._log("segment_speaker_set", by, segment_id, role=role, status_before=before, proposed=sp["proposed_role"])
        return seg

    def speaker_progress(self) -> dict:
        if "speakers" not in self.transcript:
            return {"enabled": False, "unverified": 0, "flagged": 0}
        spoken = [s for s in self.segments if s["text"].strip()]
        unverified = [s for s in spoken if s["speaker"]["status"] not in ("confirmed", "corrected")]
        return {"enabled": True, "total": len(spoken), "unverified": len(unverified),
                "flagged": sum(1 for s in unverified if s["speaker"]["status"] != "proposed")}

    def confirm_warning(self, segment_id: str, warning_id: str, reviewer: str, note: str = "") -> dict:
        w = self.warning(segment_id, warning_id)
        by = self._begin(reviewer)
        self._resolve(w, "confirmed", "confirmed", by, note)
        self._log("warning_confirmed", by, segment_id, warning_id)
        return w

    def reject_suggestion(self, segment_id: str, warning_id: str, reviewer: str, note: str = "") -> dict:
        w = self.warning(segment_id, warning_id)
        if not w.get("suggestions"):
            raise ReviewError("This warning has no suggestion to reject.")
        by = self._begin(reviewer)
        self._resolve(w, "confirmed", "rejected_suggestion", by, note, suggestion=None)
        self._log("suggestion_rejected", by, segment_id, warning_id)
        return w

    def resolve_corrected_manually(self, segment_id: str, warning_id: str, reviewer: str, note: str = "") -> dict:
        seg = self.segment(segment_id)
        try:
            w = self.warning(segment_id, warning_id)
        except ReviewError:  # the edit already removed it: the decision is still recorded in the log
            w = self._superseded.get((segment_id, warning_id))
            if w is None:
                raise
        if not seg["corrected"]:
            raise ReviewError("Edit the segment text first; it still equals the original transcription.")
        by = self._begin(reviewer)
        self._resolve(w, "corrected", "corrected_manually", by, note)
        self._log("warning_corrected_manually", by, segment_id, warning_id)
        return w

    def dismiss_warning(self, segment_id: str, warning_id: str, reviewer: str, reason: str) -> dict:
        w = self.warning(segment_id, warning_id)
        reason = (reason or "").strip()
        if len(reason) < 3:
            raise ReviewError("A written reason is required to dismiss a warning.")
        by = self._begin(reviewer)
        self._resolve(w, "dismissed", "dismissed", by, reason)
        self._log("warning_dismissed", by, segment_id, warning_id, severity=w["severity"], reason=reason)
        return w

    # ---------------------------------------------------------- suggestions
    def suggestion_replacement(self, segment_id: str, warning_id: str, index: int) -> tuple[str, str]:
        """(text that would be replaced, replacement) -- a preview, nothing is changed."""
        seg, w = self.segment(segment_id), self.warning(segment_id, warning_id)
        sugg = (w.get("suggestions") or [])
        if not 0 <= index < len(sugg):
            raise ReviewError("No such suggestion.")
        target = self._target_span(seg, w, sugg[index]["text"])
        core, tail = _TRAILING_PUNCT.match(target).groups()
        replacement = sugg[index]["text"]
        if core.startswith("ال") and not replacement.startswith("ال") and " " not in replacement:
            replacement = "ال" + replacement
        return target, replacement + tail

    @staticmethod
    def _target_span(seg: dict, w: dict, suggestion: str) -> str:
        edited = w.get("details", {}).get("token_basis") == "edited_text"
        words = ([seg["words"][i]["text"] for i in w.get("word_indices", [])] if seg["words"] and not edited
                 else w["text"].split())
        if not words:
            raise ReviewError("The warning has no word span to replace.")
        if w["type"] == "medical_term_near_miss":
            return " ".join(words)  # the whole flagged span is the misrecognized term
        # Other warnings (e.g. allergy "حساسية من X") also cover context words:
        # the suggested term replaces the best-matching SUFFIX of the span.
        target_norm = norm(suggestion).replace(" ", "")
        best, best_score = None, -1.0
        for i in range(len(words)):
            for j in (len(words),):
                cand = " ".join(words[i:j])
                n = norm(cand).replace(" ", "")
                forms = {n, n[2:] if n.startswith("ال") else n}
                score = max(Levenshtein.normalized_similarity(f, target_norm) for f in forms)
                if score > best_score:
                    best, best_score = cand, score
        return best

    def accept_suggestion(self, segment_id: str, warning_id: str, index: int, reviewer: str,
                          note: str = "") -> dict:
        seg, w = self.segment(segment_id), self.warning(segment_id, warning_id)
        if w.get("review_status", "open") != "open":
            raise ReviewError("Warning is already resolved. Edit or reset the segment to re-open it.")
        target, replacement = self.suggestion_replacement(segment_id, warning_id, index)
        if seg["text"].count(target) != 1:
            raise ReviewError(f"Cannot locate '{target}' exactly once in the current segment text; "
                              "edit the segment manually instead.")
        with self._atomic():
            by = self._begin(reviewer)
            before = copy.deepcopy(seg)
            self._set_text(seg, seg["text"].replace(target, replacement, 1), by, "accepted_suggestion", note)
            # Only the accepted warning is resolved. The new term is analyzed like any other text.
            self._refresh(seg, before, by, "suggestion accepted (segment text changed)", frozenset({warning_id}))
            self._resolve(w, "corrected", "accepted_suggestion", by, note,
                          suggestion=w["suggestions"][index], replaced_text=target)
            self._log("suggestion_accepted", by, segment_id, warning_id, before=before["text"], after=seg["text"],
                      term_id=w["suggestions"][index]["term_id"])
        return seg

    # --------------------------------------------------------------- progress
    def progress(self) -> dict:
        segs = self.segments
        reviewed = sum(s["review"]["status"] == "reviewed" for s in segs)
        guard = [w for _, w in self.guardrail_warnings()]
        mandatory = [w for w in guard if is_blocking(w)]
        resolved_mandatory = sum(w.get("review_status", "open") != "open" for w in mandatory)
        critical_open = sum(w["severity"] == "critical" and w.get("review_status", "open") == "open" for w in guard)
        total_units = len(segs) + len(mandatory)
        return {
            "total_segments": len(segs),
            "reviewed_segments": reviewed,
            "remaining_segments": len(segs) - reviewed,
            "corrected_segments": sum(s["corrected"] for s in segs),
            "total_warnings": sum(len(s["warnings"]) for s in segs),
            "guardrail_warnings": len(guard),
            "unresolved_critical": critical_open,
            "mandatory_confirmations": len(mandatory),
            "remaining_confirmations": len(open_blocking_warnings(self.transcript)),
            "percent": round(100 * (reviewed + resolved_mandatory) / total_units) if total_units else 100,
            "review_status": self.transcript["review_status"],
        }
