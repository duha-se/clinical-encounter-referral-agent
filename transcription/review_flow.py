"""Transcript review workflow behind ``ui/review_screen.py`` (no Streamlit imports; unit-tested).

One :class:`ReviewWorkspace` per browser session (the screen keeps it in
``st.session_state``). The medical and review rules are reused unchanged from
``review/`` (ReviewSession, approve, export) and ``pipeline.run_pipeline``.
This module adds what the team architecture needs:

* encounter folders inside the orchestrator's audio root (``handoff.encounters_base``),
  because ``Orchestrator.start`` only accepts audio there;
* the patient's consent (consent.py): confirm_consent() creates the encounter, and nothing is
  staged, started, decided, approved or handed off without a valid record of this encounter
  and this browser session. It is re-read from disk every time, never taken from the screen;
* the Whisper pipeline in a background job (``jobs.JOBS``), started once per encounter;
* every clinician decision recorded in the team audit log (``core.audit_log``),
  attributed to the doctor label (``ctx.doctor_id``), with ids, codes and hashes only.
  A decision whose audit write fails is rolled back (fail closed, as in the orchestrator);
* the hand-off: only after explicit approval does it call
  ``Orchestrator.start(encounter_id, audio_ref)``, which reaches this module's
  ``transcribe()`` and the verification in ``handoff.py``.

Transcript-review approval here is NOT the medical-note approval, which stays
with ``Orchestrator.decide_note``.

Methods return a :class:`Feedback` (a level and a message code) instead of raising, so the
screen can show a localized message (``review.msg.<code>``) and never an English exception text.
"""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import shutil
import tempfile
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import consent
from asr_engine import (DEFAULT_DOWNLOAD_ROOT, SUPPORTED_DEVICES, SUPPORTED_LANGUAGES, SUPPORTED_MODELS,
                        WhisperEngine, checkpoint_path)
from encounter import Encounter, EncounterError
from handoff import audio_ref, check_encounters_base
from jobs import DONE, FAILED, JOBS, Busy, DuplicateJob, Job, JobRegistry
from pipeline import STAGES, PipelineError, PipelineSettings, run_pipeline
from review import ApprovalError, ReviewError, ReviewSession, approve, export_approved, export_review
from review.session import REVIEWER_ID_RE, is_blocking
from team_contract import segment_number
from transcript_validation import open_blocking_warnings

LANGUAGE_CHOICES = ("auto", *SUPPORTED_LANGUAGES)
SOURCE_KINDS = ("microphone", "upload", "demo")
KIND_PRIORITY = ("check", "allergy", "negation", "value", "medication", "term", "unclear")


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Feedback:
    level: str          # success | info | warning | error
    code: str           # review.msg.<code>
    params: dict = field(default_factory=dict)


@dataclass
class ReviewWorkspace:
    phase: str = "new"                       # new | processing | failed | review | handed_off | withdrawn
    settings: PipelineSettings = PipelineSettings()
    encounter: Encounter | None = None
    session: ReviewSession | None = None
    index: int = 0
    view: str = "segment"                    # segment | transcript | summary
    error: tuple[str, str] | None = None     # (stage, code) of a failed transcription
    feedback: Feedback | None = None
    handoff_reasons: tuple[str, ...] = ()
    temp_dir: Path | None = None             # private copy of a recording that was not started yet
    staged_name: str | None = None
    temp_cleanup: Any = field(default=None, repr=False)  # removes temp_dir when the browser session ends
    source_kind: str | None = None
    drafts: dict[str, str] = field(default_factory=dict)  # unsaved editor text per segment id
    session_key: str = field(default_factory=lambda: secrets.token_hex(16), repr=False)  # ties the consent to this session
    notes: tuple[str, ...] = ()              # what the clinician should know about the recording (review.note.<code>)

    def pending_drafts(self) -> dict[str, str]:
        """Unsaved edits that differ from the current segment text (they block approval)."""
        if not self.session:
            return {}
        return {sid: text for sid, text in self.drafts.items()
                if " ".join(str(text).split()) != self.session.segment(sid)["text"]}

    @property
    def staged(self) -> Path | None:
        path = self.temp_dir / "incoming" if self.temp_dir else None
        return path if path is not None and path.is_file() else None

    @property
    def encounter_id(self) -> str | None:
        return self.encounter.id if self.encounter else None

    @property
    def segment(self) -> dict | None:
        if not self.session:
            return None
        return self.session.segments[min(self.index, len(self.session.segments) - 1)]


def model_available(model: str) -> bool:
    return checkpoint_path(model, DEFAULT_DOWNLOAD_ROOT).is_file()


# --------------------------------------------------------------------------- #
# Display helpers (pure)
# --------------------------------------------------------------------------- #
def warning_kind(w: dict) -> str:
    """Plain-language kind of a guardrail warning (title key review.w.<kind>)."""
    d = w.get("details", {})
    cat = d.get("category") or (d.get("term") or {}).get("category")
    typ = w["type"]
    if typ == "medical_term_near_miss":
        return "med_name" if cat == "medication" else "term_error"
    if typ == "allergy":
        return {"negated": "allergy_denied", "uncertain": "allergy_unsure"}.get(d.get("polarity"), "allergy")
    if typ == "critical_value":
        return {"dosage": "dosage", "frequency": "freq"}.get(cat, "value")
    if typ == "negation":
        if d.get("statement_type") == "answer":
            return "answer"
        return "uncertain" if d.get("polarity") == "uncertain" else "negation"
    if typ == "medical_term":
        return {"medication": "med", "condition": "condition"}.get(cat, "generic")
    if typ == "low_confidence":
        return "unclear"
    if typ == "possible_hallucination":
        return {"repeated_text": "repeat", "zero_duration_text": "no_time"}.get(d.get("reason"), "no_voice")
    return "generic"


def highlight_kind(w: dict) -> str | None:
    """Colour class of the words a guardrail warning covers."""
    typ = w["type"]
    cat = (w.get("details", {}).get("term") or {}).get("category") or w.get("details", {}).get("category")
    if typ == "medical_term_near_miss":
        return "check"
    if typ == "allergy":
        return "allergy"
    if typ == "negation":
        return "negation"
    if typ == "critical_value":
        return "value"
    if typ == "medical_term":
        return "medication" if cat == "medication" else "term"
    if typ == "low_confidence":
        return "unclear"
    return None


def marked_tokens(seg: dict) -> list[tuple[str, str | None]]:
    """Words of the CURRENT text with a highlight kind. Word positions come from Whisper's word
    list, so they are used only while the text is unedited and the word counts match; an edited
    segment is shown without marks rather than with marks on the wrong words."""
    tokens = seg["text"].split()
    kinds: list[str | None] = [None] * len(tokens)
    if seg["text"] == seg["original_text"] and len(tokens) == len(seg.get("words") or []):
        for w in seg["warnings"]:
            kind = highlight_kind(w) if w.get("source") == "guardrails" else None
            for i in w.get("word_indices", []):
                if kind and 0 <= i < len(kinds):
                    current = kinds[i]
                    if current is None or KIND_PRIORITY.index(kind) < KIND_PRIORITY.index(current):
                        kinds[i] = kind
    return list(zip(tokens, kinds))


def open_required(seg: dict) -> list[dict]:
    return [w for w in seg["warnings"] if is_blocking(w) and w.get("review_status", "open") == "open"]


def summary(session: ReviewSession) -> dict:
    t = session.transcript
    segs = t["segments"]
    blocking = open_blocking_warnings(t)
    return {
        "total": len(segs),
        "reviewed": sum(s["review"]["status"] == "reviewed" for s in segs),
        "corrected": sum(s["corrected"] for s in segs),
        "open_required": len(blocking),
        "open_critical": sum(w.get("severity") == "critical" for _, w in blocking),
        "resolved": sum(w.get("review_status", "open") != "open" for _, w in session.guardrail_warnings()),
    }


def speaker_needs_decision(seg: dict) -> bool:
    """A unit whose speaker must be chosen one by one (not covered by a decision about a whole voice)."""
    sp = seg.get("speaker")
    return bool(sp) and bool(seg["text"].strip()) and sp["status"] not in ("confirmed", "corrected", "proposed")


def voices_to_decide(session: Any) -> list[dict]:
    """Detected voices that still have automatically attributed units without the clinician's decision."""
    speakers = (session.transcript.get("speakers") or {}) if session else {}
    open_ids = {s["speaker"]["cluster"] for s in session.segments if s.get("speaker") and s["text"].strip()
                and s["speaker"]["status"] == "proposed"} if session else set()
    return [c for c in speakers.get("clusters", []) if c["id"] in open_ids]


def needs_attention(seg: dict) -> bool:
    return seg["review"]["status"] != "reviewed" or bool(open_required(seg)) or speaker_needs_decision(seg)


# --------------------------------------------------------------------------- #
# Workflow
# --------------------------------------------------------------------------- #
class ReviewFlow:
    def __init__(self, audit: Any, orchestrator: Any, *, root: Path | None = None, jobs: JobRegistry = JOBS,
                 engine_factory: Callable[..., WhisperEngine] | None = None) -> None:
        self.audit, self.orchestrator, self.root, self.jobs = audit, orchestrator, root, jobs
        self.engine_factory = engine_factory or (lambda config: WhisperEngine(config))

    # ---------------------------------------------------------------- audit
    def _record(self, ws: ReviewWorkspace, stage: str, event: str, actor: str = "system",
                details: dict | None = None, segment_id: str | None = None) -> None:
        ids = [segment_number(segment_id)] if segment_id else []
        self.audit.record(ws.encounter_id, stage, event, actor=actor, details=details or {}, source_ids=ids)

    # ---------------------------------------------------------------- consent
    def consent_problem(self, ws: ReviewWorkspace, source: str | None = None) -> str | None:
        """None while a valid consent of this encounter and session exists, else the reason code."""
        try:
            consent.require(ws.encounter, source=source, session_key=ws.session_key)
        except consent.ConsentError as exc:
            return exc.code
        return None

    def confirm_consent(self, ws: ReviewWorkspace, kind: str, actor: str, language: str) -> Feedback | None:
        """The clinician confirms the notice for the next recording. Creates the encounter it belongs to."""
        if ws.phase not in ("new", "failed"):
            return Feedback("warning", "finish_current")
        if not REVIEWER_ID_RE.match(actor or ""):
            return Feedback("error", "reviewer_invalid")
        if kind not in SOURCE_KINDS or language not in consent.NOTICE_LANGUAGES:
            return Feedback("error", "action_refused")
        if ws.phase == "new" and self.consent_problem(ws, kind) is None:
            return None  # confirmed already (double click, rerun)
        self.release_consent(ws, actor, "new_confirmation")
        try:
            enc = Encounter.create(check_encounters_base(self.root))
        except EncounterError:
            return Feedback("error", "storage_unsafe")
        record = consent.grant(enc, recorded_by=actor, source=kind, language=language, session_key=ws.session_key)
        try:
            self.audit.record(enc.id, "transcription", "consent_recorded", actor=actor,
                              details=consent.audit_details(record))
        except Exception:  # not logged = not given
            consent.end(enc, consent.SUPERSEDED, by=actor, reason="audit_failed")
            return Feedback("error", "audit_failed")
        ws.encounter, ws.phase, ws.error, ws.session, ws.source_kind = enc, "new", None, None, kind
        return None

    def release_consent(self, ws: ReviewWorkspace, actor: str, reason: str) -> None:
        """The recording was discarded or replaced before transcription: its consent can not be used again."""
        self.discard_temp(ws)
        if ws.phase == "new" and ws.encounter is not None:
            if consent.end(ws.encounter, consent.SUPERSEDED, by=actor or "system", reason=reason):
                self._record(ws, "transcription", "consent_superseded", actor or "system", {"reason": reason})
            ws.encounter = None

    def withdraw_consent(self, ws: ReviewWorkspace, actor: str) -> Feedback:
        """The patient withdraws. Takes effect even if it can not be logged; deletes nothing.
        A Whisper call that is already running can not be stopped: its result is discarded by the pipeline."""
        if ws.encounter is None or not REVIEWER_ID_RE.match(actor or ""):
            return Feedback("error", "reviewer_invalid" if ws.encounter else "action_refused")
        job = self.jobs.get(ws.encounter_id)
        phase = ws.phase
        if not consent.end(ws.encounter, consent.WITHDRAWN, by=actor, reason="patient_withdrew"):
            return Feedback("info", "consent_withdrawn")
        self.discard_temp(ws)
        ws.phase, ws.session, ws.drafts = "withdrawn", None, {}
        try:
            self._record(ws, "transcription", "consent_withdrawn", actor, {
                "phase": phase, "job_running": bool(job and job.status not in (DONE, FAILED)),
                "already_handed_off": phase == "handed_off"})
        except Exception:
            return Feedback("error", "withdrawn_not_logged")
        return Feedback("warning", "consent_withdrawn")

    # ---------------------------------------------------------------- intake
    def update_settings(self, ws: ReviewWorkspace, **changes: str) -> None:
        allowed = {"language": LANGUAGE_CHOICES, "model": SUPPORTED_MODELS, "device": SUPPORTED_DEVICES}
        clean = {k: v for k, v in changes.items() if k in allowed and v in allowed[k]}
        current = {"language": ws.settings.language, "model": ws.settings.model, "device": ws.settings.device,
                   "segmentation": ws.settings.segmentation}
        ws.settings = PipelineSettings(**{**current, **clean})

    def stage_bytes(self, ws: ReviewWorkspace, data: bytes, name: str | None = None) -> Path:
        """Write recorded/uploaded bytes to a private temp file with a generated name.
        The format is detected from the content later (recorder.probe), never from a name.
        Raises ConsentError without a valid consent: nothing is written before it."""
        consent.require(ws.encounter, session_key=ws.session_key)
        self.discard_temp(ws)
        ws.temp_dir, ws.staged_name = Path(tempfile.mkdtemp(prefix="rafiq_audio_")), name
        ws.temp_cleanup = weakref.finalize(ws, shutil.rmtree, ws.temp_dir, True)
        path = ws.temp_dir / "incoming"
        with open(path, "xb") as f:
            f.write(data)
        return path

    def discard_temp(self, ws: ReviewWorkspace) -> None:
        if ws.temp_dir is not None:
            shutil.rmtree(ws.temp_dir, ignore_errors=True)
            if ws.temp_cleanup is not None:
                ws.temp_cleanup.detach()
        ws.temp_dir = ws.staged_name = ws.temp_cleanup = None

    def start(self, ws: ReviewWorkspace, source: Path, *, kind: str, actor: str,
              display_name: str | None = None) -> Feedback | None:
        """Start the background transcription of the consented recording exactly once."""
        fb = self._start(ws, source, kind=kind, actor=actor, display_name=display_name)
        if fb is not None and fb.code.startswith(("consent", "recording")):
            self.discard_temp(ws)  # without consent no copy stays; after other refusals the clinician can retry
        return fb

    def _start(self, ws: ReviewWorkspace, source: Path, *, kind: str, actor: str,
               display_name: str | None) -> Feedback | None:
        if ws.phase == "processing":
            return Feedback("info", "already_processing")
        if ws.phase not in ("new", "failed"):
            return Feedback("warning", "finish_current")
        if kind not in SOURCE_KINDS or not Path(source).is_file():
            return Feedback("error", "no_audio")
        if not REVIEWER_ID_RE.match(actor or ""):
            return Feedback("error", "reviewer_invalid")
        if not model_available(ws.settings.model):
            return Feedback("error", "model_missing", {"model": ws.settings.model})
        problem = self.consent_problem(ws, kind)
        if problem or ws.encounter.original_audio() is not None or self.jobs.get(ws.encounter_id) is not None:
            return Feedback("error", problem or "consent_required")  # one consent = one recording
        enc = ws.encounter
        ws.encounter, ws.session, ws.error, ws.index, ws.view = enc, None, None, 0, "segment"
        ws.source_kind, ws.handoff_reasons = kind, ()
        self._record(ws, "transcription", "transcription_started", actor,
                     {"source": kind, "model": ws.settings.model, "language": ws.settings.language,
                      "device": ws.settings.device, "segmentation": ws.settings.segmentation})
        settings, factory, temp = ws.settings, self.engine_factory, ws.temp_dir

        def work(progress: Callable[[str, dict], None]) -> Any:
            try:
                return run_pipeline(enc, source, source_kind=kind, display_name=display_name, settings=settings,
                                    progress=progress, engine_factory=factory)
            finally:  # also when the browser was closed meanwhile and nobody looks at the result
                if temp is not None:
                    shutil.rmtree(temp, ignore_errors=True)

        if ws.temp_cleanup is not None:
            ws.temp_cleanup.detach()  # from here on the job owns the file, also if the browser is closed
        try:
            self.jobs.submit(enc.id, work)
        except DuplicateJob:
            return Feedback("info", "already_processing")
        except Busy:
            # nothing was stored: the staged file stays (cleaned up again with the workspace) for a retry
            if temp is not None:
                ws.temp_cleanup = weakref.finalize(ws, shutil.rmtree, temp, True)
            self._record(ws, "transcription", "transcription_refused_busy", actor, {"source": kind})
            return Feedback("warning", "busy")
        ws.phase = "processing"
        return None

    def job(self, ws: ReviewWorkspace) -> Job | None:
        return self.jobs.get(ws.encounter_id) if ws.phase == "processing" else None

    def refresh(self, ws: ReviewWorkspace) -> None:
        """Move a finished job into review (or failure). Safe to call on every rerun."""
        job = self.job(ws)
        if job is None or job.status not in (DONE, FAILED):
            return
        self.discard_temp(ws)
        if self.consent_problem(ws) == "consent_withdrawn":
            ws.phase = "withdrawn"
            return
        if job.status == DONE:
            result = job.result
            ws.session = ReviewSession.from_file(result.warnings_path)
            ws.phase, ws.index, ws.view = "review", 0, "segment"
            meta = ws.encounter.read_metadata()
            asr = meta.get("asr", {})
            notes = list(meta.get("audio", {}).get("notes", []))
            if meta.get("speech", {}).get("status") == "uncertain":
                notes.append("little_voice")
            ws.notes = tuple(notes)
            self._record(ws, "transcription", "transcription_completed", details={
                "segments": result.segments, "warnings": result.warnings,
                "open_required": len(open_blocking_warnings(ws.session.transcript)),
                "model": asr.get("model"), "device": asr.get("device"), "language": asr.get("language"),
                "segments_without_voice": meta.get("segments_without_voice", 0), "notes": notes,
                "asr_seconds": result.asr_seconds, "audio_sha256": ws.session.transcript["audio"]["sha256"]})
        else:
            err = job.error
            code = err.code if isinstance(err, PipelineError) else "unexpected_error"
            stage = err.stage if isinstance(err, PipelineError) else (job.stage or "unknown")
            ws.phase, ws.error = "failed", (stage, code)
            self._record(ws, "transcription", "transcription_failed", details={"stage": stage, "code": code})

    # ---------------------------------------------------------------- navigation
    def go(self, ws: ReviewWorkspace, index: int, view: str = "segment") -> None:
        if ws.session:
            ws.index = max(0, min(int(index), len(ws.session.segments) - 1))
            ws.view = view

    def next_attention(self, ws: ReviewWorkspace) -> bool:
        segs = ws.session.segments if ws.session else []
        order = list(range(ws.index + 1, len(segs))) + list(range(0, ws.index + 1))
        for i in order:
            if needs_attention(segs[i]):
                self.go(ws, i)
                return True
        return False

    # ---------------------------------------------------------------- decisions
    def _act(self, ws: ReviewWorkspace, actor: str, event: str, fn: Callable[[], Any],
             details: Callable[[], dict], segment_id: str) -> Feedback | None:
        if ws.session is None or ws.session.is_approved:
            return Feedback("warning", "read_only")
        if (problem := self.consent_problem(ws)):
            return Feedback("error", problem)
        if not REVIEWER_ID_RE.match(actor or ""):
            return Feedback("error", "reviewer_invalid")
        snapshot = copy.deepcopy(ws.session.transcript)
        try:
            fn()
        except ReviewError:
            ws.session.transcript = snapshot
            return Feedback("error", "action_refused")
        try:
            self._record(ws, "review", event, actor, details(), segment_id)
        except Exception:  # the decision does not happen without its audit record
            ws.session.transcript = snapshot
            return Feedback("error", "audit_failed")
        return None

    def save_text(self, ws: ReviewWorkspace, segment_id: str, text: str, actor: str) -> Feedback | None:
        """Store an edit of the wording only. It never marks the segment reviewed (an edit re-opens a reviewed one)."""
        s = ws.session
        seg = s.segment(segment_id)
        new_text = " ".join((text or "").split())
        if not new_text and seg["text"]:  # a segment marked as not speech is empty on purpose
            return Feedback("error", "empty_text")
        if new_text == seg["text"]:
            return None
        return self._act(ws, actor, "transcript_segment_edited",
                         lambda: s.edit_segment(segment_id, new_text, actor),
                         lambda: {"segment_id": segment_id, "corrected": seg["corrected"],
                                  "text_sha256": _sha(seg["text"]),
                                  "reopened": len(open_required(seg)), **s.last_changes}, segment_id)

    def save_and_next(self, ws: ReviewWorkspace, segment_id: str, text: str, verified: bool,
                      actor: str) -> Feedback:
        s = ws.session
        seg = s.segment(segment_id)
        fb = self.save_text(ws, segment_id, text, actor)
        if fb:
            return fb
        if open_required(seg):
            return Feedback("warning", "resolve_warnings", {"n": len(open_required(seg))})
        if not verified:
            return Feedback("warning", "tick_verified")
        if seg["review"]["status"] != "reviewed":
            fb = self._act(ws, actor, "transcript_segment_reviewed",
                           lambda: s.mark_segment_reviewed(segment_id, actor),
                           lambda: {"segment_id": segment_id, "corrected": seg["corrected"]}, segment_id)
            if fb:
                return fb
        if all(x["review"]["status"] == "reviewed" for x in s.segments):
            ws.view = "summary"
            return Feedback("success", "all_reviewed")
        if not self.next_attention(ws):
            ws.view = "summary"
        return Feedback("success", "saved")

    @staticmethod
    def _warning(ws: ReviewWorkspace, segment_id: str, warning_id: str) -> dict | None:
        """The active warning, or None when an edit already removed it (a click on an outdated screen)."""
        try:
            return ws.session.warning(segment_id, warning_id)
        except ReviewError:
            return None

    def _warning_details(self, w: dict, action: str) -> Callable[[], dict]:
        return lambda: {"warning_id": w["id"], "type": w["type"], "severity": w["severity"], "action": action}

    def apply_suggestion(self, ws: ReviewWorkspace, segment_id: str, warning_id: str, actor: str,
                         draft_pending: bool, index: int = 0) -> Feedback | None:
        if draft_pending or segment_id in ws.pending_drafts():
            return Feedback("warning", "save_edit_first")
        s = ws.session
        w = self._warning(ws, segment_id, warning_id)
        if w is None:
            return Feedback("error", "action_refused")
        try:
            target, _ = s.suggestion_replacement(segment_id, warning_id, index)
        except ReviewError:
            return Feedback("error", "suggestion_unavailable")
        if s.segment(segment_id)["text"].count(target) != 1:
            return Feedback("error", "suggestion_unavailable")
        return self._act(ws, actor, "transcript_suggestion_accepted",
                         lambda: s.accept_suggestion(segment_id, warning_id, index, actor),
                         lambda: {**self._warning_details(w, "accepted_suggestion")(), **s.last_changes,
                                  "term_id": w["suggestions"][index].get("term_id")}, segment_id)

    def keep_as_heard(self, ws: ReviewWorkspace, segment_id: str, warning_id: str, actor: str) -> Feedback | None:
        s = ws.session
        w = self._warning(ws, segment_id, warning_id)
        if w is None:
            return Feedback("error", "action_refused")
        if w.get("suggestions"):
            return self._act(ws, actor, "transcript_warning_resolved",
                             lambda: s.reject_suggestion(segment_id, warning_id, actor),
                             self._warning_details(w, "rejected_suggestion"), segment_id)
        return self._act(ws, actor, "transcript_warning_resolved",
                         lambda: s.confirm_warning(segment_id, warning_id, actor),
                         self._warning_details(w, "confirmed"), segment_id)

    # ------------------------------------------------------------- speakers
    def set_speaker_role(self, ws: ReviewWorkspace, cluster_id: str, role: str, actor: str) -> Feedback | None:
        """The clinician says who a detected voice is (applies to its confidently attributed units)."""
        s = ws.session
        if s is None:
            return Feedback("warning", "read_only")
        changed: list[int] = []
        cluster = next((c for c in (s.transcript.get("speakers") or {}).get("clusters", []) if c["id"] == cluster_id), {})
        return self._act(ws, actor, "transcript_speaker_role_set",
                         lambda: changed.append(s.set_speaker_role(cluster_id, role, actor)),
                         lambda: {"cluster": cluster_id, "role": role, "proposed_role": cluster.get("proposed_role"),
                                  "segments": changed[0] if changed else 0}, None)

    def set_segment_speaker(self, ws: ReviewWorkspace, segment_id: str, role: str, actor: str) -> Feedback | None:
        s = ws.session
        if s is None:
            return Feedback("warning", "read_only")
        before = (s.segment(segment_id).get("speaker") or {}).get("status")
        return self._act(ws, actor, "transcript_segment_speaker_set",
                         lambda: s.set_segment_speaker(segment_id, role, actor),
                         lambda: {"segment_id": segment_id, "role": role, "status_before": before}, segment_id)

    def mark_non_speech(self, ws: ReviewWorkspace, segment_id: str, actor: str) -> Feedback | None:
        s = ws.session
        ws.drafts.pop(segment_id, None)
        return self._act(ws, actor, "transcript_segment_not_speech", lambda: s.mark_non_speech(segment_id, actor),
                         lambda: {"segment_id": segment_id, **s.last_changes}, segment_id)

    def mark_corrected(self, ws: ReviewWorkspace, segment_id: str, warning_id: str, actor: str) -> Feedback | None:
        s = ws.session
        if not s.segment(segment_id)["corrected"]:
            return Feedback("warning", "edit_first")
        w = self._warning(ws, segment_id, warning_id)
        if w is None:
            return Feedback("error", "action_refused")
        return self._act(ws, actor, "transcript_warning_resolved",
                         lambda: s.resolve_corrected_manually(segment_id, warning_id, actor),
                         self._warning_details(w, "corrected_manually"), segment_id)

    def dismiss(self, ws: ReviewWorkspace, segment_id: str, warning_id: str, reason: str,
                actor: str) -> Feedback | None:
        reason = (reason or "").strip()
        if len(reason) < 3:
            return Feedback("warning", "reason_required")
        s = ws.session
        w = self._warning(ws, segment_id, warning_id)
        if w is None:
            return Feedback("error", "action_refused")
        return self._act(ws, actor, "transcript_warning_resolved",
                         lambda: s.dismiss_warning(segment_id, warning_id, actor, reason),
                         lambda: {**self._warning_details(w, "dismissed")(), "reason_sha256": _sha(reason)},
                         segment_id)

    def reset_segment(self, ws: ReviewWorkspace, segment_id: str, actor: str) -> Feedback | None:
        s = ws.session
        return self._act(ws, actor, "transcript_segment_reset", lambda: s.reset_segment(segment_id, actor),
                         lambda: {"segment_id": segment_id, **s.last_changes}, segment_id)

    # ---------------------------------------------------------------- approval and hand-off
    def blockers(self, ws: ReviewWorkspace, actor: str, draft_pending: bool,
                 confirm_all: bool = False) -> list[tuple[str, dict]]:
        """Localizable reasons why approval is not possible yet (empty list = ready).

        confirm_all: the approval itself is the clinician's confirmation of every segment (the conversation view), so
        unreviewed segments are not a blocker; open required items and unverified speakers still are.
        """
        out: list[tuple[str, dict]] = []
        if ws.session is None or not any(x["text"].strip() for x in ws.session.segments):
            return [("no_transcript", {})]
        if self.consent_problem(ws):
            out.append(("consent", {}))
        info = summary(ws.session)
        if not REVIEWER_ID_RE.match(actor or ""):
            out.append(("reviewer_invalid", {}))
        if info["reviewed"] < info["total"] and not confirm_all:
            out.append(("unreviewed", {"n": info["total"] - info["reviewed"]}))
        if info["open_required"]:
            out.append(("open_required", {"n": info["open_required"]}))
        speakers = ws.session.speaker_progress()
        if speakers["unverified"]:
            out.append(("speakers_unverified", {"n": speakers["unverified"]}))
        if draft_pending or ws.pending_drafts():
            out.append(("save_edit_first", {}))
        return out

    def approve_and_hand_off(self, ws: ReviewWorkspace, attested: bool, actor: str,
                             draft_pending: bool, confirm_all: bool = False) -> tuple[Feedback, Any]:
        """Explicit clinician approval, export, then Orchestrator.start. Returns (feedback, StepResult|None).

        confirm_all (the React conversation view): the attested approval is also the confirmation of every segment
        not confirmed one by one. It happens only here, in the same snapshot as the approval, after every required
        item and speaker was decided; if anything fails, no segment stays marked. The approval's audit record says how
        many segments were confirmed this way. Nothing records that the audio was played.
        """
        s = ws.session
        if s is None:
            return Feedback("error", "no_transcript"), None
        if (problem := self.consent_problem(ws)):
            return Feedback("error", problem), None
        confirmed_now = 0
        if not s.is_approved:
            if self.blockers(ws, actor, draft_pending, confirm_all):
                return Feedback("warning", "approval_blocked"), None
            if not attested:
                return Feedback("warning", "attest_required"), None
            if not REVIEWER_ID_RE.match(actor or ""):
                return Feedback("error", "reviewer_invalid"), None
            snapshot = copy.deepcopy(s.transcript)
            try:
                if confirm_all:
                    for seg in s.segments:
                        if seg["review"]["status"] != "reviewed":
                            s.mark_segment_reviewed(seg["id"], actor, note="confirmed by the approval of the whole conversation")
                            confirmed_now += 1
                approve(s, actor, attestation_confirmed=True)  # re-checks every rule in Python
            except ReviewError:
                s.transcript = snapshot
                return Feedback("warning", "approval_blocked"), None
            info = summary(s)
            try:
                self._record(ws, "review", "transcript_review_approved", actor, {
                    "segments": info["total"], "corrected": info["corrected"], "resolved_warnings": info["resolved"],
                    "transcript_sha256": _sha_doc(s.transcript),
                    **({"confirmed_by_approval": confirmed_now} if confirm_all else {})})
            except Exception:
                s.transcript = snapshot
                return Feedback("error", "audit_failed"), None
            try:
                export_approved(s, ws.encounter.reviews)
            except Exception as exc:  # not stored = not approved; a half-written pair is refused by handoff.py
                s.transcript = snapshot
                try:
                    self._record(ws, "review", "transcript_review_approval_failed", actor,
                                 {"error": type(exc).__name__})
                except Exception:
                    return Feedback("error", "audit_failed"), None
                return Feedback("error", "export_failed"), None
        return self.hand_off(ws)

    def hand_off(self, ws: ReviewWorkspace) -> tuple[Feedback, Any]:
        # Team contract v1.1: start() needs consent=True and recorded_by. Both come from this encounter's consent
        # record, verified now for this session; without a valid record the orchestrator is never called.
        try:
            args = consent.start_arguments(ws.encounter, session_key=ws.session_key)
        except consent.ConsentError as exc:
            return Feedback("error", exc.code), None
        # Only an approved transcript is handed over (approval covers every segment's verified speaker). The transcriber
        # would refuse it as well; checked here so that the orchestrator is not even called.
        if ws.session is None or not ws.session.is_approved:
            return Feedback("warning", "approval_blocked"), None
        result = self.orchestrator.start(ws.encounter_id, audio_ref(ws.encounter, self.root), **args)
        if result.ok:
            ws.phase, ws.handoff_reasons = "handed_off", ()
            return Feedback("success", "handed_off"), result
        ws.handoff_reasons = tuple(result.reasons)
        return Feedback("error", "handoff_failed"), result

    def discard(self, ws: ReviewWorkspace) -> ReviewWorkspace:
        """New encounter. An unfinished review is saved as a draft file (nothing is deleted)."""
        if ws.phase == "processing":
            return ws  # a running job cannot be abandoned silently
        if ws.session is not None and not ws.session.is_approved and ws.session.transcript["review_status"] != "pending_review":
            export_review(ws.session, ws.encounter.reviews)
            self._record(ws, "review", "transcript_review_saved_as_draft", details=summary(ws.session))
        self.release_consent(ws, "system", "encounter_closed")
        return ReviewWorkspace(settings=ws.settings)


def stage_progress(job: Job) -> tuple[int, int, str]:
    """(completed steps, total steps, current stage) from the job's real progress."""
    stage = job.stage or STAGES[0]
    if stage == "done":
        return len(STAGES), len(STAGES), stage
    step = max(1, min(job.step, len(STAGES)))  # the current step is running, so step - 1 are complete
    return step - 1, len(STAGES), stage


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_doc(doc: dict) -> str:
    return _sha(json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
