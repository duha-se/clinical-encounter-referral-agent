"""Visits: the existing transcription review flow and the orchestrator, behind one object per visit.

Nothing clinical is decided here. Consent, audio validation, Whisper, speaker identification, guardrails, review
rules and approval are transcription.review_flow.ReviewFlow; drafting, attribution checks and note approval are
core.orchestrator.Orchestrator (with the team's real documentation agent); every step is in core.audit_log. This
module only keeps each visit's state in the app database, so a visit survives a page reload or a server restart, and
turns that state into JSON for the browser.

Access: a visit belongs to the doctor who created it. Every call checks it. A visit has no patient identity: it is
known by its random id (`encounter_label`: ENC-XXXX-XXXX-XXXX-XXXX). The name of an uploaded file is not kept.
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import io
import json
import re
import os
import secrets
import sys
import threading
import time
import wave
from dataclasses import asdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT / "transcription"), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import consent  # noqa: E402
import review_flow as rf  # noqa: E402
from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import Encounter as OrchEncounter  # noqa: E402
from core.orchestrator import Orchestrator, OrchestratorConfig, State  # noqa: E402
from encounter import Encounter as AudioEncounter  # noqa: E402
from i18n.loader import Translator  # noqa: E402
from jobs import DONE, FAILED, RUNNING  # noqa: E402
from pipeline import PipelineSettings  # noqa: E402
from review import AudioError, AudioSource, ReviewSession  # noqa: E402
from review.session import is_blocking  # noqa: E402
from sample_recordings import discover  # noqa: E402

from api.store import Store  # noqa: E402

LANGS = ("ar", "he", "en")
SOURCES = {"microphone", "upload", "demo"}
REFERRAL_MODULE = "services_guide.referral"


class VisitError(Exception):
    """A request that can not be carried out. `code` is a stable, translatable reason (never patient text)."""

    def __init__(self, code: str, status: int = 409, params: dict | None = None):
        self.code, self.status, self.params = code, status, params or {}
        super().__init__(code)


def referral_available() -> bool:
    try:
        return importlib.util.find_spec(REFERRAL_MODULE) is not None
    except ModuleNotFoundError:
        return False


def _missing_referral(note: dict, transcript: dict) -> dict:
    raise RuntimeError("referral module not available")  # never reached: refer() checks first


def build_services(audit: AuditLog | None = None, *, root: Path | None = None, engine_factory=None):
    """(orchestrator, review flow) with the team's real modules. A missing referral module is reported as missing,
    never replaced by the synthetic demo stub."""
    audit = audit or AuditLog()
    root = Path(root or os.environ.get("RAFIQ_AUDIO_ROOT") or ROOT / "data" / "sample_audio")
    transcriber = importlib.import_module("transcription.transcribe").transcribe
    note_drafter = importlib.import_module("documentation_agent.draft_note").draft_note
    referral = (importlib.import_module(REFERRAL_MODULE).build_referral if referral_available() else _missing_referral)
    orch = Orchestrator(transcriber=transcriber, note_drafter=note_drafter, referral_service=referral, audit=audit,
                        config=OrchestratorConfig(audio_root=root))
    flow = rf.ReviewFlow(audit, orch, root=root, engine_factory=engine_factory)
    return orch, flow


class Runtime:
    """In-memory state of one visit (rebuilt from the database when needed)."""

    def __init__(self, row: dict, ws: rf.ReviewWorkspace, enc: OrchEncounter | None):
        self.id, self.doctor_id, self.created_at = row["id"], row["doctor_id"], row.get("created_at")
        self.ws, self.enc = ws, enc
        self.lock = threading.RLock()
        self.timing: dict = row.get("timing") or {}
        self.audio: AudioSource | None = None


def _enc_to_json(enc: OrchEncounter | None) -> dict | None:
    if enc is None:
        return None
    return {"encounter_id": enc.encounter_id, "state": enc.state.value, "transcript": enc.transcript,
            "note": enc.note, "referral": enc.referral}


def _enc_from_json(d: dict | None) -> OrchEncounter | None:
    if not d:
        return None
    return OrchEncounter(encounter_id=d["encounter_id"], state=State(d["state"]), transcript=d.get("transcript"),
                         note=d.get("note"), referral=d.get("referral"))


def _sha_json(doc: Any) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class Visits:
    def __init__(self, store: Store, audit: AuditLog, orchestrator: Orchestrator, flow: rf.ReviewFlow) -> None:
        self.store, self.audit, self.orch, self.flow = store, audit, orchestrator, flow
        self._live: dict[str, Runtime] = {}
        self._lock = threading.Lock()

    # ================================================================ access
    def create(self, doctor: dict, language: str) -> Runtime:
        """A new encounter, without patient identity. An untouched one of this doctor (no consent, nothing recorded)
        is reused, so opening "New visit" repeatedly does not leave empty visits behind."""
        language = language if language in (*LANGS, "auto") else "auto"
        idle = self.store.one("SELECT id FROM visits WHERE doctor_id = ? AND phase = 'new' AND encounter_id IS NULL "
                              "AND source_kind IS NULL ORDER BY created_at DESC LIMIT 1", doctor["id"])
        if idle:
            rt = self.get(doctor, idle["id"])
            if self.phase(rt) == "new" and rt.ws.encounter is None:
                self.flow.update_settings(rt.ws, language=language)
                self.save(rt)
                return rt
        ws = rf.ReviewWorkspace()
        self.flow.update_settings(ws, language=language)
        visit_id = "vis_" + secrets.token_hex(8)
        now = time.time()
        self.store.run("INSERT INTO visits (id, doctor_id, created_at, updated_at, phase, session_key, settings) "
                       "VALUES (?, ?, ?, ?, 'new', ?, ?)", visit_id, doctor["id"], now, now,
                       ws.session_key, json.dumps(self._settings(ws)))
        rt = Runtime({"id": visit_id, "doctor_id": doctor["id"], "created_at": now}, ws, None)
        with self._lock:
            self._live[visit_id] = rt
        return rt

    def get(self, doctor: dict, visit_id: str) -> Runtime:
        if not isinstance(visit_id, str) or not visit_id.startswith("vis_") or len(visit_id) > 40:
            raise VisitError("not_found", 404)
        with self._lock:
            rt = self._live.get(visit_id)
        if rt is None:
            row = Store.decode(self.store.one("SELECT * FROM visits WHERE id = ?", visit_id))
            if row is None:
                raise VisitError("not_found", 404)
            rt = self._restore(row)
            with self._lock:
                rt = self._live.setdefault(visit_id, rt)
        if rt.doctor_id != doctor["id"]:
            raise VisitError("not_found", 404)  # another doctor's visit does not exist for this one
        return rt

    def _restore(self, row: dict) -> Runtime:
        """Rebuild a visit after a restart. A transcription that was running is lost (Python can not resume it)."""
        settings = row.get("settings") or {}
        ws = rf.ReviewWorkspace(settings=PipelineSettings(**{k: v for k, v in settings.items()
                                                              if k in ("language", "model", "device", "segmentation")}),
                                session_key=row["session_key"])
        ws.phase, ws.source_kind = row["phase"], row.get("source_kind")
        if row.get("encounter_id"):
            try:
                ws.encounter = AudioEncounter.open(row["encounter_id"], rf.check_encounters_base(self.flow.root))
            except Exception:
                ws.encounter = None
        if row.get("review"):
            ws.session = ReviewSession(row["review"])
        if ws.phase == "processing":
            ws.phase, ws.error = "failed", ("transcription", "interrupted")
        elif row.get("error"):
            ws.error = tuple(row["error"])
        if ws.phase == "new" and ws.encounter is not None and self.flow.consent_problem(ws):
            ws.encounter = None
        return Runtime(row, ws, _enc_from_json(row.get("orchestrator")))

    def _settings(self, ws: rf.ReviewWorkspace) -> dict:
        s = ws.settings
        return {"language": s.language, "model": s.model, "device": s.device, "segmentation": s.segmentation}

    def save(self, rt: Runtime) -> None:
        ws = rt.ws
        if ws.encounter_id:
            self.store.run("INSERT OR IGNORE INTO visit_encounters (visit_id, encounter_id) VALUES (?, ?)", rt.id,
                           ws.encounter_id)
        self.store.save_visit(rt.id, phase=self.phase(rt), encounter_id=ws.encounter_id, settings=self._settings(ws),
                              source_kind=ws.source_kind, error=list(ws.error) if ws.error else None,
                              review=ws.session.to_dict() if ws.session else None,
                              orchestrator=_enc_to_json(rt.enc), timing=rt.timing or None)

    # ================================================================ state
    def phase(self, rt: Runtime) -> str:
        """new | processing | failed | review | withdrawn | cancelled | <orchestrator state> after the hand-off."""
        if rt.ws.phase == "handed_off" and rt.enc is not None:
            return rt.enc.state.value
        return rt.ws.phase

    def refresh(self, rt: Runtime) -> None:
        ws = rt.ws
        if ws.phase != "processing":
            return
        job = self.flow.job(ws)
        before = ws.phase
        self.flow.refresh(ws)
        if ws.phase != before:
            if job is not None:
                meta = {}
                try:
                    meta = ws.encounter.read_metadata()
                except Exception:
                    pass
                rt.timing = {"processing_seconds": round(job.elapsed, 2),
                             "audio_seconds": ((meta.get("audio") or {}).get("processed") or {}).get("duration_s"),
                             "asr_seconds": (meta.get("asr") or {}).get("transcribe_seconds"),
                             "speaker_seconds": (meta.get("speakers") or {}).get("seconds")}
            self.save(rt)

    # ================================================================ intake
    def consent(self, rt: Runtime, doctor: dict, source: str, lang: str) -> rf.Feedback | None:
        if source not in SOURCES:
            raise VisitError("action_refused", 422)
        fb = self.flow.confirm_consent(rt.ws, source, doctor["username"], lang if lang in LANGS else "en")
        self.save(rt)
        return fb

    def release(self, rt: Runtime, doctor: dict) -> None:
        if rt.ws.phase not in ("new", "failed"):
            raise VisitError("finish_current")
        self.flow.release_consent(rt.ws, doctor["username"], "consent_unticked")
        rt.ws.phase = "new"
        self.save(rt)

    def stage(self, rt: Runtime, data: bytes, name: str | None) -> None:
        if rt.ws.phase not in ("new", "failed") or self.flow.consent_problem(rt.ws):
            raise VisitError("consent_required", 403)
        if rt.ws.source_kind not in ("microphone", "upload"):
            raise VisitError("action_refused")
        try:
            self.flow.stage_bytes(rt.ws, data, neutral_name(name))
        except consent.ConsentError as exc:
            raise VisitError(exc.code, 403) from exc

    def start(self, rt: Runtime, doctor: dict, sample_id: str | None, language: str | None) -> rf.Feedback | None:
        ws = rt.ws
        if language:
            self.flow.update_settings(ws, language=language)
        if ws.source_kind == "demo":
            sample = next((s for s in discover()[0] if s.id == sample_id), None)
            if sample is None:
                raise VisitError("no_audio", 422)
            source, kind, name = sample.path, "demo", None
        else:
            if ws.staged is None:
                raise VisitError("no_audio", 422)
            source, kind, name = ws.staged, ws.source_kind, ws.staged_name
        fb = self.flow.start(ws, Path(source), kind=kind or "upload", actor=doctor["username"], display_name=name)
        rt.timing = {}
        self.save(rt)
        return fb

    def cancel(self, rt: Runtime, doctor: dict) -> None:
        """The clinician stops a running transcription. Whisper can not be interrupted, so its result is discarded:
        the consent of this recording ends, and the pipeline refuses to finish without it."""
        ws = rt.ws
        if ws.phase != "processing":
            raise VisitError("action_refused")
        if consent.end(ws.encounter, consent.SUPERSEDED, by=doctor["username"], reason="cancelled_by_clinician"):
            self.audit.record(ws.encounter_id, "transcription", "transcription_cancelled", actor=doctor["username"],
                              details={"reason": "cancelled_by_clinician"})
        ws.phase, ws.error = "failed", ("transcription", "cancelled_by_clinician")  # a new consent can start again
        self.save(rt)

    def withdraw(self, rt: Runtime, doctor: dict) -> rf.Feedback:
        fb = self.flow.withdraw_consent(rt.ws, doctor["username"])
        self.save(rt)
        return fb

    # ================================================================ audio
    def audio_bytes(self, rt: Runtime, which: str) -> bytes:
        ws = rt.ws
        if which == "staged":
            if ws.staged is None or self.flow.consent_problem(ws):
                raise VisitError("not_found", 404)
            return ws.staged.read_bytes()
        if ws.encounter is None or not ws.encounter.processed_audio.is_file():
            raise VisitError("not_found", 404)
        if consent.read(ws.encounter) and (consent.read(ws.encounter) or {}).get("status") == consent.WITHDRAWN:
            raise VisitError("consent_withdrawn", 403)
        return ws.encounter.processed_audio.read_bytes()

    def segment_audio(self, rt: Runtime, segment_id: str) -> bytes:
        ws = rt.ws
        if ws.session is None or ws.encounter is None:
            raise VisitError("not_found", 404)
        if (consent.read(ws.encounter) or {}).get("status") == consent.WITHDRAWN:
            raise VisitError("consent_withdrawn", 403)
        try:
            seg = ws.session.segment(segment_id)
            path = ws.encounter.processed_audio
            if rt.audio is None or rt.audio.path != path:
                rt.audio = AudioSource.open(path)
            rate, samples = rt.audio.extract_segment(seg, pad=0.15)
        except Exception as exc:
            raise VisitError("not_found", 404) from exc
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
            w.writeframes(samples.astype("<i2").tobytes())
        return out.getvalue()

    # ================================================================ review
    def review(self, rt: Runtime, doctor: dict, action: str, body: dict) -> rf.Feedback | None:
        ws, actor, f = rt.ws, doctor["username"], self.flow
        if ws.session is None or ws.phase != "review":
            raise VisitError("read_only")
        sid, wid = str(body.get("segment_id") or ""), str(body.get("warning_id") or "")
        sids = [str(x) for x in (body.get("segment_ids") or [])]  # one paragraph of the conversation view
        for one in ([sid] if sid else []) + sids:
            try:
                ws.session.segment(one)
            except Exception as exc:
                raise VisitError("action_refused", 422) from exc
        if action == "edit":  # autosave of the wording: never marks the segment reviewed
            text = body.get("text")
            if not isinstance(text, str) or len(text) > 4000 or not sid:
                raise VisitError("action_refused", 422)
            fb = f.save_text(ws, sid, text, actor)
        elif action == "save":
            text = body.get("text")
            if not isinstance(text, str) or len(text) > 4000:
                raise VisitError("action_refused", 422)
            fb = f.save_and_next(ws, sid, text, bool(body.get("verified")), actor)
        elif action == "apply":
            fb = f.apply_suggestion(ws, sid, wid, actor, False, int(body.get("index") or 0))
        elif action == "keep":
            fb = f.keep_as_heard(ws, sid, wid, actor)
        elif action == "fixed":
            fb = f.mark_corrected(ws, sid, wid, actor)
        elif action == "dismiss":
            fb = f.dismiss(ws, sid, wid, str(body.get("reason") or "")[:300], actor)
        elif action == "not_speech":
            fb = f.mark_non_speech(ws, sid, actor)
        elif action == "reset":
            fb = f.reset_segment(ws, sid, actor)
        elif action == "voice_role":
            fb = f.set_speaker_role(ws, str(body.get("cluster_id") or ""), str(body.get("role") or ""), actor)
        elif action == "segment_speaker":
            role = str(body.get("role") or "")
            spoken = [x for x in sids if ws.session.segment(x)["text"].strip()] if sids else [sid]
            fb = None
            for one in spoken:  # a paragraph: one decision and one audit record per segment, stop at the first refusal
                fb = f.set_segment_speaker(ws, one, role, actor)
                if fb:
                    break
        else:
            raise VisitError("action_refused", 422)
        self.save(rt)
        return fb

    def approve_transcript(self, rt: Runtime, doctor: dict, attested: bool, version: str | None = None) -> rf.Feedback:
        """The clinician's approval of the whole reviewed conversation, then Orchestrator.start (the team hand-off).

        The approval confirms every segment (confirm_all) and is refused while a required item or a speaker is
        undecided. `version` is the transcript version the clinician's screen showed: if the transcript changed since
        (an edit, a decision), the approval is refused and must be given again on the current text.
        """
        ws = rt.ws
        if ws.phase != "review":  # already handed off, withdrawn, cancelled or not transcribed
            raise VisitError("read_only")
        if version is not None and ws.session is not None and version != transcript_version(ws.session):
            raise VisitError("transcript_changed", 409)
        fb, result = self.flow.approve_and_hand_off(ws, attested, doctor["username"], False, confirm_all=True)
        if result is not None and result.ok:
            rt.enc = result.encounter
            self._document(rt, "transcript", rt.enc.transcript, doctor)
        self.save(rt)
        return fb

    # ================================================================ documentation (orchestrator)
    def _step(self, rt: Runtime, step) -> tuple[bool, tuple[str, ...]]:
        """Run one orchestrator step on a copy; keep its result only if it succeeded (like ui/note_screen.py)."""
        if rt.enc is None:
            raise VisitError("transcript_first")
        result = step(copy.deepcopy(rt.enc))
        if result.ok:
            rt.enc = result.encounter
            self.save(rt)
        return result.ok, tuple(result.reasons)

    def draft(self, rt: Runtime) -> tuple[bool, tuple[str, ...]]:
        return self._step(rt, self.orch.draft_note)

    def edit_statement(self, rt: Runtime, doctor: dict, statement_id: int, text: str):
        return self._step(rt, lambda e: self.orch.edit_statement(e, statement_id, text, doctor["username"]))

    def review_suggestion(self, rt: Runtime, doctor: dict, statement_id: int, decision: str):
        return self._step(rt, lambda e: self.orch.review_suggestion(e, statement_id, decision, doctor["username"]))

    def decide_note(self, rt: Runtime, doctor: dict, decision: str):
        ok, reasons = self._step(rt, lambda e: self.orch.decide_note(e, decision, doctor["username"]))
        if ok and decision == "approved":
            self._document(rt, "note", rt.enc.note, doctor)
        return ok, reasons

    def refer(self, rt: Runtime, doctor: dict, service_code: str | None = None, needs_form17: bool | None = None):
        if not referral_available():
            raise VisitError("referral_module_missing", 501)
        step, service_id = self.orch.refer, None
        if service_code is not None:  # only a code of the catalog or of the loaded price list
            service_id = importlib.import_module(REFERRAL_MODULE).service_id_for_code(service_code)
            if service_id is None:
                raise VisitError("unknown_service_code", 422)
        if service_code is not None or needs_form17 is not None:
            def step(enc):
                return self.orch.refer(enc, doctor["username"], service_id=service_id, needs_form17=needs_form17)
        ok, reasons = self._step(rt, step)
        if ok:
            if service_code is not None:
                self.audit.record(rt.enc.encounter_id, "services", "service_selected", actor=doctor["username"],
                                  details={"service_code": service_code, "needs_form17": needs_form17})
            self._document(rt, "referral", rt.enc.referral, doctor)
        return ok, reasons

    def complete(self, rt: Runtime, doctor: dict):
        return self._step(rt, lambda e: self.orch.complete_without_referral(e, doctor["username"]))

    def _document(self, rt: Runtime, kind: str, body: Any, doctor: dict) -> None:
        self.store.run("INSERT INTO documents (visit_id, kind, sha256, body, approved_by, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?)", rt.id, kind, _sha_json(body),
                       json.dumps(body, ensure_ascii=False), doctor["username"], time.time())

    # ================================================================ JSON for the browser
    def view(self, rt: Runtime, lang: str, actor: str) -> dict:
        tr = Translator(lang if lang in LANGS else "en")
        ws = rt.ws
        phase = self.phase(rt)
        record = consent.read(ws.encounter) if ws.encounter is not None else None
        out: dict[str, Any] = {
            "id": rt.id, "label": encounter_label(rt.id), "created_at": rt.created_at, "phase": phase,
            "settings": self._settings(ws),
            "source": ws.source_kind,
            "consent": {"status": (record or {}).get("status"), "source": (record or {}).get("recording_source"),
                        "valid": ws.encounter is not None and self.flow.consent_problem(ws) is None},
            "staged": ws.staged is not None, "error": list(ws.error) if ws.error else None,
            "error_text": self._error_text(ws, tr),
            "timing": rt.timing, "referral_module": referral_available(),
        }
        job = self.flow.job(ws)
        if job is not None:
            done, total, stage = rf.stage_progress(job)
            out["progress"] = {"done": done, "total": total, "stage": stage, "running": job.status == RUNNING,
                               "waiting": job.waiting, "elapsed": round(job.elapsed, 1),
                               "label": tr.t("review.stage_wait") if job.waiting else tr.t(f"review.stage_{stage}")}
        if ws.session is not None and ws.phase in ("review", "handed_off"):
            out["transcript"] = self._transcript(ws, tr)
            out["notes"] = [tr.t(f"review.note.{n}") for n in ws.notes if tr.has(f"review.note.{n}")]
            if ws.phase == "review":
                out["blockers"] = [{"code": c, "text": tr.t(f"review.block.{c}", **p)} for c, p in
                                   self.flow.blockers(ws, actor, False, confirm_all=True)]
        if rt.enc is not None:
            out["encounter"] = {"state": rt.enc.state.value, "note": rt.enc.note, "referral": rt.enc.referral,
                                "segments": rt.enc.transcript["segments"] if rt.enc.transcript else []}
        return out

    @staticmethod
    def _error_text(ws: rf.ReviewWorkspace, tr: Translator) -> str | None:
        if not ws.error:
            return None
        for key in (f"review.msg.{ws.error[1]}", f"review.err.{ws.error[1]}", f"error.{ws.error[1]}"):
            if tr.has(key):
                return tr.t(key)
        return None

    def _transcript(self, ws: rf.ReviewWorkspace, tr: Translator) -> dict:
        s = ws.session
        segs = []
        for seg in s.segments:
            conf = (seg.get("confidence") or {}).get("mean_word_probability")
            sp = seg.get("speaker")
            warnings = []
            for w in seg["warnings"]:
                if w.get("source") != "guardrails":
                    continue
                kind = rf.warning_kind(w)
                item = {"id": w["id"], "kind": kind, "severity": w["severity"], "blocking": is_blocking(w),
                        "status": w.get("review_status", "open"), "text": w.get("text"),
                        "title": tr.t(f"review.w.{kind}"),
                        "explanation": tr.t(f"review.e.{kind}") if tr.has(f"review.e.{kind}") else "",
                        "suggestion": None}
                if w.get("suggestions") and item["status"] == "open":
                    try:
                        target, repl = s.suggestion_replacement(seg["id"], w["id"], 0)
                        item["suggestion"] = {"from": target, "to": repl}
                    except Exception:
                        pass
                warnings.append(item)
            segs.append({
                "id": seg["id"], "start": seg["start"], "end": seg["end"], "text": seg["text"],
                "original_text": seg["original_text"], "corrected": seg["corrected"],
                "reviewed": seg["review"]["status"] == "reviewed", "confidence": conf,
                "low_confidence": conf is not None and conf < self.orch._cfg.low_confidence_threshold,
                "tokens": rf.marked_tokens(seg), "warnings": warnings, "needs_attention": rf.needs_attention(seg),
                "speaker": None if not sp else {
                    "role": sp["role"], "proposed_role": sp["proposed_role"], "status": sp["status"],
                    "cluster": sp.get("cluster"), "overlap_hint": "overlap_hint" in sp,
                    "needs_decision": rf.speaker_needs_decision(seg),
                    "status_text": tr.t(f"review.spk.status_{sp['status']}", role=tr.t(f"review.spk.role_{sp['role']}"))},
            })
        speakers = s.transcript.get("speakers") or {}
        clusters = []
        for c in speakers.get("clusters", []):
            own = [x for x in s.segments if (x.get("speaker") or {}).get("cluster") == c["id"] and x["text"].strip()]
            sample = max((x for x in own if x["speaker"]["status"] in ("proposed", "confirmed", "corrected")),
                         key=lambda x: min(x["end"] - x["start"], 8.0), default=None)
            clusters.append({**{k: c.get(k) for k in ("id", "seconds", "kind", "proposed_role", "role", "role_status")},
                             "evidence": c.get("evidence") or {}, "segments": len(own),
                             "pending": sum(1 for x in own if x["speaker"]["status"] == "proposed"),
                             "sample_segment": sample["id"] if sample else None})
        d = speakers.get("diarization") or {}
        return {"segments": segs, "summary": rf.summary(s), "approved": s.is_approved, "version": transcript_version(s),
                "language": s.transcript.get("language", {}).get("code"),
                "speakers": {"status": d.get("status"), "roles": (speakers.get("roles") or {}).get("status"),
                             "close_voices": bool((d.get("close_voices") or {}).get("accepted")),
                             "clusters": clusters} if speakers else None}

    def summary_row(self, row: dict) -> dict:
        orch = json.loads(row["orchestrator"]) if row.get("orchestrator") else None
        phase = orch["state"] if orch and row["phase"] == "handed_off" else row["phase"]
        return {"id": row["id"], "label": encounter_label(row["id"]), "created_at": row["created_at"],
                "updated_at": row["updated_at"], "phase": phase, "source": row.get("source_kind")}


def encounter_label(visit_id: str) -> str:
    """The encounter id shown to doctors: from the random visit id only (vis_1a2b3c4d5e6f7a8b -> ENC-1A2B-3C4D-...)."""
    h = visit_id.split("_", 1)[-1].upper()
    return "ENC-" + "-".join(h[i:i + 4] for i in range(0, len(h), 4))


def neutral_name(name: str | None) -> str | None:
    """A browser file name can contain a patient's name. Only its extension is kept (it helps to name the format;
    the format itself is detected from the content): "Ahmad visit.m4a" -> "recording.m4a"."""
    ext = Path(name or "").suffix.lower()
    return f"recording{ext}" if re.fullmatch(r"\.[a-z0-9]{1,5}", ext) else "recording"


def transcript_version(session: Any) -> str:
    """Changes with every edit and decision on the transcript (text, speakers, warnings, review marks)."""
    return hashlib.sha256(json.dumps(session.transcript["segments"], sort_keys=True, ensure_ascii=False,
                                     default=str).encode()).hexdigest()[:16]


def feedback_json(fb: rf.Feedback | None, lang: str) -> dict | None:
    if fb is None:
        return None
    tr = Translator(lang if lang in LANGS else "en")
    key = f"review.msg.{fb.code}"
    return {"level": fb.level, "code": fb.code, "text": tr.t(key, **fb.params) if tr.has(key) else fb.code}


def reasons_json(reasons: tuple[str, ...], lang: str) -> list[str]:
    from ui.layout import explain_reasons
    return explain_reasons(Translator(lang if lang in LANGS else "en"), reasons)


__all__ = ["Visits", "VisitError", "build_services", "referral_available", "feedback_json", "reasons_json", "asdict"]
