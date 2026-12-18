"""Transcript screen (Person 1) for the team Streamlit shell: ``render(ctx)``.

Consent -> recording or upload -> background Whisper + medical guardrails -> segment-by-segment
clinician review -> explicit transcript approval -> ``Orchestrator.start`` (hand-off).
All rules live in ``transcription/review_flow.py`` and ``transcription/review/``;
this module only draws and wires callbacks. Strings come from the ``review``
namespace of ``i18n/*.json``. Transcript text is rendered as escaped Markdown or
plain text, never as HTML. The only HTML is this module's static CSS.
"""
from __future__ import annotations

import base64
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
_TRANSCRIPTION = str(ROOT / "transcription")
if _TRANSCRIPTION not in sys.path:
    sys.path.insert(0, _TRANSCRIPTION)

import review_flow as rf  # noqa: E402
from consent import ConsentError  # noqa: E402
from jobs import RUNNING  # noqa: E402
from recorder import UPLOAD_EXTENSIONS  # noqa: E402
from review import AudioError, AudioSource  # noqa: E402
from sample_recordings import discover  # noqa: E402
from ui.layout import KEY_ENCOUNTER, ScreenContext, blocked_message  # noqa: E402

WS_KEY = "review_ws"
SOURCE_OF = {"record": "microphone", "upload": "upload", "demo": "demo"}
UPLOAD_TYPES = list(UPLOAD_EXTENSIONS)  # the backend list: the two can not drift apart
_MD_ESCAPE = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$:=&])")
# Security audit (2026-12-18): 32 MB so that every processed recording (600 s x 16 kHz x 16 bit = 19.2 MB) stays
# inside the page; only originals above this (uploads up to 200 MB) still use Streamlit's /media/ player.
EMBED_LIMIT = 32 * 1024 * 1024
MIME = ((b"RIFF", "audio/wav"), (b"fLaC", "audio/flac"), (b"OggS", "audio/ogg"), (b"\x1aE\xdf\xa3", "audio/webm"),
        (b"ID3", "audio/mpeg"), (b"\xff", "audio/mpeg"))
MARK = {  # highlight kind -> Streamlit Markdown colour directive
    "check": "red-background", "allergy": "red", "negation": "violet", "value": "orange",
    "medication": "blue-background", "term": "blue", "unclear": "gray-background",
}
CSS = """
<style>
.st-key-rv_root [data-testid="stVerticalBlock"] { gap: 0.55rem; }
.st-key-rv_text p { font-size: 1.15rem; line-height: 1.9; unicode-bidi: plaintext; text-align: start; }
.st-key-rv_root textarea { unicode-bidi: plaintext; text-align: start; font-size: 1.05rem; line-height: 1.7; }
.st-key-rv_list p { unicode-bidi: plaintext; text-align: start; margin-bottom: 0.1rem; }
.st-key-rv_root [data-testid="stMetricValue"] { font-size: 1.6rem; }
.st-key-rv_root audio { width: 100%; }
</style>
"""


# Page chrome and the sidebar are styled ONLY by the team shell (ui/layout.page_css), the same on every page.
# This screen used to patch the RTL sidebar here, so the sidebar behaved differently on this page than on the
# others (it collapsed into a narrow column over the audit log page); the cause is now fixed in page_css.
SHELL_CSS = """
[data-testid="stCaptionContainer"] p { unicode-bidi: plaintext; }
"""
SHELL_CSS_RTL = """
.st-key-rv_root [data-testid="stProgressBarTrack"] { transform: scaleX(-1); }  /* progress fills from the right */
/* the open list of a select box is drawn outside the page content, so it does not get the page's direction */
[role="listbox"] [role="option"] { direction: rtl; text-align: right; }
"""


def shell_css(direction: str) -> str:
    """Static CSS for the sidebar and page chrome. Only the whitelisted direction selects a variant."""
    if direction not in ("rtl", "ltr"):
        raise ValueError("direction must be 'rtl' or 'ltr'")
    return f"<style>{SHELL_CSS}{SHELL_CSS_RTL if direction == 'rtl' else ''}</style>"


def md(text: str) -> str:
    """Escape untrusted text for Markdown without truncating it (no HTML, no LaTeX, no shortcodes)."""
    return _MD_ESCAPE.sub(r"\\\1", " ".join(str(text).split()))


def highlighted(seg: dict) -> str:
    parts = []
    for token, kind in rf.marked_tokens(seg):
        parts.append(f":{MARK[kind]}[{md(token)}]" if kind else md(token))
    return " ".join(parts)


def clock(seconds: float) -> str:
    m, s = divmod(max(0.0, float(seconds)), 60)
    return f"{int(m):02d}:{s:04.1f}"


def span(start: float, end: float) -> str:
    """Time range kept left-to-right inside RTL text (Unicode isolate)."""
    return f"\u2066{clock(start)}–{clock(end)}\u2069"


def player(st: Any, data: bytes) -> None:
    """Audio inside the page itself. st.audio would publish it under /media/<hash>, an address that every other
    browser session can open; a data URI has no address. Very large files still need st.audio."""
    if len(data) > EMBED_LIMIT:
        st.audio(data)
        return
    mime = next((m for magic, m in MIME if data.startswith(magic)), "audio/mp4")  # fixed values only
    st.html(f'<audio controls preload="metadata" style="width:100%;height:40px;display:block" '
            f'src="data:{mime};base64,{base64.b64encode(data).decode("ascii")}"></audio>')


def wav_bytes(rate: int, samples: Any) -> bytes:
    import io
    import wave
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(samples.astype("<i2").tobytes())
    return out.getvalue()


def _snake(code: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", code).lower()


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def render(ctx: ScreenContext) -> None:
    import streamlit as st

    st.markdown(CSS + shell_css(ctx.tr.direction), unsafe_allow_html=True)  # static, contains no data
    ws = ctx.state.get(WS_KEY)
    if not isinstance(ws, rf.ReviewWorkspace):
        ws = ctx.state[WS_KEY] = rf.ReviewWorkspace()
    screen = _Screen(st, ctx, ws)
    with st.container(key="rv_root"):
        screen.draw()


class _Screen:
    def __init__(self, st: Any, ctx: ScreenContext, ws: rf.ReviewWorkspace) -> None:
        self.st, self.ctx, self.ws = st, ctx, ws
        self.flow = rf.ReviewFlow(ctx.audit, ctx.orchestrator)

    def T(self, key: str, **params: Any) -> str:
        return self.ctx.tr.t(f"review.{key}", **params)

    @property
    def actor(self) -> str:
        return self.ctx.doctor_id

    # ------------------------------------------------------------------ dispatch
    def draw(self) -> None:
        st, ws, enc = self.st, self.ws, self.ctx.encounter
        if enc is not None and not (ws.phase == "handed_off" and ws.encounter_id == enc.encounter_id):
            return self.view_foreign(enc)
        if enc is None and ws.phase == "handed_off":  # the shell no longer holds our encounter
            self.ws = self.ctx.state[WS_KEY] = rf.ReviewWorkspace(settings=ws.settings)
        self.flow.refresh(self.ws)
        {"new": self.view_new, "processing": self.view_processing, "failed": self.view_failed,
         "review": self.view_review, "handed_off": self.view_done, "withdrawn": self.view_withdrawn}[self.ws.phase]()

    def feedback(self) -> None:
        fb, self.ws.feedback = self.ws.feedback, None
        if fb is None:
            return
        text = self.T(f"msg.{fb.code}", **fb.params)
        if fb.level == "success":
            self.st.toast(text)
        else:
            getattr(self.st, fb.level)(text)

    # ------------------------------------------------------------------ 1. new encounter
    def view_new(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        st.subheader(T("new_title"))
        left, right = st.columns([3, 2], gap="large")
        with left:
            mode = st.segmented_control(T("source_label"), ["record", "upload", "demo"], key="rv_mode",
                                        format_func=lambda m: T(f"source_{m}"), default="record",
                                        label_visibility="collapsed", on_change=self.on_release, args=("source_changed",))
            data = None
            if mode == "demo":
                data = self.sample_picker()
            agreed = mode is not None and self.flow.consent_problem(ws, SOURCE_OF[mode]) is None
            self.consent_box(mode, agreed)
            if mode in ("record", "upload"):
                if agreed:
                    data = self.capture(mode)
                else:  # the recorder does not exist on the page before the confirmation
                    st.caption(T("consent.first"))
            st.caption(T("synthetic_only"))
        with right:
            s = ws.settings
            with st.popover(T("settings"), use_container_width=True):
                self.settings_panel()
            st.caption(" · ".join((T(f"lang_{s.language}"), T(f"model_{s.model.replace('-', '_')}"),
                                   T(f"device_{s.device}"))))
            st.caption(T("reviewer_as", doctor=self.actor))
            st.button(T("start"), type="primary", key="rv_start", disabled=data is None or not agreed,
                      on_click=self.on_start, args=(mode,), use_container_width=True)
            self.feedback()

    def sample_picker(self) -> str | None:
        """Complete synthetic or role-played visits found on this computer. Choosing another one ends the consent."""
        st, ws, T, ui = self.st, self.ws, self.T, self.ctx.tr.lang
        samples = {s.id: s for s in discover()[0]}
        if not samples:
            st.info(T("sample.none"))
            return None
        if st.session_state.get("rv_demo") not in samples:  # first visit, or the folder has gone
            st.session_state["rv_demo"] = next(iter(samples))
        # U+2068/U+2069 keep each part in its own direction (Arabic or Hebrew titles next to the length)
        choice = st.selectbox(
            T("demo_label"), list(samples), key="rv_demo", on_change=self.on_release, args=("recording_replaced",),
            format_func=lambda i: " · ".join(f"\u2068{p}\u2069" for p in (
                T(f"lang_{samples[i].language}"), samples[i].title(ui), samples[i].clock,
                T(f"sample.{samples[i].origin}"))))
        s = samples[choice]
        st.audio(str(s.path))  # never a patient: discover() offers stated synthetic or role-played recordings only
        st.caption(T(f"sample.{s.origin}_note") + (" " + T("sample.credit", source=s.credit) if s.credit else ""))
        if ws.settings.language not in ("auto", s.language):
            st.warning(T("sample.language_differs", set=T(f"lang_{ws.settings.language}"),
                         rec=T(f"lang_{s.language}")))
        return choice

    def consent_box(self, mode: str | None, agreed: bool) -> None:
        st, T = self.st, self.T
        st.session_state["rv_consent"] = agreed  # the stored record decides, not the widget
        with st.container(border=True, key="rv_consent_box"):
            if not agreed:
                st.markdown(f"**{T('consent.title')}** {T('consent.notice')}")
            st.checkbox(T("consent.confirm"), key="rv_consent", on_change=self.on_consent, args=(mode,),
                        disabled=mode is None, help=T("consent.notice") if agreed else None)
            if not agreed:
                st.caption(T("consent.limits"))

    def capture(self, mode: str) -> Path | None:
        """Recorder or uploader; once there is a recording, its playback instead. A replacement starts with
        "Discard" and a new confirmation, so one consent never covers a second recording. The recording is kept
        in the workspace's private temporary file: page changes and reruns do not lose it."""
        st, T = self.st, self.T
        staged = self.ws.staged
        if staged is None:
            if mode == "upload":
                st.file_uploader(T("upload_label"), type=UPLOAD_TYPES, key="rv_upload", on_change=self.on_captured,
                                 args=("rv_upload",))
            else:
                st.audio_input(T("record_label"), key="rv_mic", on_change=self.on_captured, args=("rv_mic",))
                st.caption(T("mic_help"))
            return None
        st.caption(T("recording_ready"))
        player(st, staged.read_bytes())
        st.button(T("discard_recording"), key="rv_discard", on_click=self.on_release, args=("recording_discarded",))
        return staged

    def on_captured(self, key: str) -> None:
        widget = self.st.session_state.get(key)
        if widget is None:
            return
        try:
            self.flow.stage_bytes(self.ws, widget.getvalue(), getattr(widget, "name", None) if key == "rv_upload" else None)
        except ConsentError as exc:
            self.ws.feedback = rf.Feedback("error", exc.code)

    def on_consent(self, mode: str | None) -> None:
        if self.st.session_state.get("rv_consent") and mode is not None:
            self.ws.feedback = self.flow.confirm_consent(self.ws, SOURCE_OF[mode], self.actor, self.ctx.tr.lang)
        else:
            self.on_release("consent_unticked")

    def on_release(self, reason: str) -> None:
        self.flow.release_consent(self.ws, self.actor, reason)
        for key in ("rv_upload", "rv_mic"):
            self.st.session_state.pop(key, None)

    def on_withdraw(self) -> None:
        self.ws.feedback = self.flow.withdraw_consent(self.ws, self.actor)
        if self.ws.phase == "withdrawn" and self.ctx.encounter is not None:
            self.ctx.state[KEY_ENCOUNTER] = None  # this session stops showing the handed-over transcript

    def withdraw_control(self) -> None:
        with self.st.popover(self.T("consent.withdraw")):
            self.st.caption(self.T("consent.withdraw_note"))
            self.st.button(self.T("consent.withdraw_confirm"), key="rv_withdraw", on_click=self.on_withdraw)

    def view_withdrawn(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        st.subheader(T("consent.withdrawn_title"))
        self.feedback()
        job = self.flow.jobs.get(ws.encounter_id)
        if job is not None and job.status == RUNNING:
            st.info(T("consent.still_running"))
        st.caption(T("consent.kept"))
        st.button(T("new_encounter"), key="rv_new_withdrawn", on_click=self.on_reset)

    def settings_panel(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        s = ws.settings
        lang = st.selectbox(T("set_language"), list(rf.LANGUAGE_CHOICES), key="rv_set_language",
                            index=list(rf.LANGUAGE_CHOICES).index(s.language), format_func=lambda c: T(f"lang_{c}"))
        models = ["turbo", "large-v3"]
        model = st.selectbox(T("set_model"), models, key="rv_set_model", index=models.index(s.model),
                             format_func=lambda m: T(f"model_{m.replace('-', '_')}")
                             + ("" if rf.model_available(m) else " · " + T("model_not_downloaded")))
        devices = ["auto", "mps", "cpu"]
        device = st.selectbox(T("set_device"), devices, key="rv_set_device", index=devices.index(s.device),
                              format_func=lambda d: T(f"device_{d}"))
        self.flow.update_settings(ws, language=lang, model=model, device=device)

    def on_start(self, mode: str) -> None:
        st, ws = self.st, self.ws
        if mode == "demo":
            sample = next((s for s in discover()[0] if s.id == st.session_state.get("rv_demo")), None)
            if sample is None:  # removed or changed since the page was shown
                ws.feedback = rf.Feedback("error", "no_audio")
                return
            source, kind, name = sample.path, "demo", None
        else:
            if ws.staged is None:
                ws.feedback = rf.Feedback("error", "no_audio")
                return
            source, kind, name = ws.staged, SOURCE_OF[mode], ws.staged_name
        ws.feedback = self.flow.start(ws, Path(source), kind=kind, actor=self.actor, display_name=name)

    # ------------------------------------------------------------------ 2. processing
    def view_processing(self) -> None:
        st, T = self.st, self.T
        st.subheader(T("processing_title"))

        @st.fragment(run_every=1.0)
        def progress() -> None:
            job = self.flow.job(self.ws)
            if job is None or job.status != RUNNING:
                st.rerun(scope="app")
                return
            done, total, stage = rf.stage_progress(job)
            label = T("stage_wait") if job.waiting else T(f"stage_{stage}")
            st.progress(done / total, text=label)
            st.caption(T("step_of", i=min(done + 1, total), n=total) + " · " + T("elapsed", s=int(job.elapsed)))
            if job.slow:
                st.warning(T("msg.slow"))

        progress()
        st.caption(T("processing_note"))
        self.withdraw_control()

    def view_failed(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        stage, code = ws.error or ("", "generic")
        key = f"err.{_snake(code)}"
        st.error(T(key) if self.ctx.tr.has(f"review.{key}") else T("err.generic"))
        if code == "ModelLoadError":
            st.caption(T("model_help"))
        st.button(T("back"), key="rv_back", on_click=self.on_reset)

    # ------------------------------------------------------------------ 3. review
    def drafts(self) -> dict[str, str]:
        return self.ws.pending_drafts()

    def view_review(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        s = ws.session
        info = rf.summary(s)
        st.session_state["rv_view_switch"] = ws.view  # set before the widget exists in this run
        head = st.columns([5, 4, 3], vertical_alignment="center")
        with head[0]:
            views = ["segment", "speakers", "transcript", "summary"] if "speakers" in s.transcript \
                else ["segment", "transcript", "summary"]
            st.segmented_control(T("view_label"), views, key="rv_view_switch",
                                 format_func=lambda v: T(f"view_{v}"), label_visibility="collapsed",
                                 on_change=self.on_view)
        with head[1]:
            st.progress(info["reviewed"] / max(1, info["total"]),
                        text=T("reviewed_of", i=info["reviewed"], n=info["total"]))
        with head[2]:
            with st.popover(T("more"), use_container_width=True):
                player(st, ws.encounter.processed_audio.read_bytes())
                st.caption(T("full_recording"))
                st.button(T("new_encounter"), key="rv_new_confirm", on_click=self.on_reset)
                st.caption(T("new_encounter_note"))
                st.button(T("consent.withdraw_confirm"), key="rv_withdraw", on_click=self.on_withdraw)
                st.caption(T("consent.withdraw_note"))
        if ws.notes:
            st.caption("⚠ " + " ".join(T(f"note.{code}") for code in ws.notes))
        if s.is_approved:  # approved but the hand-off failed: show why and allow a retry
            st.error(self.T("msg.handoff_failed") + " " + blocked_message(self.ctx.tr, ws.handoff_reasons))
            st.button(T("retry_handoff"), type="primary", key="rv_retry", on_click=self.on_retry)
            return
        views = {"segment": self.view_segment, "transcript": self.view_transcript, "summary": self.view_summary,
                 "speakers": self.view_speakers}
        views.get(ws.view, self.view_segment)()

    def on_view(self) -> None:
        view = self.st.session_state.get("rv_view_switch")
        if view in ("segment", "speakers", "transcript", "summary"):
            self.ws.view = view

    def view_segment(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        s, seg = ws.session, ws.segment
        sid, eid = seg["id"], ws.encounter_id
        text_key, edit_key, ok_key = f"rv_text_{eid}_{sid}", f"rv_edit_{eid}_{sid}", f"rv_ok_{eid}_{sid}"
        draft = sid in ws.pending_drafts()
        status = T("status_reviewed") if seg["review"]["status"] == "reviewed" else T("status_open")

        main, side = st.columns([3, 2], gap="large")
        with main:
            st.markdown(f"**{T('segment_of', i=ws.index + 1, n=len(s.segments))}** · "
                        f"{span(seg['start'], seg['end'])} · {status}"
                        + (f" · :orange[{T('unsaved')}]" if draft else "")
                        + (f" · :blue[{T('corrected')}]" if seg["corrected"] else ""))
            self.segment_audio(seg)
            with st.container(key="rv_text"):
                st.markdown(highlighted(seg))
            edit = st.toggle(T("edit_text"), key=edit_key)
            if edit or draft:
                # ws.drafts is the source of truth: Streamlit drops or resets widget values while a
                # widget is not drawn (other view, other page), so the editor is re-filled from it.
                st.session_state[text_key] = ws.drafts.get(sid, seg["text"])
                st.text_area(T("correction_label"), key=text_key, height=110, label_visibility="collapsed",
                             on_change=self.on_text, args=(sid,))
                if seg["corrected"]:
                    st.caption(T("original_text") + ": " + md(seg["original_text"]))
            st.checkbox(T("verified"), key=ok_key)
            self.feedback()
            nav = st.columns([1, 1, 2])
            nav[0].button(T("previous"), key="rv_prev", disabled=ws.index == 0,
                          on_click=self.flow.go, args=(ws, ws.index - 1), use_container_width=True)
            nav[1].button(T("reset"), key="rv_reset", disabled=not (seg["corrected"] or draft),
                          on_click=self.on_reset_segment, args=(sid,), use_container_width=True)
            nav[2].button(T("save_next"), type="primary", key="rv_save",
                          on_click=self.on_save, args=(sid,), use_container_width=True)
        with side:
            self.speaker_card(seg)
            self.warning_panel(seg, draft)

    def segment_audio(self, seg: dict) -> None:
        try:
            rate, samples = self.audio_source().extract_segment(seg, pad=0.15)
        except AudioError:
            self.st.caption(self.T("audio_unavailable"))
            return
        player(self.st, wav_bytes(rate, samples))

    def audio_source(self) -> AudioSource:
        cache = self.st.session_state.setdefault("rv_audio_cache", {})
        path = str(self.ws.encounter.processed_audio)
        if path not in cache:
            cache.clear()
            cache[path] = AudioSource.open(path)
        return cache[path]

    def warning_panel(self, seg: dict, draft: bool) -> None:
        st, T = self.st, self.T
        required = rf.open_required(seg)
        resolved = [w for w in seg["warnings"] if w.get("source") == "guardrails"
                    and w.get("review_status", "open") != "open"]
        if not required:
            st.success(T("no_required"))
        else:
            k = f"rv_w_{self.ws.encounter_id}_{seg['id']}"
            idx = min(st.session_state.get(k, 0), len(required) - 1)
            w = required[idx]
            with st.container(border=True):
                kind = rf.warning_kind(w)
                badge = "red" if w["severity"] == "critical" else "orange"
                top = st.columns([4, 2], vertical_alignment="center")
                top[0].markdown(f"**{T('w.' + kind)}**")
                top[1].badge(T(f"sev_{w['severity']}"), color=badge)
                st.markdown(f"“{md(w['text'])}” — {T('e.' + kind)}")
                sugg = w.get("suggestions") or []
                if sugg:
                    try:
                        target, repl = self.ws.session.suggestion_replacement(seg["id"], w["id"], 0)
                        st.markdown(T("suggestion", old=md(target), new=md(repl)))  # transcript text: escaped
                    except Exception:
                        sugg = []
                cols = st.columns(2)
                if kind in ("no_voice", "repeat", "no_time"):
                    cols[0].button(T("not_speech"), key=f"rv_nospeech_{w['id']}", type="primary",
                                   on_click=self.on_non_speech, args=(seg["id"],), use_container_width=True)
                    cols[1].button(T("i_hear_it"), key=f"rv_keep_{w['id']}", on_click=self.on_keep,
                                   args=(seg["id"], w["id"]), use_container_width=True)
                elif sugg:
                    cols[0].button(T("apply"), key=f"rv_apply_{w['id']}", on_click=self.on_apply,
                                   args=(seg["id"], w["id"], draft), use_container_width=True)
                    cols[1].button(T("keep"), key=f"rv_keep_{w['id']}", on_click=self.on_keep,
                                   args=(seg["id"], w["id"]), use_container_width=True)
                else:
                    cols[0].button(T("confirm"), key=f"rv_keep_{w['id']}", type="primary", on_click=self.on_keep,
                                   args=(seg["id"], w["id"]), use_container_width=True)
                    if seg["corrected"]:
                        cols[1].button(T("fixed"), key=f"rv_fixed_{w['id']}", on_click=self.on_fixed,
                                       args=(seg["id"], w["id"]), use_container_width=True)
                with st.popover(T("dismiss"), use_container_width=True):
                    st.text_input(T("dismiss_reason"), key=f"rv_reason_{w['id']}")
                    st.button(T("dismiss_confirm"), key=f"rv_dismiss_{w['id']}", on_click=self.on_dismiss,
                              args=(seg["id"], w["id"]))
            if len(required) > 1:
                pager = st.columns([1, 2, 1], vertical_alignment="center")
                pager[0].button("‹", key="rv_wprev", disabled=idx == 0, on_click=self._set, args=(k, idx - 1))
                pager[1].caption(T("w_count", i=idx + 1, n=len(required)))
                pager[2].button("›", key="rv_wnext", disabled=idx >= len(required) - 1,
                                on_click=self._set, args=(k, idx + 1))
        if resolved:
            st.caption(T("resolved_n", n=len(resolved)))

    # ------------------------------------------------------------- speakers
    ROLES = ("doctor", "patient", "unknown")

    def role_label(self, role: str) -> str:
        return self.T(f"spk.role_{role}")

    def speaker_tag(self, seg: dict) -> str:
        sp = seg["speaker"]
        if sp["status"] in ("confirmed", "corrected"):
            return f":green[{self.role_label(sp['role'])}]"
        if sp["status"] == "proposed":
            return f":gray[{self.role_label(sp['proposed_role'])}?]" if sp["proposed_role"] != "unknown" else f":gray[{sp['cluster']}?]"
        return f":orange[{self.T('spk.choose')}]"

    def speaker_card(self, seg: dict) -> None:
        sp = seg.get("speaker")
        if not sp or not seg["text"].strip():
            return
        st, T, sid, eid = self.st, self.T, seg["id"], self.ws.encounter_id
        with st.container(border=True, key=f"rv_spkcard_{sid}"):
            parts = [f"**{T('spk.title')}**"]
            if sp["cluster"]:
                parts.append(T("spk.voice", v=sp["cluster"]))
            if sp["proposed_role"] != "unknown":
                parts.append(T("spk.proposed", role=self.role_label(sp["proposed_role"])))
            st.markdown(" · ".join(parts))
            colour = {"confirmed": "green", "corrected": "green", "proposed": "gray"}.get(sp["status"], "orange")
            st.caption(f":{colour}[{T('spk.status_' + sp['status'], role=self.role_label(sp['role']))}]")
            if "overlap_hint" in sp:
                st.caption(f":orange[{T('spk.overlap_hint')}]")
            if len(sp.get("clusters") or []) > 1:
                st.caption(T("spk.several", voices=", ".join(c["cluster"] for c in sp["clusters"])))
            key = f"rv_spk_{eid}_{sid}"
            current = sp["role"] if sp["status"] in ("confirmed", "corrected") else (
                sp["proposed_role"] if sp["proposed_role"] != "unknown" else None)
            if key not in st.session_state or st.session_state.get(key + "_for") != (sp["status"], sp["role"]):
                st.session_state[key] = current
                st.session_state[key + "_for"] = (sp["status"], sp["role"])
            st.segmented_control(T("spk.who"), self.ROLES, key=key, format_func=self.role_label)
            st.button(T("spk.set"), key=f"rv_spkset_{sid}", on_click=self.on_segment_speaker, args=(sid, key),
                      type="primary" if rf.speaker_needs_decision(seg) else "secondary")

    def view_speakers(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        sp = ws.session.transcript["speakers"]
        d, roles = sp["diarization"], sp["roles"]["status"]
        if d["status"] != "ok":
            st.info(T("spk.unavailable"))
        elif roles == "no_two_main_speakers":
            st.warning(T("spk.not_separated"))
        elif roles == "roles_uncertain":
            st.info(T("spk.roles_uncertain"))
        if (d.get("close_voices") or {}).get("accepted"):
            st.warning(T("spk.close_voices"))
        if d.get("overlap_hints"):
            st.info(T("spk.hints", n=d["overlap_hints"]))
        st.caption(T("spk.panel_intro"))
        self.feedback()
        segs = ws.session.segments
        for c in sp["clusters"]:
            own = [s for s in segs if (s.get("speaker") or {}).get("cluster") == c["id"] and s["text"].strip()]
            with st.container(border=True, key=f"rv_voice_{c['id']}"):
                head = st.columns([3, 4], vertical_alignment="center")
                head[0].markdown(f"**{T('spk.voice', v=c['id'])}** · {clock(c['seconds'])}"
                                 + (f" · :orange[{T('spk.additional')}]" if c["kind"] == "additional" else ""))
                e = c.get("evidence") or {}
                head[1].caption(T("spk.evidence", q=e.get("questions", 0), d=e.get("doctor", 0), p=e.get("patient", 0))
                                + (" · " + T("spk.proposed", role=self.role_label(c["proposed_role"]))
                                   if c["proposed_role"] != "unknown" else ""))
                sample = max((s for s in own if s["speaker"]["status"] in ("proposed", "confirmed", "corrected")),
                             key=lambda s: min(s["end"] - s["start"], 8.0), default=None)
                if sample is not None:
                    self.segment_audio(sample)
                    st.caption(T("spk.sample", text=md(sample["text"][:140])))
                key = f"rv_voice_role_{ws.encounter_id}_{c['id']}"
                if key not in st.session_state or st.session_state.get(key + "_for") != (c["role_status"], c["role"]):
                    st.session_state[key] = c["role"] if c["role_status"] != "proposed" else (
                        c["proposed_role"] if c["proposed_role"] != "unknown" else None)
                    st.session_state[key + "_for"] = (c["role_status"], c["role"])
                row = st.columns([4, 2], vertical_alignment="bottom")
                row[0].segmented_control(T("spk.who_voice"), self.ROLES, key=key, format_func=self.role_label)
                row[1].button(T("spk.apply_voice"), key=f"rv_voiceset_{c['id']}", on_click=self.on_voice_role,
                              args=(c["id"], key), use_container_width=True,
                              type="primary" if c["role_status"] == "proposed" else "secondary")
                pending = sum(1 for s in own if s["speaker"]["status"] == "proposed")
                flagged = sum(1 for s in own if rf.speaker_needs_decision(s))
                st.caption(T("spk.voice_state", n=len(own), pending=pending, flagged=flagged,
                             decided=T("spk.decided", role=self.role_label(c["role"])) if c["role_status"] != "proposed" else ""))
        left = sum(1 for s in segs if rf.speaker_needs_decision(s))
        if left:
            st.warning(T("spk.left", n=left))
            st.button(T("next_item"), key="rv_spk_next", on_click=self.on_next_item)

    def on_voice_role(self, cluster_id: str, key: str) -> None:
        role = self.st.session_state.get(key)
        if role not in self.ROLES:
            self.ws.feedback = rf.Feedback("warning", "choose_speaker")
            return
        self.ws.feedback = self.flow.set_speaker_role(self.ws, cluster_id, role, self.actor) or rf.Feedback(
            "success", "speaker_set")

    def on_segment_speaker(self, sid: str, key: str) -> None:
        role = self.st.session_state.get(key)
        if role not in self.ROLES:
            self.ws.feedback = rf.Feedback("warning", "choose_speaker")
            return
        self.ws.feedback = self.flow.set_segment_speaker(self.ws, sid, role, self.actor) or rf.Feedback(
            "success", "speaker_set")

    def legend(self) -> None:
        self.st.caption(" ".join(f":{colour}[{self.T('hl_' + kind)}]" for kind, colour in MARK.items()))

    def view_transcript(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        with st.container(height=220, key="rv_list"):
            for i, seg in enumerate(ws.session.segments):
                row = st.columns([2, 12, 2], vertical_alignment="center")
                mark = "✓" if seg["review"]["status"] == "reviewed" else ("!" if rf.open_required(seg) else "·")
                row[0].caption(f"{mark} {clock(seg['start'])}" + (f" · {self.speaker_tag(seg)}" if seg.get("speaker") else ""))
                row[1].markdown(highlighted(seg))
                row[2].button(T("open"), key=f"rv_open_{seg['id']}", on_click=self.flow.go, args=(ws, i))
        self.legend()

    def view_summary(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        info = rf.summary(ws.session)
        cols = st.columns(4)
        cols[0].metric(T("m_reviewed"), f"{info['reviewed']}/{info['total']}")
        cols[1].metric(T("m_corrected"), info["corrected"])
        cols[2].metric(T("m_open"), info["open_required"])
        cols[3].metric(T("m_resolved"), info["resolved"])
        blockers = self.flow.blockers(ws, self.actor, bool(self.drafts()))
        self.feedback()
        if blockers:
            st.warning(T("not_ready") + " " + " · ".join(T(f"block.{c}", **p) for c, p in blockers))
            st.button(T("next_item"), type="primary", key="rv_next_item", on_click=self.on_next_item)
            return
        st.checkbox(T("attest"), key="rv_attest")
        st.caption(T("approval_scope") + " " + T("reviewer_as", doctor=self.actor))
        st.button(T("approve"), type="primary", key="rv_approve", on_click=self.on_approve)

    # ------------------------------------------------------------------ 4. done
    def view_done(self) -> None:
        st, ws, T = self.st, self.ws, self.T
        top = st.columns([6, 2], vertical_alignment="center")
        top[0].success(T("done_title") + " " + T("done_next"))
        top[1].button(T("new_encounter"), key="rv_new_done", on_click=self.on_reset, use_container_width=True)
        self.withdraw_control()
        with st.container(height=220, key="rv_list"):
            for seg in ws.session.segments:
                row = st.columns([2, 14], vertical_alignment="center")
                row[0].caption(clock(seg["start"]) + (" ✎" if seg["corrected"] else ""))
                row[1].markdown(highlighted(seg))

    def view_foreign(self, enc: Any) -> None:
        """An encounter this screen did not create (or created in another session): read-only."""
        st, T = self.st, self.T
        st.info(T("foreign"))
        with st.container(height=300, key="rv_list"):
            for seg in (enc.transcript or {}).get("segments", []):
                st.text(f"{clock(seg['start'])}  {seg['text']}")
        st.button(T("new_encounter"), key="rv_new_foreign", on_click=self.on_reset)

    # ------------------------------------------------------------------ callbacks
    @staticmethod
    def _set(key: str, value: Any) -> None:
        import streamlit as st
        st.session_state[key] = value

    def on_text(self, sid: str) -> None:
        self.ws.drafts[sid] = self.st.session_state.get(f"rv_text_{self.ws.encounter_id}_{sid}", "")

    def _sync_text(self, sid: str) -> None:
        seg = self.ws.session.segment(sid)
        self.ws.drafts.pop(sid, None)
        self.st.session_state[f"rv_text_{self.ws.encounter_id}_{sid}"] = seg["text"]

    def on_save(self, sid: str) -> None:
        state, eid = self.st.session_state, self.ws.encounter_id
        key = f"rv_text_{eid}_{sid}"
        text = state[key] if key in state else self.ws.drafts.get(sid, self.ws.session.segment(sid)["text"])
        before = self.ws.session.segment(sid)["text"]
        fb = self.flow.save_and_next(self.ws, sid, text, bool(state.get(f"rv_ok_{eid}_{sid}")), self.actor)
        self._sync_text(sid)
        if fb.code in ("saved", "all_reviewed"):
            state[f"rv_edit_{eid}_{sid}"] = False
        elif self.ws.session.segment(sid)["text"] != before:
            state[f"rv_ok_{eid}_{sid}"] = False  # the tick was about the text before the edit
        self.ws.feedback = fb

    def on_reset_segment(self, sid: str) -> None:
        self.ws.feedback = self.flow.reset_segment(self.ws, sid, self.actor)
        self._sync_text(sid)

    def on_apply(self, sid: str, wid: str, draft: bool) -> None:
        draft = draft or sid in self.ws.pending_drafts()
        self.ws.feedback = self.flow.apply_suggestion(self.ws, sid, wid, self.actor, draft)
        if not draft:
            self._sync_text(sid)
        if self.ws.feedback is None:
            self.st.session_state[f"rv_ok_{self.ws.encounter_id}_{sid}"] = False

    def on_keep(self, sid: str, wid: str) -> None:
        self.ws.feedback = self.flow.keep_as_heard(self.ws, sid, wid, self.actor)

    def on_non_speech(self, sid: str) -> None:
        self.ws.feedback = self.flow.mark_non_speech(self.ws, sid, self.actor)
        self._sync_text(sid)
        self.st.session_state[f"rv_ok_{self.ws.encounter_id}_{sid}"] = False

    def on_fixed(self, sid: str, wid: str) -> None:
        self.ws.feedback = self.flow.mark_corrected(self.ws, sid, wid, self.actor)

    def on_dismiss(self, sid: str, wid: str) -> None:
        reason = self.st.session_state.get(f"rv_reason_{wid}", "")
        self.ws.feedback = self.flow.dismiss(self.ws, sid, wid, reason, self.actor)

    def on_next_item(self) -> None:
        if rf.voices_to_decide(self.ws.session):
            self.ws.view = "speakers"
        elif self.flow.next_attention(self.ws):
            self.ws.view = "segment"

    def on_approve(self) -> None:
        attested = bool(self.st.session_state.get("rv_attest"))
        fb, result = self.flow.approve_and_hand_off(self.ws, attested, self.actor, bool(self.drafts()))
        self.ws.feedback = fb
        if result is not None and result.ok:
            self.ctx.set_encounter(result.encounter)

    def on_retry(self) -> None:
        fb, result = self.flow.hand_off(self.ws)
        self.ws.feedback = fb
        if result is not None and result.ok:
            self.ctx.set_encounter(result.encounter)

    def on_reset(self) -> None:
        self.ws = self.ctx.state[WS_KEY] = self.flow.discard(self.ws)
        if self.ctx.encounter is not None:
            self.ctx.state[KEY_ENCOUNTER] = None
        for k in [k for k in self.st.session_state if str(k).startswith(("rv_text_", "rv_edit_", "rv_ok_", "rv_w_",
                                                                         "rv_reason_", "rv_attest", "rv_upload",
                                                                         "rv_mic"))]:
            del self.st.session_state[k]
