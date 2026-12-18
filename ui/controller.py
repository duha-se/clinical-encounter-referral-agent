"""Workflow controller: per-session state and every user action (no Gradio here).

Screens: new -> processing -> review <-> transcript -> summary -> done

All medical/review rules stay in transcription/review (ReviewSession, approval
gate, export). This controller only orchestrates them and keeps UI state:
the current segment, unsaved drafts, the "I listened" tick, messages.

Rules enforced here on top of the business logic:
  * Save & Next saves an intentional edit, then refuses to continue while any
    required warning of the segment is open (an edit re-opens them), then
    requires the explicit "I listened and checked" tick, and only then marks the
    segment reviewed. Nothing is resolved automatically.
  * Recording, upload, demo audio and transcription need the patient's consent
    (transcription/consent.py), confirmed per encounter in this session.
  * Navigating away keeps unsaved text as a per-segment draft; approval is
    refused while drafts exist; starting a new encounter asks before discarding.
"""

from __future__ import annotations

import secrets
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))

import consent  # noqa: E402
from encounter import ENCOUNTERS_ROOT, Encounter  # noqa: E402
from pipeline import STAGES, PipelineError, PipelineSettings, run_pipeline  # noqa: E402
from recorder import DEFAULT_LIMITS, AudioLimits, AudioValidationError, describe  # noqa: E402
from review import (  # noqa: E402
    ApprovalError,
    ReviewError,
    ReviewSession,
    approval_blockers,
    approve,
    check_reviewer,
    export_approved,
    export_review,
)
from review.session import is_blocking  # noqa: E402

from transcription_i18n import UI_LANGUAGES, t  # noqa: E402
from media import MediaRegistry  # noqa: E402

DEMOS = {
    "demo1": ROOT / "data" / "sample_audio" / "visit_001" / "full_visit.wav",
    "demo2": ROOT / "data" / "sample_audio" / "visit_002" / "full_visit.wav",
}
SETTING_CHOICES = {"language": ("auto", "ar", "he", "en"), "model": ("turbo", "large-v3"),
                   "device": ("auto", "mps", "cpu")}


@dataclass
class Pending:
    path: str
    source: str          # microphone | upload | demo
    name: str
    duration_s: float | None
    size_bytes: int | None
    demo_id: str | None = None
    preview_token: str | None = None


@dataclass
class Workspace:
    lang: str = "en"
    screen: str = "new"
    input_mode: str = "record"
    reviewer: str = ""
    settings: dict = field(default_factory=lambda: {"language": "auto", "model": "turbo", "device": "auto"})
    pending: Pending | None = None
    intake_error: str | None = None
    busy: bool = False
    progress: dict = field(default_factory=dict)
    encounter: Encounter | None = None
    review: ReviewSession | None = None
    media_token: str | None = None
    index: int = 0
    warn_index: int = 0
    drafts: dict[str, str] = field(default_factory=dict)
    ticks: dict[str, bool] = field(default_factory=dict)
    message: tuple[str, str] | None = None   # (kind: ok|err|info, text)
    filter_attention: bool = False
    confirm_new: bool = False
    exported: dict | None = None
    blockers: list[str] = field(default_factory=list)
    session_key: str = field(default_factory=lambda: secrets.token_hex(16), repr=False)


class Workflow:
    def __init__(self, registry: MediaRegistry, *, encounters_base: Path = ENCOUNTERS_ROOT,
                 limits: AudioLimits = DEFAULT_LIMITS, engine_factory: Callable | None = None, tick: float = 0.5):
        self.registry = registry
        self.encounters_base = Path(encounters_base)
        self.limits = limits
        self.engine_factory = engine_factory
        self.tick = tick

    def new_workspace(self, lang: str = "en") -> Workspace:
        return Workspace(lang=lang if lang in UI_LANGUAGES else "en")

    # =================================================================== consent
    def has_consent(self, ws: Workspace) -> bool:
        """A valid consent for a recording that was not transcribed yet."""
        try:
            consent.require(ws.encounter, session_key=ws.session_key)
        except consent.ConsentError:
            return False
        return ws.encounter.original_audio() is None

    def set_consent(self, ws: Workspace, agreed: bool) -> None:
        if not agreed:
            self._end_consent(ws, "consent_unticked")
            self._drop_pending(ws)
            return
        if ws.busy or self.has_consent(ws):
            return
        try:
            by = check_reviewer(ws.reviewer)
        except ReviewError:
            ws.intake_error = t(ws.lang, "need_reviewer")
            return
        ws.encounter = Encounter.create(self.encounters_base)
        source = {"record": "microphone"}.get(ws.input_mode, ws.input_mode)
        consent.grant(ws.encounter, recorded_by=by, source=source, language=ws.lang, session_key=ws.session_key)
        ws.intake_error = None

    def _end_consent(self, ws: Workspace, reason: str) -> None:
        if ws.encounter is not None and ws.encounter.original_audio() is None:
            consent.end(ws.encounter, consent.SUPERSEDED, by=ws.reviewer or "system", reason=reason)
            ws.encounter = None

    # =================================================================== intake
    def set_audio(self, ws: Workspace, path: str | None, source: str) -> None:
        self._drop_pending(ws)
        ws.intake_error = None
        if not path:
            return
        if source != "demo" and not self.has_consent(ws):  # a demo is a public synthetic file; start() still asks
            ws.intake_error = t(ws.lang, "need_consent")
            return
        try:
            info = describe(path, self.limits)
        except AudioValidationError as exc:
            ws.intake_error = t(ws.lang, f"err_{exc.code}")
            return
        ws.pending = Pending(str(path), source, Path(path).name, info["duration_s"], info["size_bytes"])

    def choose_demo(self, ws: Workspace, demo_id: str) -> None:
        path = DEMOS.get(demo_id)
        if path is None:
            return
        if ws.input_mode != "demo" or ws.pending:
            self._end_consent(ws, "source_changed")
        ws.input_mode = "demo"
        self.set_audio(ws, str(path), "demo")
        if ws.pending:
            ws.pending.demo_id = demo_id
            ws.pending.name = t(ws.lang, demo_id.replace("demo", "demo_"))
            ws.pending.preview_token = self.registry.register(path)

    def clear_audio(self, ws: Workspace) -> None:
        self._drop_pending(ws)
        self._end_consent(ws, "recording_discarded")  # another recording needs a new confirmation
        ws.intake_error = None

    def _drop_pending(self, ws: Workspace) -> None:
        if ws.pending:
            self.registry.revoke(ws.pending.preview_token)
        ws.pending = None

    def update_setting(self, ws: Workspace, key: str, value: str) -> None:
        if key == "ui":
            if value in UI_LANGUAGES:
                ws.lang = value
        elif key in SETTING_CHOICES and value in SETTING_CHOICES[key]:
            ws.settings[key] = value

    # =============================================================== processing
    def start(self, ws: Workspace, reviewer: str | None) -> Iterator[Workspace]:
        """Generator: runs the real pipeline in a worker thread and yields the
        workspace at every stage change / tick. Progress is never simulated."""
        if ws.busy:
            ws.message = ("err", t(ws.lang, "busy"))
            yield ws
            return
        try:
            ws.reviewer = check_reviewer(reviewer if reviewer is not None else ws.reviewer)
        except ReviewError:
            ws.intake_error = t(ws.lang, "need_reviewer")
            yield ws
            return
        if ws.pending is None:
            ws.intake_error = t(ws.lang, "need_audio")
            yield ws
            return
        if not self.has_consent(ws) or consent.require(ws.encounter)["recording_source"] != ws.pending.source:
            # also before a retry: every encounter needs its own confirmation
            ws.screen, ws.progress, ws.intake_error = "new", {}, t(ws.lang, "need_consent")
            yield ws
            return
        ws.busy, ws.screen, ws.intake_error, ws.message = True, "processing", None, None
        ws.progress = {"stage": "validate", "step": 1, "waiting": False, "started": time.time(), "error": None}
        yield ws
        result: dict = {}
        pending = ws.pending
        encounter = ws.encounter

        def report(stage: str, info: dict) -> None:
            ws.progress.update(stage=stage, step=info.get("step", ws.progress["step"]),
                               waiting=bool(info.get("waiting")))

        def work() -> None:
            try:
                kwargs = {"engine_factory": self.engine_factory} if self.engine_factory else {}
                result["value"] = run_pipeline(encounter, pending.path, source_kind=pending.source,
                                               display_name=pending.name, settings=PipelineSettings(**ws.settings),
                                               limits=self.limits, progress=report, **kwargs)
            except PipelineError as exc:
                result["error"] = exc
            except Exception as exc:  # never lose an error in the worker thread
                result["error"] = PipelineError(ws.progress.get("stage", "?"), "unexpected_error", str(exc))

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        last = None
        while worker.is_alive():
            worker.join(self.tick)
            snapshot = (ws.progress["stage"], ws.progress["waiting"], int(time.time() - ws.progress["started"]))
            if snapshot != last:
                last = snapshot
                yield ws
        ws.busy = False
        if "error" in result:
            err = result["error"]
            ws.progress["error"] = {"stage": err.stage, "code": err.code, "detail": err.detail}
            yield ws
            return
        self.open_review(ws, encounter.transcript_with_warnings, encounter.processed_audio)
        yield ws

    def back_to_new(self, ws: Workspace) -> None:
        ws.screen, ws.progress = "new", {}

    # =================================================================== review
    def open_review(self, ws: Workspace, transcript_path: Path, audio_path: Path) -> None:
        self.registry.revoke(ws.media_token)
        ws.review = ReviewSession.from_file(transcript_path)
        ws.media_token = self.registry.register(audio_path)
        ws.screen, ws.index, ws.warn_index = "review", 0, 0
        ws.drafts, ws.ticks, ws.message, ws.exported, ws.blockers = {}, {}, None, None, []

    def segment(self, ws: Workspace) -> dict:
        return ws.review.segments[ws.index]

    def required_warnings(self, seg: dict) -> list[dict]:
        ws_ = [w for w in seg["warnings"] if is_blocking(w)]
        return sorted(ws_, key=lambda w: (w.get("review_status", "open") != "open",
                                          {"critical": 0, "warning": 1}.get(w["severity"], 2), w["start"]))

    def open_required(self, seg: dict) -> list[dict]:
        return [w for w in self.required_warnings(seg) if w.get("review_status", "open") == "open"]

    def editor_text(self, ws: Workspace) -> str:
        seg = self.segment(ws)
        return ws.drafts.get(seg["id"], seg["text"])

    def ticked(self, ws: Workspace) -> bool:
        seg = self.segment(ws)
        return ws.ticks.get(seg["id"], seg["review"]["status"] == "reviewed")

    def store_draft(self, ws: Workspace, text: str | None) -> None:
        if ws.review is None or text is None or ws.screen != "review":
            return
        seg = self.segment(ws)
        norm = " ".join(text.split())
        if norm and norm != seg["text"]:
            ws.drafts[seg["id"]] = norm
        else:
            ws.drafts.pop(seg["id"], None)

    def goto(self, ws: Workspace, index: int) -> None:
        ws.index = max(0, min(len(ws.review.segments) - 1, index))
        ws.warn_index, ws.screen = 0, "review"

    def _err(self, ws: Workspace, text: str) -> None:
        ws.message = ("err", text)

    def _ok(self, ws: Workspace, key: str, **v) -> None:
        ws.message = ("ok", t(ws.lang, key, **v))

    def save_next(self, ws: Workspace, text: str | None, checked: bool) -> None:
        seg = self.segment(ws)
        ws.ticks[seg["id"]] = bool(checked)
        edited = False
        norm = " ".join((text or "").split()) if text is not None else seg["text"]
        try:
            if norm != seg["text"]:
                ws.review.edit_segment(seg["id"], norm, ws.reviewer)
                edited = True
            ws.drafts.pop(seg["id"], None)
            still_open = self.open_required(seg)
            if still_open:
                key = "m_reopened" if edited else "m_need_resolve"
                ws.ticks[seg["id"]] = False if edited else bool(checked)
                ws.warn_index = 0
                self._err(ws, t(ws.lang, key, n=len(still_open)))
                return
            if not checked:
                self._err(ws, t(ws.lang, "m_need_check"))
                return
            if seg["review"]["status"] != "reviewed":
                ws.review.mark_segment_reviewed(seg["id"], ws.reviewer)
        except ReviewError as exc:
            ws.drafts[seg["id"]] = norm  # keep what the reviewer typed
            self._err(ws, str(exc))
            return
        ws.message = None
        if ws.index < len(ws.review.segments) - 1:
            self.goto(ws, ws.index + 1)
        else:
            ws.screen = "summary"

    def previous(self, ws: Workspace, text: str | None) -> None:
        self.store_draft(ws, text)
        ws.message = None
        self.goto(ws, ws.index - 1)

    def speaker_action(self, ws: Workspace, role: str) -> None:
        """The clinician decides who said the current unit (doctor / patient / unknown)."""
        seg = self.segment(ws)
        try:
            ws.review.set_segment_speaker(seg["id"], role, ws.reviewer)
            self._ok(ws, "m_speaker")
        except (ReviewError, ValueError) as exc:
            self._err(ws, str(exc))

    def warning_action(self, ws: Workspace, action: str, data: dict) -> None:
        seg = self.segment(ws)
        wid = data.get("warning", "")
        text = data.get("text")
        try:
            if action == "confirm":
                ws.review.confirm_warning(seg["id"], wid, ws.reviewer)
                self._ok(ws, "m_confirmed")
            elif action == "apply":
                self.store_draft(ws, text)
                if seg["id"] in ws.drafts:
                    self._err(ws, t(ws.lang, "m_discard_first"))
                    return
                ws.review.accept_suggestion(seg["id"], wid, int(data.get("index", 0)), ws.reviewer)
                ws.ticks[seg["id"]] = False
                self._ok(ws, "m_applied")
            elif action == "keep":
                ws.review.reject_suggestion(seg["id"], wid, ws.reviewer)
                self._ok(ws, "m_kept")
            elif action == "fixed":
                self.store_draft(ws, text)
                if seg["id"] in ws.drafts:
                    ws.review.edit_segment(seg["id"], ws.drafts.pop(seg["id"]), ws.reviewer)
                    ws.ticks[seg["id"]] = False
                if not seg["corrected"]:
                    self._err(ws, t(ws.lang, "m_need_edit"))
                    return
                ws.review.resolve_corrected_manually(seg["id"], wid, ws.reviewer)
                self._ok(ws, "m_fixed")
            elif action == "dismiss":
                reason = (data.get("reason") or "").strip()
                if len(reason) < 3:
                    self._err(ws, t(ws.lang, "m_need_reason"))
                    return
                ws.review.dismiss_warning(seg["id"], wid, ws.reviewer, reason)
                self._ok(ws, "m_dismissed")
        except (ReviewError, ValueError) as exc:
            self._err(ws, str(exc))
            return
        ws.warn_index = 0  # show the next open item first

    def warn_nav(self, ws: Workspace, step: int) -> None:
        n = len(self.required_warnings(self.segment(ws)))
        ws.warn_index = max(0, min(n - 1, ws.warn_index + step)) if n else 0

    def reset_segment(self, ws: Workspace) -> None:
        seg = self.segment(ws)
        ws.drafts.pop(seg["id"], None)
        try:
            ws.review.reset_segment(seg["id"], ws.reviewer)
            ws.ticks[seg["id"]] = False
            self._ok(ws, "m_reset_done")
        except ReviewError as exc:
            self._err(ws, str(exc))

    def discard_draft(self, ws: Workspace) -> None:
        ws.drafts.pop(self.segment(ws)["id"], None)
        self._ok(ws, "m_discarded")

    # ============================================================ other views
    def show_transcript(self, ws: Workspace, text: str | None) -> None:
        self.store_draft(ws, text)
        ws.screen, ws.message = "transcript", None

    def open_segment(self, ws: Workspace, segment_id: str) -> None:
        ids = [s["id"] for s in ws.review.segments]
        if segment_id in ids:
            self.goto(ws, ids.index(segment_id))
            if ws.drafts.get(segment_id):
                ws.message = ("info", t(ws.lang, "m_draft_kept"))

    def show_summary(self, ws: Workspace, text: str | None) -> None:
        self.store_draft(ws, text)
        ws.screen, ws.message, ws.blockers = "summary", None, []

    def summary_counts(self, ws: Workspace) -> dict:
        p = ws.review.progress()
        return {"reviewed": p["reviewed_segments"], "total": p["total_segments"],
                "corrected": p["corrected_segments"], "confirmations": p["remaining_confirmations"],
                "critical": p["unresolved_critical"], "drafts": len(ws.drafts)}

    def next_attention(self, ws: Workspace) -> int | None:
        for i, seg in enumerate(ws.review.segments):
            if seg["id"] in ws.drafts or self.open_required(seg) or seg["review"]["status"] != "reviewed":
                return i
        return None

    def goto_next_attention(self, ws: Workspace) -> None:
        i = self.next_attention(ws)
        if i is not None:
            self.goto(ws, i)
            ws.message = None

    def approve_and_export(self, ws: Workspace, reviewer: str | None, attested: bool) -> None:
        ws.blockers = []
        if ws.drafts:
            ws.blockers.append(t(ws.lang, "s_unsaved") + f": {len(ws.drafts)}")
        try:
            check_reviewer(reviewer)
        except ReviewError as exc:
            ws.blockers.append(str(exc))
        if ws.blockers:
            return
        try:
            if not ws.review.is_approved:
                approve(ws.review, reviewer, attestation_confirmed=bool(attested))
            transcript_path, handoff_path = export_approved(ws.review)
        except ApprovalError as exc:
            ws.blockers = list(exc.blockers)
            return
        except (ReviewError, FileExistsError) as exc:
            ws.blockers = [str(exc)]
            return
        ws.reviewer = reviewer.strip()
        ws.exported = {"transcript": _rel(transcript_path), "handoff": _rel(handoff_path),
                       "folder": _rel(Path(transcript_path).parent)}
        ws.screen = "done"

    def request_new(self, ws: Workspace, text: str | None) -> None:
        self.store_draft(ws, text)
        if ws.review is not None and ws.screen != "done" and (ws.drafts or ws.review.transcript["review_status"] == "in_review"):
            ws.confirm_new = True
            return
        self.reset(ws)

    def reset(self, ws: Workspace) -> None:
        """New encounter: progress is saved as a review draft first; recordings are never deleted."""
        if ws.review is not None and ws.review.transcript["review_status"] == "in_review":
            try:
                export_review(ws.review)
            except (ReviewError, FileExistsError):
                pass
        self.registry.revoke(ws.media_token)
        self._drop_pending(ws)
        fresh = self.new_workspace(ws.lang)
        fresh.reviewer, fresh.settings = ws.reviewer, dict(ws.settings)
        ws.__dict__.update(fresh.__dict__)

    # ======================================================== dispatcher
    def dispatch(self, ws: Workspace, action: str, data: dict) -> None:
        """Every click from the pages arrives here (start/retry run through start())."""
        text = data.get("text")
        if action == "consent":
            self.set_consent(ws, data.get("value") == "true")
        elif action == "mode":
            self._drop_pending(ws)
            self._end_consent(ws, "source_changed")
            ws.input_mode = "upload" if data.get("value") == "upload" else "record"
        elif action == "setting":
            self.update_setting(ws, data.get("key", ""), data.get("value", ""))
        elif action == "demo":
            self.choose_demo(ws, data.get("value", ""))
        elif action == "remove_audio":
            self.clear_audio(ws)
        elif action == "reviewer":
            ws.reviewer = (data.get("value") or "").strip()
        elif action == "back":
            self.back_to_new(ws)
        elif ws.review is None:
            return
        elif action == "save_next":
            self.save_next(ws, text, bool(data.get("checked")))
        elif action == "prev":
            self.previous(ws, text)
        elif action in ("confirm", "apply", "keep", "fixed", "dismiss"):
            self.warning_action(ws, action, data)
        elif action == "speaker":
            self.speaker_action(ws, data.get("value", ""))
        elif action == "warn_nav":
            self.store_draft(ws, text)
            self.warn_nav(ws, int(data.get("value", 0)))
        elif action == "reset":
            self.reset_segment(ws)
        elif action == "discard":
            self.discard_draft(ws)
        elif action == "transcript":
            self.show_transcript(ws, text)
        elif action == "filter":
            ws.filter_attention = not ws.filter_attention
        elif action == "open":
            self.open_segment(ws, data.get("value", ""))
        elif action == "to_review":
            ws.screen, ws.message = "review", None
        elif action == "summary":
            self.show_summary(ws, text)
        elif action == "next_attention":
            self.goto_next_attention(ws)
        elif action == "approve":
            self.approve_and_export(ws, data.get("reviewer"), bool(data.get("attest")))
        elif action == "new":
            self.request_new(ws, text)
        elif action == "new_cancel":
            ws.confirm_new = False
        elif action == "new_confirm":
            self.reset(ws)


def _rel(p: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(ROOT))
    except ValueError:
        return str(p)
