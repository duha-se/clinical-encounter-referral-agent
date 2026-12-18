"""Pipeline orchestrator: models propose, code decides.

Transcriber, note drafter and referral service are untrusted callables. Their
output is deep-copied, schema-validated and run through deterministic
guardrails before it can change an encounter. Only this module sets approval
state; a module can never approve its own output.

Behaviour contract:
* A blocked or failed step changes nothing and returns ``StepResult(ok=False)``.
* Every step is audited *before* state changes. If the audit write fails the
  exception propagates and the encounter is left untouched (fail closed).
* Audit details hold ids, counts, codes and hashes, never patient text.
* A visit starts only with the patient's consent (``start(..., consent=True)``); the consent is audited.
* Decisions (``correct_segment``, ``edit_statement``, ``review_suggestion``, ``decide_note``,
  ``complete_without_referral``) take a ``decided_by`` label (letters, digits and ``._@-``) that is recorded
  in the audit log. It identifies who clicked; it does not authenticate, because the project has no accounts.
* Every diagnosis or treatment suggestion must be accepted or rejected by the doctor before the note can be approved.
* Every module call runs in a worker thread with a timeout. A timed-out call is abandoned (Python
  cannot kill a thread), is not retried, and keeps its slot until it really returns; once all
  slots are taken further calls fail fast with ``ModuleBusy``.
* Persistence of :class:`Encounter` objects belongs to the app layer.
"""
from __future__ import annotations

import copy
import functools
import math
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from core import validate_schemas as vs
from core.audit_log import ENCOUNTER_ID_RE, AuditLog, fingerprint

AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".m4a", ".ogg", ".webm", ".flac"})
_DECIDER_RE = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
_MAX_AUDIO_REF = 512

CP_AFTER_TRANSCRIBE = "after_transcribe"
CP_AFTER_DRAFT = "after_draft"
CP_BEFORE_APPROVAL = "before_approval"
CP_AFTER_REJECTION = "after_rejection"
CP_BEFORE_REFERRAL = "before_referral"
CP_AFTER_REFERRAL = "after_referral"
CP_AFTER_EDIT = "after_edit"
_REQUIRED_DOCS = {
    CP_AFTER_TRANSCRIBE: (),
    CP_AFTER_DRAFT: ("note",),
    CP_BEFORE_APPROVAL: ("note",),
    CP_AFTER_REJECTION: ("note",),
    CP_BEFORE_REFERRAL: ("note",),
    CP_AFTER_REFERRAL: ("note", "referral"),
    CP_AFTER_EDIT: ("note",),
}


class State(str, Enum):
    CREATED = "created"
    TRANSCRIBED = "transcribed"
    NOTE_DRAFTED = "note_drafted"
    NOTE_APPROVED = "note_approved"
    NOTE_REJECTED = "note_rejected"
    REFERRAL_READY = "referral_ready"
    COMPLETED = "completed"


class TransientModuleError(Exception):
    """Raise from a module for retryable failures (timeout, rate limit)."""


_REFUSAL_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")


class ModuleRefusal(Exception):
    """Raise from a module to decline on purpose and tell the doctor why.

    ``reason`` is a static code that is shown through ``reason.<code>`` in the translation
    files; it is never text from the encounter. A refusal is not retried and is not a crash.
    """

    def __init__(self, reason: str):
        if not isinstance(reason, str) or not _REFUSAL_RE.fullmatch(reason):
            raise ValueError("a refusal reason must be a static code")
        super().__init__(reason)
        self.reason = reason


class ModuleTimeout(Exception):
    """A module did not answer within ``module_timeout_seconds``."""


class ModuleCrash(Exception):
    """A module raised a non-Exception BaseException (for example SystemExit)."""


class ModuleBusy(Exception):
    """Too many module calls are still running (for example hung ones)."""


class UnsafePathError(ValueError):
    """The audio reference is not a safe file inside the audio root."""


@dataclass(frozen=True)
class OrchestratorConfig:
    audio_root: Path
    max_retries: int = 1
    low_confidence_threshold: float = 0.6
    module_timeout_seconds: float = 30.0
    max_inflight_calls: int = 16

    def __post_init__(self) -> None:
        def number(value: Any) -> bool:
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

        if not (isinstance(self.max_retries, int) and not isinstance(self.max_retries, bool) and 0 <= self.max_retries <= 5):
            raise ValueError("max_retries must be an integer from 0 to 5")
        if not (number(self.low_confidence_threshold) and 0 <= self.low_confidence_threshold <= 1):
            raise ValueError("low_confidence_threshold must be between 0 and 1")
        if not (number(self.module_timeout_seconds) and 0 < self.module_timeout_seconds <= 3600):
            raise ValueError("module_timeout_seconds must be greater than 0 and at most 3600")
        if not (isinstance(self.max_inflight_calls, int) and not isinstance(self.max_inflight_calls, bool) and self.max_inflight_calls >= 1):
            raise ValueError("max_inflight_calls must be a positive integer")


@dataclass
class Encounter:
    encounter_id: str
    state: State = State.CREATED
    transcript: dict[str, Any] | None = None
    note: dict[str, Any] | None = None
    referral: dict[str, Any] | None = None


@dataclass(frozen=True)
class StepResult:
    ok: bool
    reasons: tuple[str, ...]
    encounter: Encounter


@dataclass(frozen=True)
class Violation:
    guardrail: str
    reason: str  # static text or ids only, never patient content


@dataclass(frozen=True)
class GuardrailContext:
    checkpoint: str
    encounter_id: str
    transcript: Any
    note: Any
    referral: Any
    low_confidence_threshold: float


Guardrail = Callable[[GuardrailContext], list[Violation]]
Transcriber = Callable[[str, Path], Any]
NoteDrafter = Callable[[dict[str, Any]], Any]
ReferralService = Callable[[dict[str, Any], dict[str, Any]], Any]


# --------------------------------------------------------------------------
# Input sanitisation
# --------------------------------------------------------------------------
def resolve_audio_path(audio_root: Path, ref: Any) -> Path:
    """Map an audio reference to an existing file strictly inside ``audio_root``."""
    if not isinstance(ref, str) or not ref or len(ref) > _MAX_AUDIO_REF or "\x00" in ref:
        raise UnsafePathError("invalid audio reference")
    try:
        root = Path(audio_root).resolve()
        candidate = (root / ref).resolve()  # follows symlinks, so escapes are caught
        ok = candidate.is_relative_to(root) and candidate.suffix.lower() in AUDIO_SUFFIXES and candidate.is_file()
    except (OSError, RuntimeError, ValueError) as exc:
        raise UnsafePathError("invalid audio reference") from exc
    if not ok:
        raise UnsafePathError("invalid audio reference")
    return candidate


# --------------------------------------------------------------------------
# Built-in deterministic guardrails
# --------------------------------------------------------------------------
def _statements(note: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for section in note["sections"]:
        yield from section["statements"]


def _cited_ids(note: dict[str, Any]) -> list[int]:
    return sorted({i for st in _statements(note) for i in st["source_ids"]})


def g_schema_consistency(ctx: GuardrailContext) -> list[Violation]:
    """Hard check, always run first and not removable: schemas + cross-document rules."""
    if ctx.transcript is None:
        return [Violation("schema_consistency", "transcript missing")]
    missing = [Violation("schema_consistency", f"{d} missing") for d in _REQUIRED_DOCS[ctx.checkpoint] if getattr(ctx, d) is None]
    if missing:
        return missing
    out = [Violation("schema_consistency", str(i)) for i in vs.check_consistency(ctx.transcript, ctx.note, ctx.referral)]
    if not out and ctx.transcript["encounter_id"] != ctx.encounter_id:
        out.append(Violation("schema_consistency", "encounter_id does not match the encounter"))
    return out


def g_draft_is_unapproved(ctx: GuardrailContext) -> list[Violation]:
    """A module may return only a plain draft: no approval, no pre-reviewed suggestions, no doctor edits."""
    if ctx.checkpoint != CP_AFTER_DRAFT:
        return []
    pre_reviewed = any(st.get("review_status", "pending") != "pending" or st.get("edited") for st in _statements(ctx.note))
    if ctx.note["status"] != "draft" or "approval" in ctx.note or pre_reviewed:
        return [Violation("draft_is_unapproved", "a module may only return a plain draft")]
    return []


def g_speaker_attribution(ctx: GuardrailContext) -> list[Violation]:
    if ctx.note is None:
        return []
    speakers = {s["id"]: s.get("speaker", "unknown") for s in ctx.transcript["segments"]}
    opposite = {"patient_statement": "doctor", "doctor_statement": "patient"}
    out = []
    for st in _statements(ctx.note):
        cited = [speakers[i] for i in st["source_ids"] if i in speakers]
        if cited and all(sp == opposite.get(st["kind"]) for sp in cited):
            out.append(Violation("speaker_attribution", f"statement {st['id']} cites only the other speaker"))
    return out


def g_low_confidence_uncorrected(ctx: GuardrailContext) -> list[Violation]:
    """Block approval while a cited segment is low-confidence and unreviewed.

    A segment without a ``confidence`` value is not flagged.
    """
    if ctx.checkpoint != CP_BEFORE_APPROVAL:
        return []
    segs = {s["id"]: s for s in ctx.transcript["segments"]}
    risky = [
        i for i in _cited_ids(ctx.note)
        if i in segs and not segs[i]["corrected"] and segs[i].get("confidence", 1.0) < ctx.low_confidence_threshold
    ]
    return [Violation("low_confidence_uncorrected", f"segments {risky} need doctor review")] if risky else []


def g_suggestions_reviewed(ctx: GuardrailContext) -> list[Violation]:
    """Block approval while any suggestion is still waiting for the doctor's accept or reject."""
    if ctx.checkpoint != CP_BEFORE_APPROVAL:
        return []
    pending = [st["id"] for st in _statements(ctx.note)
               if st["kind"] == "suggestion" and st.get("review_status", "pending") == "pending"]
    return [Violation("suggestions_unreviewed", f"suggestions {pending} need the doctor's review")] if pending else []


def g_referral_requires_approval(ctx: GuardrailContext) -> list[Violation]:
    if ctx.checkpoint == CP_BEFORE_REFERRAL and (ctx.note["status"] != "approved" or "approval" not in ctx.note):
        return [Violation("referral_requires_approved_note", "referral requires a doctor-approved note")]
    return []


DEFAULT_GUARDRAILS: tuple[Guardrail, ...] = (
    g_draft_is_unapproved,
    g_speaker_attribution,
    g_low_confidence_uncorrected,
    g_suggestions_reviewed,
    g_referral_requires_approval,
)


# --------------------------------------------------------------------------
# Orchestrator
# --------------------------------------------------------------------------
class Orchestrator:
    def __init__(
        self,
        *,
        transcriber: Transcriber,
        note_drafter: NoteDrafter,
        referral_service: ReferralService,
        audit: AuditLog,
        config: OrchestratorConfig,
        extra_guardrails: Sequence[Guardrail] = (),
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._transcriber, self._drafter, self._referrals = transcriber, note_drafter, referral_service
        self._audit, self._cfg = audit, config
        self._slots = threading.BoundedSemaphore(config.max_inflight_calls)
        self._guardrails = DEFAULT_GUARDRAILS + tuple(extra_guardrails)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ---- helpers ---------------------------------------------------------
    def _emit(self, enc_id: str, stage: str, event: str, *, actor: str = "system",
              details: dict[str, Any] | None = None, source_ids: Sequence[int] = ()) -> None:
        self._audit.record(enc_id, stage, event, actor=actor, details=details, source_ids=source_ids)

    def _reject(self, enc: Encounter, step: str, reasons: Sequence[str]) -> StepResult:
        self._emit(enc.encounter_id, "orchestrator", "step_rejected", details={"step": step, "reasons": list(reasons)})
        return StepResult(False, tuple(reasons), enc)

    def _check_actor(self, enc: Encounter, step: str, decided_by: Any) -> StepResult | None:
        """Reject a missing or malformed ``decided_by`` label before anything is recorded under it."""
        if not isinstance(decided_by, str) or not _DECIDER_RE.fullmatch(decided_by):
            return self._reject(enc, step, ["invalid_decided_by"])
        return None

    def _wrong_state(self, enc: Encounter, step: str, allowed: set[State]) -> StepResult | None:
        if enc.state in allowed:
            return None
        return self._reject(enc, step, [f"invalid_state:{enc.state.value}"])

    def _check(self, checkpoint: str, enc_id: str, transcript: Any, note: Any = None, referral: Any = None) -> list[Violation]:
        ctx = GuardrailContext(checkpoint, enc_id, transcript, note, referral, self._cfg.low_confidence_threshold)
        violations = g_schema_consistency(ctx)
        if not violations:  # other guardrails may assume schema-valid documents
            for guardrail in self._guardrails:
                try:
                    violations.extend(guardrail(ctx))
                except Exception:  # a broken guardrail must block, never allow
                    violations.append(Violation(getattr(guardrail, "__name__", "guardrail"), "guardrail error (failing closed)"))
        if violations:
            shown = [[v.guardrail, v.reason] for v in violations[: vs.MAX_ISSUES]]
            self._emit(enc_id, "orchestrator", "guardrail_blocked", details={"checkpoint": checkpoint, "violations": shown})
        return violations

    def _blocked(self, enc: Encounter, violations: list[Violation]) -> StepResult:
        return StepResult(False, tuple(dict.fromkeys(v.guardrail for v in violations)), enc)

    def _invoke(self, fn: Callable[..., Any], args: tuple[Any, ...]) -> Any:
        """Run ``fn(*args)`` in a daemon thread and wait at most the configured timeout."""
        if not self._slots.acquire(blocking=False):
            raise ModuleBusy()
        box: dict[str, Any] = {}
        done = threading.Event()

        def worker() -> None:
            try:
                box["value"] = fn(*args)
            except BaseException as exc:  # re-raised in the caller's thread
                box["error"] = exc
            finally:
                self._slots.release()  # only when the call really ends, even after a timeout
                done.set()

        try:
            threading.Thread(target=worker, daemon=True).start()
        except BaseException:
            self._slots.release()
            raise
        if not done.wait(self._cfg.module_timeout_seconds):
            raise ModuleTimeout()
        if "error" in box:
            if not isinstance(box["error"], Exception):  # SystemExit/KeyboardInterrupt raised inside a module
                raise ModuleCrash() from None
            raise box["error"]
        return box["value"]

    def _call(self, enc_id: str, stage: str, name: str, fn: Callable[..., Any], *args: Any) -> tuple[Any, StepResult | None]:
        """Call a module with copies of its inputs; return a deep copy of its output."""
        attempts = 1 + max(0, self._cfg.max_retries)
        error = ""
        for attempt in range(1, attempts + 1):
            try:
                return copy.deepcopy(self._invoke(fn, copy.deepcopy(args))), None
            except TransientModuleError:
                error = "TransientModuleError"
                continue
            except (ModuleTimeout, ModuleBusy) as exc:  # never retried: a retry would stack another hung call
                error = type(exc).__name__
                break
            except ModuleRefusal as exc:  # an honest refusal: no retry, and not a module failure
                self._emit(enc_id, stage, "module_refused", details={"module": name, "reason": exc.reason})
                return None, StepResult(False, (exc.reason,), Encounter(enc_id))
            except Exception as exc:  # message is deliberately not logged: it may hold patient data
                error = type(exc).__name__
                break
        self._emit(enc_id, stage, "module_failed", details={"module": name, "error": error, "attempts": attempt})
        return None, StepResult(False, (f"module_failed:{name}",), Encounter(enc_id))

    # ---- steps -----------------------------------------------------------
    @property
    def audio_root(self) -> Path:
        return Path(self._cfg.audio_root)

    def start(self, encounter_id: str, audio_ref: str, *, consent: bool, recorded_by: str) -> StepResult:
        """Record the patient's consent, then transcribe the audio and open the encounter (state TRANSCRIBED).

        ``consent`` must be exactly ``True``: nothing is read or sent to any module without it.
        """
        if not isinstance(encounter_id, str) or not ENCOUNTER_ID_RE.fullmatch(encounter_id):
            raise ValueError("invalid encounter_id")
        enc = Encounter(encounter_id)
        if consent is not True:
            return self._reject(enc, "start", ["consent_required"])
        if (r := self._check_actor(enc, "start", recorded_by)):
            return r
        try:
            audio_path = resolve_audio_path(self._cfg.audio_root, audio_ref)
        except UnsafePathError:
            return self._reject(enc, "start", ["invalid_audio_ref"])
        self._emit(encounter_id, "orchestrator", "consent_recorded", actor=recorded_by)
        transcript, failure = self._call(encounter_id, "transcription", "transcriber", self._transcriber, encounter_id, audio_path)
        if failure:
            return failure
        violations = self._check(CP_AFTER_TRANSCRIBE, encounter_id, transcript)
        if violations:
            return self._blocked(enc, violations)
        self._emit(encounter_id, "transcription", "transcript_created",
                   details={"segments": len(transcript["segments"]), "sha256": fingerprint(transcript)})
        enc.transcript, enc.state = transcript, State.TRANSCRIBED
        return StepResult(True, (), enc)

    def correct_segment(self, enc: Encounter, segment_id: int, text: str, decided_by: str) -> StepResult:
        """Apply a doctor's correction. Any existing draft note becomes stale and is discarded."""
        if (r := self._wrong_state(enc, "correct_segment", {State.TRANSCRIBED, State.NOTE_DRAFTED, State.NOTE_REJECTED})):
            return r
        if (r := self._check_actor(enc, "correct_segment", decided_by)):
            return r
        updated = copy.deepcopy(enc.transcript)
        target = next((s for s in updated["segments"] if s["id"] == segment_id and not isinstance(segment_id, bool)), None)
        if target is None:
            return self._reject(enc, "correct_segment", ["unknown_segment"])
        target["text"], target["corrected"] = text, True
        violations = self._check(CP_AFTER_TRANSCRIBE, enc.encounter_id, updated)
        if violations:
            return self._blocked(enc, violations)
        self._emit(enc.encounter_id, "review", "segment_corrected", actor=decided_by,
                   details={"segment_id": segment_id, "text_sha256": fingerprint(text)}, source_ids=[segment_id])
        stale = enc.note is not None
        if stale:
            self._emit(enc.encounter_id, "orchestrator", "note_invalidated", details={"reason": "transcript_corrected"})
        enc.transcript = updated
        if stale:
            enc.note, enc.state = None, State.TRANSCRIBED
        return StepResult(True, (), enc)

    @staticmethod
    def _statement(note: dict[str, Any], statement_id: Any) -> dict[str, Any] | None:
        if isinstance(statement_id, bool):
            return None
        return next((st for st in _statements(note) if st["id"] == statement_id), None)

    def review_suggestion(self, enc: Encounter, statement_id: int, decision: str, decided_by: str) -> StepResult:
        """The doctor accepts or rejects one diagnosis or treatment suggestion of the draft."""
        if (r := self._wrong_state(enc, "review_suggestion", {State.NOTE_DRAFTED})):
            return r
        if (r := self._check_actor(enc, "review_suggestion", decided_by)):
            return r
        if decision not in ("accepted", "rejected"):
            return self._reject(enc, "review_suggestion", ["invalid_decision"])
        note = copy.deepcopy(enc.note)
        target = self._statement(note, statement_id)
        if target is None or target["kind"] != "suggestion":
            return self._reject(enc, "review_suggestion", ["unknown_statement"])
        target["review_status"] = decision
        violations = self._check(CP_AFTER_EDIT, enc.encounter_id, enc.transcript, note)
        if violations:
            return self._blocked(enc, violations)
        self._emit(enc.encounter_id, "review", "suggestion_reviewed", actor=decided_by,
                   details={"statement_id": statement_id, "decision": decision})
        enc.note = note
        return StepResult(True, (), enc)

    def edit_statement(self, enc: Encounter, statement_id: int, text: str, decided_by: str) -> StepResult:
        """The doctor rewrites one statement. An edited suggestion goes back to pending review."""
        if (r := self._wrong_state(enc, "edit_statement", {State.NOTE_DRAFTED})):
            return r
        if (r := self._check_actor(enc, "edit_statement", decided_by)):
            return r
        note = copy.deepcopy(enc.note)
        target = self._statement(note, statement_id)
        if target is None:
            return self._reject(enc, "edit_statement", ["unknown_statement"])
        target["text"], target["edited"] = text, True
        if target["kind"] == "suggestion":
            target["review_status"] = "pending"
        violations = self._check(CP_AFTER_EDIT, enc.encounter_id, enc.transcript, note)
        if violations:
            return self._blocked(enc, violations)
        self._emit(enc.encounter_id, "review", "statement_edited", actor=decided_by, source_ids=target["source_ids"],
                   details={"statement_id": statement_id, "text_sha256": fingerprint(text)})
        enc.note = note
        return StepResult(True, (), enc)

    def draft_note(self, enc: Encounter) -> StepResult:
        """Ask the drafter for a note. The result must be a plain, attributed draft."""
        if (r := self._wrong_state(enc, "draft_note", {State.TRANSCRIBED, State.NOTE_DRAFTED, State.NOTE_REJECTED})):
            return r
        note, failure = self._call(enc.encounter_id, "documentation", "note_drafter", self._drafter, enc.transcript)
        if failure:
            return StepResult(False, failure.reasons, enc)
        violations = self._check(CP_AFTER_DRAFT, enc.encounter_id, enc.transcript, note)
        if violations:
            return self._blocked(enc, violations)
        self._emit(enc.encounter_id, "documentation", "note_drafted", source_ids=_cited_ids(note),
                   details={"statements": sum(1 for _ in _statements(note)), "sha256": fingerprint(note)})
        enc.note, enc.state = note, State.NOTE_DRAFTED
        return StepResult(True, (), enc)

    def decide_note(self, enc: Encounter, decision: str, decided_by: str) -> StepResult:
        """Record the doctor's decision. Approval is written here, never by a module."""
        if (r := self._wrong_state(enc, "decide_note", {State.NOTE_DRAFTED})):
            return r
        if (r := self._check_actor(enc, "decide_note", decided_by)):
            return r
        if decision not in ("approved", "rejected"):
            return self._reject(enc, "decide_note", ["invalid_decision"])
        note = copy.deepcopy(enc.note)
        note["status"] = decision
        note["approval"] = {"decided_by": decided_by, "decided_at": self._clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        checkpoint = CP_BEFORE_APPROVAL if decision == "approved" else CP_AFTER_REJECTION
        violations = self._check(checkpoint, enc.encounter_id, enc.transcript, note)
        if violations:
            return self._blocked(enc, violations)
        approved = decision == "approved"
        self._emit(enc.encounter_id, "review", "note_approved" if approved else "note_rejected",
                   actor=decided_by, source_ids=_cited_ids(note) if approved else (), details={"sha256": fingerprint(note)})
        enc.note, enc.state = note, State.NOTE_APPROVED if approved else State.NOTE_REJECTED
        return StepResult(True, (), enc)

    def refer(self, enc: Encounter, decided_by: str | None = None, *,
              service_id: str | None = None, needs_form17: bool | None = None) -> StepResult:
        """Look up the referral. Runs only for a doctor-approved note; approval flag is set here.

        ``service_id`` (the doctor's pick) and ``needs_form17`` (the doctor's answer) are passed to
        the module only when given, so a module that takes just ``(note, transcript)`` still works.
        The module checks both itself: an identifier from a screen is never trusted. ``decided_by``
        is the doctor's label; it is recorded as the actor of ``referral_created``.
        """
        if (r := self._wrong_state(enc, "refer", {State.NOTE_DRAFTED, State.NOTE_APPROVED, State.NOTE_REJECTED})):
            return r
        if decided_by is not None and (r := self._check_actor(enc, "refer", decided_by)):
            return r
        violations = self._check(CP_BEFORE_REFERRAL, enc.encounter_id, enc.transcript, enc.note)
        if violations:
            return self._blocked(enc, violations)
        chosen = {k: v for k, v in (("service_id", service_id), ("needs_form17", needs_form17)) if v is not None}
        service = functools.partial(self._referrals, **chosen) if chosen else self._referrals
        referral, failure = self._call(enc.encounter_id, "services", "referral_service", service, enc.note, enc.transcript)
        if failure:
            return StepResult(False, failure.reasons, enc)
        if isinstance(referral, dict):
            referral["doctor_approved"] = True  # code decides; the module's value is discarded
        violations = self._check(CP_AFTER_REFERRAL, enc.encounter_id, enc.transcript, enc.note, referral)
        if violations:
            return self._blocked(enc, violations)
        self._emit(enc.encounter_id, "services", "referral_created", actor=decided_by or "system",
                   details={"service_id": referral["service"]["service_id"], "handoff_type": referral["handoff_type"],
                            "needs_form17": referral["needs_form17"]})
        enc.referral, enc.state = referral, State.REFERRAL_READY
        return StepResult(True, (), enc)

    def complete_without_referral(self, enc: Encounter, decided_by: str) -> StepResult:
        """Close an approved encounter that needs no referral."""
        if (r := self._wrong_state(enc, "complete_without_referral", {State.NOTE_APPROVED})):
            return r
        if (r := self._check_actor(enc, "complete_without_referral", decided_by)):
            return r
        self._emit(enc.encounter_id, "review", "completed_without_referral", actor=decided_by)
        enc.state = State.COMPLETED
        return StepResult(True, (), enc)
