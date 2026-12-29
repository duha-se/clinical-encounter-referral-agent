"""Rafiq clinical encounter app (Gradio): New encounter -> Processing -> Review -> Summary.

Educational prototype for SYNTHETIC recordings only; no clinician authentication.

This module is the thin Gradio layer: layout, event wiring and launch. The
workflow lives in ui/controller.py, rendering in ui/views.py, translations in
ui/transcription_i18n.py, audio serving in ui/media.py, and every medical/review rule in
transcription/ (recorder, pipeline, guardrails, review).

Launch (from the project root):
    .venv/bin/python ui/transcription_app.py
then open http://127.0.0.1:7860 (local only; no public share link).
"""

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")  # no telemetry

import gradio as gr  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402

UI_DIR = Path(__file__).resolve().parent
ROOT = UI_DIR.parent
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(UI_DIR))

import views  # noqa: E402
from controller import Workflow, Workspace  # noqa: E402
from encounter import ENCOUNTERS_ROOT  # noqa: E402
from media import MediaRegistry, install_media_route  # noqa: E402

SAMPLE_AUDIO_ROOT = ROOT / "data" / "sample_audio"


def theme() -> gr.themes.Base:
    return gr.themes.Base(
        primary_hue=gr.themes.colors.teal, neutral_hue=gr.themes.colors.stone,
        font=["Inter", "-apple-system", "BlinkMacSystemFont", "SF Pro Text", "Segoe UI", "system-ui", "sans-serif"],
        radius_size=gr.themes.sizes.radius_lg, spacing_size=gr.themes.sizes.spacing_md,
    ).set(body_background_fill="#faf9f6", body_text_color="#13233a", block_background_fill="#ffffff",
          block_border_width="0px", block_shadow="none", button_primary_background_fill="#0e7a70",
          button_primary_text_color="#ffffff", color_accent="#0e7a70")


class App:
    """Binds a Workflow to Gradio outputs. Handlers are plain methods (unit-testable)."""

    def __init__(self, workflow: Workflow, dev_open: Path | None = None):
        self.wf = workflow
        self.dev_open = dev_open

    def media_url(self, token: str | None) -> str:
        return MediaRegistry.url(token) if token else ""

    def outputs(self, ws: Workspace, *, clear_inputs: bool = False):
        s = ws.screen
        agreed = self.wf.has_consent(ws)
        audio_val = {"value": None} if clear_inputs or not agreed else {}
        return (
            ws,
            views.render_top(ws, self.wf),
            gr.update(visible=s == "new"),
            views.render_new_head(ws),
            gr.update(visible=ws.input_mode == "record" and agreed, **audio_val),  # no recorder before the consent
            gr.update(visible=ws.input_mode == "upload" and agreed, **audio_val),
            views.render_new_foot(ws, self.media_url, agreed),
            gr.update(visible=s == "processing", value=views.render_processing(ws) if s == "processing" else ""),
            gr.update(visible=s == "review", value=views.render_review(ws, self.wf, self.media_url) if s == "review" else ""),
            gr.update(visible=s == "transcript", value=views.render_transcript(ws, self.wf) if s == "transcript" else ""),
            gr.update(visible=s in ("summary", "done"),
                      value=views.render_summary(ws, self.wf) if s in ("summary", "done") else ""),
        )

    # ------------------------------------------------------------------ events
    def on_load(self):
        ws = self.wf.new_workspace()
        if self.dev_open:
            t = json.loads(self.dev_open.read_text(encoding="utf-8"))
            audio = Path(t["audio"]["file"])
            self.wf.open_review(ws, self.dev_open, audio if audio.is_absolute() else ROOT / audio)
            ws.reviewer = "dr_demo"
        return self.outputs(ws)

    def on_click(self, ws: Workspace | None, evt: gr.EventData):
        ws = ws or self.wf.new_workspace()
        data = dict(getattr(evt, "_data", None) or {})
        before = ws.screen
        self.wf.dispatch(ws, data.get("action", ""), data)
        return self.outputs(ws, clear_inputs=before != "new" and ws.screen == "new")

    def on_start(self, ws: Workspace | None, evt: gr.EventData):
        ws = ws or self.wf.new_workspace()
        data = dict(getattr(evt, "_data", None) or {})
        for w in self.wf.start(ws, data.get("reviewer")):
            yield self.outputs(w)

    def on_audio(self, ws: Workspace | None, path: str | None, source: str):
        ws = ws or self.wf.new_workspace()
        self.wf.set_audio(ws, path, source)
        return self.outputs(ws)

    def on_audio_clear(self, ws: Workspace | None):
        ws = ws or self.wf.new_workspace()
        self.wf.clear_audio(ws)
        return self.outputs(ws)

    # ------------------------------------------------------------------ layout
    def build(self) -> gr.Blocks:
        bare = ["rq-bare"]
        fill = ["rq-bare", "rq-fill"]
        with gr.Blocks(title="Rafiq", fill_height=True, fill_width=True) as demo:
            state = gr.State(None)
            with gr.Column(elem_id="rq-root"):
                top = gr.HTML(elem_classes=bare, js_on_load=views.ACTION_JS)
                with gr.Column(elem_id="scr-new") as scr_new:
                    new_head = gr.HTML(elem_classes=bare, js_on_load=views.ACTION_JS)
                    # buttons=[]: no download/share icons (local clinical prototype; nothing is shared)
                    rec = gr.Audio(sources=["microphone"], type="filepath", show_label=False, elem_id="rq-rec",
                                   editable=False, interactive=True, visible=False, buttons=[])
                    up = gr.Audio(sources=["upload"], type="filepath", show_label=False, elem_id="rq-up",
                                  editable=False, interactive=True, visible=False, buttons=[])
                    new_foot = gr.HTML(elem_classes=bare, js_on_load=views.ACTION_JS)
                proc = gr.HTML(visible=False, elem_classes=fill, js_on_load=views.ACTION_JS)
                review = gr.HTML(visible=False, elem_classes=fill, js_on_load=views.ACTION_JS + views.REVIEW_JS)
                transcript = gr.HTML(visible=False, elem_classes=fill, js_on_load=views.ACTION_JS + views.PAGER_JS)
                summary = gr.HTML(visible=False, elem_classes=fill, js_on_load=views.ACTION_JS)

            outs = [state, top, scr_new, new_head, rec, up, new_foot, proc, review, transcript, summary]
            quiet = {"show_progress": "hidden"}  # the app renders its own progress; no Gradio dimming
            demo.load(self.on_load, None, outs, **quiet)
            for comp in (top, new_head, new_foot, proc, review, transcript, summary):
                comp.click(self.on_click, [state], outs, **quiet)
            # transcription runs through its own event (separate queue, real-time progress)
            for comp in (new_foot, proc):
                comp.submit(self.on_start, [state], outs, concurrency_limit=4, concurrency_id="transcription", **quiet)
            rec.stop_recording(lambda s, p: self.on_audio(s, p, "microphone"), [state, rec], outs, **quiet)
            up.upload(lambda s, p: self.on_audio(s, p, "upload"), [state, up], outs, **quiet)
            rec.clear(self.on_audio_clear, [state], outs, **quiet)
            up.clear(self.on_audio_clear, [state], outs, **quiet)
        return demo


def create_server(*, encounters_dir: Path = ENCOUNTERS_ROOT, dev_open: Path | None = None,
                  extra_media_roots: list[Path] | None = None, engine_factory=None) -> tuple[FastAPI, App]:
    roots = [Path(encounters_dir), SAMPLE_AUDIO_ROOT] + list(extra_media_roots or [])
    registry = MediaRegistry(roots)
    kwargs = {"engine_factory": engine_factory} if engine_factory else {}
    app_ui = App(Workflow(registry, encounters_base=encounters_dir, **kwargs), dev_open=dev_open)
    demo = app_ui.build()
    demo.queue(default_concurrency_limit=8)
    api = FastAPI()
    install_media_route(api, registry)
    api = gr.mount_gradio_app(api, demo, path="/", theme=theme(), css=views.CSS, footer_links=[],
                              max_file_size="200mb", show_error=False)
    return api, app_ui


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=7860)
    p.add_argument("--encounters-dir", default=str(ENCOUNTERS_ROOT))
    p.add_argument("--open", default=None,
                   help="Developer/test option: open an existing transcript_with_warnings.json directly in review")
    a = p.parse_args(argv)
    dev_open = Path(a.open).resolve() if a.open else None
    extra = []
    if dev_open:
        audio = Path(json.loads(dev_open.read_text(encoding="utf-8"))["audio"]["file"])
        extra.append((audio if audio.is_absolute() else ROOT / audio).resolve().parent)
    api, _ = create_server(encounters_dir=Path(a.encounters_dir), dev_open=dev_open, extra_media_roots=extra)
    uvicorn.run(api, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
