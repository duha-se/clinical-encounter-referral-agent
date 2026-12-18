"""Rafiq presentation layer: CSS, screen HTML, small client-side behaviours.

Pure rendering of the workspace state (ui/controller.py). Every transcript
string is HTML-escaped. Buttons are real <button>s (keyboard accessible); they
send their action with the form fields of their scope via Gradio's trigger().

Zero-scroll contract: every screen fills the viewport under the top bar and
never scrolls. Lists are paginated to the space actually available
(PAGER_JS); long segments are paginated inside the editor (REVIEW_JS) while a
hidden field always holds the complete text, so nothing is truncated.
"""

from __future__ import annotations

import html
import time

from transcription_i18n import STRINGS, UI_LANGUAGES, direction, t

# --------------------------------------------------------------------------- #
# Icons (inline SVG, stroke style)
# --------------------------------------------------------------------------- #
_SVG = ("<svg viewBox='0 0 24 24' width='{s}' height='{s}' fill='none' stroke='currentColor' stroke-width='1.8' "
        "stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'>{p}</svg>")
_ICONS = {
    "mic": "<rect x='9' y='3' width='6' height='11' rx='3'/><path d='M5 11a7 7 0 0 0 14 0M12 18v3'/>",
    "upload": "<path d='M12 15V4M7 9l5-5 5 5M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3'/>",
    "play": "<path d='M8 5v14l11-7z' fill='currentColor' stroke='none'/>",
    "pause": "<path d='M8 5h3v14H8zM13 5h3v14h-3z' fill='currentColor' stroke='none'/>",
    "replay": "<path d='M3 12a9 9 0 1 0 3-6.7L3 8'/><path d='M3 3v5h5'/>",
    "list": "<path d='M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01'/>",
    "more": "<circle cx='5' cy='12' r='1.2' fill='currentColor'/><circle cx='12' cy='12' r='1.2' fill='currentColor'/>"
            "<circle cx='19' cy='12' r='1.2' fill='currentColor'/>",
    "gear": "<circle cx='12' cy='12' r='3'/><path d='M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 "
            "0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8"
            "-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8"
            "l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 "
            "1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1"
            "a1.7 1.7 0 0 0-1.5 1z'/>",
    "check": "<path d='M20 6 9 17l-5-5'/>",
    "alert": "<path d='M12 9v4M12 17h.01'/><path d='M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0"
             "-3.4 0z'/>",
    "left": "<path d='m15 18-6-6 6-6'/>", "right": "<path d='m9 18 6-6-6-6'/>",
    "doc": "<path d='M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z'/><path d='M14 3v6h6M8 13h8M8 17h5'/>",
}


def icon(name: str, size: int = 18) -> str:
    return _SVG.format(s=size, p=_ICONS[name])


def esc(x) -> str:
    return html.escape("" if x is None else str(x))


def fmt_time(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    m, s = divmod(int(round(float(seconds))), 60)
    return f"{m}:{s:02d}"


def fmt_ts(seconds: float) -> str:
    m, s = divmod(float(seconds), 60)
    return f"{int(m):02d}:{s:04.1f}"


# --------------------------------------------------------------------------- #
# CSS
# --------------------------------------------------------------------------- #
CSS = """
:root { --bg:#faf9f6; --card:#ffffff; --ink:#13233a; --muted:#6a7483; --line:#e8e6e1; --soft:#f3f2ee;
  --teal:#0e7a70; --teal-d:#0b6159; --teal-soft:#e6f2f0; --red:#b8382c; --red-soft:#fbefed; --amber:#a86a12;
  --amber-soft:#fbf4e8; --green:#2e7d4f; --green-soft:#eaf5ee;
  --ar:'SF Arabic','Geeza Pro','Noto Naskh Arabic','Noto Sans Arabic','Segoe UI',system-ui; }
html, body { height:100%; margin:0; background:var(--bg) !important; }
body { overflow:hidden; }  /* belt-and-braces only: every screen is designed and audited to fit */
.gradio-container { max-width:none !important; width:100% !important; margin:0 !important; padding:0 !important;
  min-height:0 !important; height:100dvh !important; background:var(--bg) !important; color:var(--ink); }
.gradio-container > .main, .gradio-container main, .gradio-container .wrap, .gradio-container .contain {
  padding:0 !important; margin:0 !important; min-height:0 !important; max-width:none !important; }
footer { display:none !important; }
#rq-root { height:100dvh; display:flex !important; flex-direction:column !important; gap:0 !important; padding:0 !important; }
#rq-root > * { flex:0 0 auto !important; min-height:0; }
#rq-root > .rq-fill, #rq-root > #scr-new { flex:1 1 auto !important; }
.rq-bare, .rq-bare.block { padding:0 !important; border:none !important; background:transparent !important;
  box-shadow:none !important; min-width:0 !important; }
.rq-fill { display:flex !important; flex-direction:column; min-height:0 !important; }
.rq-fill > .html-container, .rq-fill .prose, .rq-fill > div { flex:1 1 auto; min-height:0; display:flex; flex-direction:column; }
[hidden] { display:none !important; }
button { font-family:inherit; }
.rq-btn, .tbtn, .link, .opt, .mi, .pbtn, .row-seg, .parts button, .wtop .cnt button { flex:none !important; width:auto; min-width:0; margin:0; }
.row-seg, .opt, .rq-pop .mi { width:100%; }
.top svg, .rq-fill svg, .nh svg, .nf svg { display:inline-block !important; vertical-align:middle; flex:none; }
.ar, [dir='rtl'] .txt, .txt[dir='rtl'] { font-family:var(--ar); }

/* ---------- top bar ---------- */
.top { height:56px; box-sizing:border-box; display:flex; align-items:center; gap:16px; padding:0 24px;
  background:var(--card); border-bottom:1px solid var(--line); }
.brand { display:flex; align-items:center; gap:10px; font-weight:700; font-size:17px; color:var(--ink); }
.mark { width:28px; height:28px; border-radius:8px; background:var(--teal); color:#fff; display:grid; place-items:center;
  font-size:15px; font-weight:800; }
.proto { font-size:12px; color:#8a5a12; background:var(--amber-soft); padding:4px 10px; border-radius:999px; }
.top .grow { flex:1; }
.tprog { display:flex; align-items:center; gap:10px; font-size:13px; color:var(--muted); }
.tprog .bar { width:120px; height:6px; border-radius:99px; background:var(--soft); overflow:hidden; }
.tprog .bar i { display:block; height:100%; background:var(--teal); }
.tbtn { display:inline-flex; align-items:center; gap:8px; height:36px; padding:0 14px; border-radius:10px; border:1px solid var(--line);
  background:var(--card); color:var(--ink); font-size:13.5px; font-weight:600; cursor:pointer; }
.tbtn:hover { background:var(--soft); } .tbtn.icon { width:36px; padding:0; justify-content:center; }
.menuwrap { position:relative; }
.rq-pop { position:absolute; top:44px; inset-inline-end:0; z-index:60; min-width:250px; background:var(--card);
  border:1px solid var(--line); border-radius:14px; box-shadow:0 18px 40px rgba(19,35,58,.14); padding:8px; }
.rq-pop .mi { display:flex; width:100%; align-items:center; gap:10px; padding:10px 12px; border:0; background:none;
  border-radius:9px; font-size:14px; color:var(--ink); cursor:pointer; text-align:start; }
.rq-pop .mi:hover { background:var(--soft); }
.rq-pop .sep { height:1px; background:var(--line); margin:6px 4px; }
.rq-pop label.f { display:block; font-size:12px; color:var(--muted); margin:8px 10px 4px; }
.rq-pop select { width:calc(100% - 20px); margin:0 10px 6px; height:36px; border:1px solid var(--line); border-radius:9px;
  padding:0 10px; font-size:14px; background:var(--card); color:var(--ink); }

/* ---------- shared ---------- */
.screen { flex:1; min-height:0; display:flex; flex-direction:column; align-items:center; box-sizing:border-box; }
.rq-btn { display:inline-flex; align-items:center; justify-content:center; gap:8px; height:44px; padding:0 20px;
  border-radius:12px; border:1px solid var(--line); background:var(--card); color:var(--ink); font-size:15px;
  font-weight:600; cursor:pointer; white-space:nowrap; }
.rq-btn:hover { background:var(--soft); }
.rq-btn.rq-primary { background:var(--teal); border-color:var(--teal); color:#fff; }
.rq-btn.rq-primary:hover { background:var(--teal-d); }
.rq-btn:disabled { opacity:.45; cursor:default; }
.rq-btn.rq-small { height:34px; padding:0 12px; font-size:13.5px; border-radius:9px; }
.link { border:0; background:none; color:var(--teal); font-size:13.5px; font-weight:600; cursor:pointer; padding:4px 2px; }
.link:hover { text-decoration:underline; }
button:focus-visible, input:focus-visible, textarea:focus-visible, select:focus-visible, summary:focus-visible
  { outline:2px solid var(--teal); outline-offset:2px; }
.msg { font-size:14px; min-height:20px; } .msg.err { color:var(--red); } .msg.ok { color:var(--green); }
.msg.info { color:var(--muted); }
.field label { display:block; font-size:13px; color:var(--muted); margin-bottom:6px; }
.field input[type=text] { height:44px; box-sizing:border-box; border:1px solid var(--line); border-radius:12px; padding:0 14px;
  font-size:15px; width:240px; background:var(--card); color:var(--ink); }

/* ---------- new encounter ---------- */
#scr-new { display:flex !important; flex-direction:column !important; align-items:center !important; gap:14px !important;
  padding:24px 24px 0 !important; box-sizing:border-box; min-height:0; }
#scr-new > * { width:100% !important; max-width:720px !important; flex:0 0 auto !important; }
.nh h1 { font-size:30px; font-weight:700; letter-spacing:-.02em; color:var(--ink); margin:6px 0 4px; text-align:center; }
.nh p { text-align:center; color:var(--muted); margin:0 0 16px; font-size:15px; }
.opts { display:grid; grid-template-columns:1fr 1fr; gap:14px; }
.opt { display:flex; align-items:center; gap:14px; padding:16px 18px; border-radius:16px; border:1.5px solid var(--line);
  background:var(--card); cursor:pointer; text-align:start; color:var(--ink); }
.opt:hover { border-color:#cfd6d4; }
.opt[aria-pressed='true'] { border-color:var(--teal); background:var(--teal-soft); }
.opt .ic { width:44px; height:44px; border-radius:12px; display:grid; place-items:center; background:var(--soft); color:var(--teal); flex:none; }
.opt[aria-pressed='true'] .ic { background:#fff; }
.opt b { display:block; font-size:16px; } .opt span { font-size:13px; color:var(--muted); }
#rq-rec, #rq-up { border:1px solid var(--line) !important; border-radius:16px !important; background:var(--card) !important;
  box-shadow:none !important; padding:6px 10px !important; }
#rq-rec .wrap, #rq-up .wrap { min-height:0 !important; }
#rq-up .upload-container, #rq-up button.center { min-height:120px !important; max-height:140px; }
.nf { display:flex; flex-direction:column; gap:12px; }
.ready { display:flex; align-items:center; gap:12px; padding:10px 14px; border-radius:12px; background:var(--green-soft);
  color:var(--ink); font-size:14px; }
.ready .ok { color:var(--green); display:flex; } .ready .grow { flex:1; min-width:0; overflow-wrap:anywhere; }
.ready audio { height:32px; max-width:260px; }
.startrow { display:flex; align-items:flex-end; justify-content:space-between; gap:16px; }
.demo { font-size:13px; color:var(--muted); display:flex; align-items:center; gap:4px; flex-wrap:wrap; }
.note { font-size:12.5px; color:var(--muted); }

/* ---------- processing ---------- */
.proc { flex:1; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:14px; text-align:center; }
.wave { display:flex; gap:6px; align-items:center; height:56px; }
.wave i { width:6px; border-radius:6px; background:var(--teal); opacity:.85; animation:rq-wave 1.1s ease-in-out infinite; }
.wave i:nth-child(1){height:18px;animation-delay:0s}.wave i:nth-child(2){height:34px;animation-delay:.12s}
.wave i:nth-child(3){height:50px;animation-delay:.24s}.wave i:nth-child(4){height:34px;animation-delay:.36s}
.wave i:nth-child(5){height:18px;animation-delay:.48s}
@keyframes rq-wave { 0%,100%{transform:scaleY(.5)} 50%{transform:scaleY(1)} }
@media (prefers-reduced-motion: reduce) { .wave i { animation:none; } }
.proc h2 { font-size:22px; margin:6px 0 0; color:var(--ink); font-weight:650; }
.proc .sub { font-size:14px; color:var(--muted); }
.pbar { width:320px; height:6px; border-radius:99px; background:var(--soft); overflow:hidden; }
.pbar i { display:block; height:100%; background:var(--teal); transition:width .4s; }
.failic { width:56px; height:56px; border-radius:50%; background:var(--red-soft); color:var(--red); display:grid; place-items:center; }
.proc .row { display:flex; gap:12px; margin-top:6px; }

/* ---------- review ---------- */
.rv, .tr, .rq-summary { margin-inline:auto; }  /* centred content column on every screen */
.rv { flex:1; min-height:0; width:100%; max-width:920px; box-sizing:border-box; padding:16px 24px 14px;
  display:flex; flex-direction:column; gap:12px; position:relative; }
.rv-head { display:flex; align-items:center; gap:12px; font-size:13.5px; color:var(--muted); }
.rv-head b { color:var(--ink); font-size:15px; }
.pill { font-size:12.5px; padding:3px 10px; border-radius:999px; background:var(--soft); color:var(--muted); }
.pill.ok { background:var(--green-soft); color:var(--green); }
.player { display:flex; align-items:center; gap:10px; }
.pbtn { width:40px; height:40px; border-radius:50%; border:0; background:var(--teal); color:#fff; display:grid; place-items:center; cursor:pointer; }
.pbtn.ghost { background:var(--soft); color:var(--ink); width:36px; height:36px; }
.seek { flex:1; height:6px; border-radius:99px; background:var(--soft); overflow:hidden; }
.seek i { display:block; height:100%; width:0; background:var(--teal); }
.ptime { font-size:12.5px; color:var(--muted); font-variant-numeric:tabular-nums; min-width:82px; text-align:center; direction:ltr; }
#rq-audio { display:none; height:34px; width:100%; }
#rq-audio.full { display:block; }
.ed { flex:1 1 auto; min-height:110px; display:flex; flex-direction:column; gap:6px; }
.ed textarea.page { flex:1; width:100%; box-sizing:border-box; resize:none; overflow:hidden; border:1px solid var(--line);
  border-radius:14px; padding:14px 18px; font-size:22px; line-height:1.8; color:var(--ink); background:var(--card); }
.ed textarea.page[dir='rtl'] { font-family:var(--ar); }
.ed textarea.page[readonly] { background:var(--soft); color:#3f4a5a; }
.ed-foot { display:flex; align-items:center; gap:14px; font-size:13px; color:var(--muted); min-height:24px; }
.ed-foot .grow { flex:1; }
.unsaved { color:var(--amber); display:flex; align-items:center; gap:6px; }
.parts { display:flex; align-items:center; gap:6px; }
.parts button { border:1px solid var(--line); background:var(--card); border-radius:8px; width:28px; height:26px; cursor:pointer; color:var(--ink); }
.parts button:disabled { opacity:.35; cursor:default; }
.wcard { border:1px solid var(--line); border-radius:14px; padding:12px 16px; background:var(--card);
  border-inline-start:3px solid var(--amber); display:flex; flex-direction:column; gap:6px; }
.wcard.critical { border-inline-start-color:var(--red); } .wcard.done { border-inline-start-color:var(--green); }
.wtop { display:flex; align-items:center; gap:10px; }
.wtop b { font-size:15px; color:var(--ink); } .wtop .grow { flex:1; }
.wtop .cnt { font-size:12.5px; color:var(--muted); display:flex; align-items:center; gap:4px; }
.wtop .cnt button { border:0; background:none; cursor:pointer; color:var(--ink); padding:2px 4px; display:flex; }
.wtop .cnt button:disabled { opacity:.3; cursor:default; }
.dot { width:8px; height:8px; border-radius:50%; background:var(--amber); flex:none; }
.dot.critical { background:var(--red); } .dot.done { background:var(--green); }
.wtxt { font-size:14px; color:#3f4a5a; }
.wtxt q { font-family:var(--ar); font-size:16px; color:var(--ink); quotes:'«' '»'; }
.sugg { display:flex; align-items:center; gap:10px; flex-wrap:wrap; font-size:14px; }
.sugg .from { color:var(--muted); text-decoration:line-through; font-family:var(--ar); }
.sugg .to { font-family:var(--ar); font-weight:600; font-size:16px; }
.wact { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.wmore { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding-top:4px; border-top:1px solid var(--line); }
.wmore input { height:34px; border:1px solid var(--line); border-radius:9px; padding:0 10px; font-size:13.5px; width:240px; }
.done-note { font-size:13.5px; color:var(--green); display:flex; align-items:center; gap:6px; }
.rv-foot { display:flex; align-items:center; gap:12px; }
.rv-foot .grow { flex:1; }
.chk { display:flex; align-items:center; gap:10px; font-size:14.5px; color:var(--ink); cursor:pointer; }
.chk input { width:20px; height:20px; accent-color:var(--teal); }
.details { flex:1; min-height:0; display:flex; flex-direction:column; gap:10px; font-size:13.5px; color:var(--ink); }
.details dl { display:grid; grid-template-columns:auto 1fr; gap:6px 18px; margin:0; }
.details dt { color:var(--muted); } .details dd { margin:0; }
.details h3 { font-size:14px; margin:6px 0 0; color:var(--ink); }
.details ul { margin:0; padding-inline-start:18px; display:flex; flex-direction:column; gap:3px; }
.details .tech { color:var(--muted); font-size:12.5px; }
.modal-bg { position:absolute; inset:0; background:rgba(250,249,246,.85); display:grid; place-items:center; z-index:40; }
.modal { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:22px 24px; width:420px;
  box-shadow:0 18px 40px rgba(19,35,58,.14); display:flex; flex-direction:column; gap:10px; }
.modal h3 { margin:0; font-size:18px; } .modal p { margin:0; font-size:14px; color:var(--muted); }
.modal .row { display:flex; justify-content:flex-end; gap:10px; margin-top:8px; }

/* ---------- full transcript ---------- */
.tr { flex:1; min-height:0; width:100%; max-width:920px; box-sizing:border-box; padding:16px 24px 14px; display:flex;
  flex-direction:column; gap:10px; }
.tr-head { display:flex; align-items:center; gap:14px; }
.tr-head h2 { font-size:20px; margin:0; } .tr-head .grow { flex:1; }
.switch { display:flex; align-items:center; gap:8px; font-size:13.5px; color:var(--muted); cursor:pointer; }
.switch input { width:18px; height:18px; accent-color:var(--teal); }
.pg-list { flex:1; min-height:0; display:flex; flex-direction:column; gap:4px; }
.row-seg { display:grid; grid-template-columns:64px 1fr 22px; gap:14px; align-items:start; padding:9px 12px; border-radius:10px;
  border:0; background:none; cursor:pointer; text-align:start; color:var(--ink); width:100%; }
.row-seg:hover { background:var(--soft); }
.row-seg[aria-current='true'] { background:var(--teal-soft); }
.row-seg .tm { font-size:12px; color:var(--muted); padding-top:5px; direction:ltr; font-variant-numeric:tabular-nums; }
.row-seg .tx { font-size:17.5px; line-height:1.7; overflow-wrap:anywhere; }
.row-seg .tx[dir='rtl'] { font-family:var(--ar); }
.row-seg .st { padding-top:6px; display:flex; justify-content:center; color:var(--green); }
.row-seg mark { background:none; color:inherit; text-decoration:underline 2px; text-underline-offset:6px; text-decoration-color:#d8a64f; }
.row-seg mark.critical { text-decoration-color:#d46d61; }
.pg-nav { display:flex; align-items:center; justify-content:space-between; font-size:13px; color:var(--muted); }
.legend { display:flex; gap:16px; align-items:center; }
.legend span { display:flex; align-items:center; gap:6px; }

/* ---------- summary / done ---------- */
.rq-summary { flex:1; min-height:0; width:100%; max-width:640px; box-sizing:border-box; padding:24px; display:flex; flex-direction:column;
  justify-content:center; gap:18px; }
.rq-summary h1 { font-size:26px; margin:0; letter-spacing:-.01em; }
.stats { display:grid; grid-template-columns:1fr 1fr; gap:14px 28px; }
.stat b { font-size:28px; font-weight:700; color:var(--ink); display:block; font-variant-numeric:tabular-nums; }
.stat span { font-size:13.5px; color:var(--muted); } .stat.bad b { color:var(--red); } .stat.good b { color:var(--green); }
.rq-summary .lead { font-size:15px; color:var(--ink); margin:0; }
.rq-summary .row { display:flex; gap:12px; flex-wrap:wrap; align-items:flex-end; }
.blockers { margin:0; padding-inline-start:18px; color:var(--red); font-size:13.5px; display:flex; flex-direction:column; gap:3px; }
.donec { flex:1; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:12px; text-align:center; }
.donec .big { width:64px; height:64px; border-radius:50%; background:var(--green-soft); color:var(--green); display:grid; place-items:center; }
.donec h1 { margin:0; font-size:26px; } .donec p { margin:0; color:var(--muted); }
.path { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12.5px; background:var(--soft); padding:6px 10px;
  border-radius:8px; direction:ltr; overflow-wrap:anywhere; max-width:600px; }

@media (min-height:860px) {
  .rv, .tr { padding-top:24px; gap:16px; }
  .ed textarea.page { font-size:23px; }
  .nh h1 { font-size:32px; margin-top:24px; }
}
"""

# --------------------------------------------------------------------------- #
# JavaScript
# --------------------------------------------------------------------------- #
ACTION_JS = """
(() => {
  const collect = (scope) => { const d = {};
    scope.querySelectorAll('[data-field]').forEach(f => { d[f.dataset.field] = f.type === 'checkbox' ? f.checked : f.value; });
    return d; };
  const globalText = () => { const ta = document.getElementById('rq-ed-text'); return ta ? ta.value : undefined; };
  element.addEventListener('click', (e) => {
    const tg = e.target.closest('[data-toggle]');
    if (tg) { const p = document.getElementById(tg.dataset.toggle);
      if (p) { p.hidden = !p.hidden; tg.setAttribute('aria-expanded', String(!p.hidden));
        if (!p.hidden) (p.querySelector('input,select,button') || p).focus?.(); } return; }
    const b = e.target.closest('[data-act]');
    if (!b || b.disabled) return;
    const scope = b.closest('[data-scope]') || element;
    const data = Object.assign(collect(scope), {action: b.dataset.act});
    ['value', 'warning', 'index', 'key'].forEach(k => { if (b.dataset[k] !== undefined) data[k] = b.dataset[k]; });
    if (data.text === undefined) { const g = globalText(); if (g !== undefined) data.text = g; }
    if (b.dataset.once !== undefined) b.disabled = true;
    trigger(b.dataset.ev || 'click', data);
  });
  element.addEventListener('change', (e) => {
    const s = e.target.closest('[data-change]'); if (!s) return;
    trigger('click', {action: s.dataset.change, key: s.dataset.key || '',
      value: s.type === 'checkbox' ? String(s.checked) : s.value, text: globalText()});
  });
  if (!window.__rqPopClose) {
    window.__rqPopClose = true;
    document.addEventListener('click', (e) => {   // review sub-view: Details <-> segment (client only)
      const v = e.target.closest('[data-view]'); if (!v) return;
      const det = document.querySelector('.rv .details'), main = document.querySelector('.rv .rv-main');
      if (det && main) { const show = v.dataset.view === 'details'; det.hidden = !show; main.hidden = show;
        document.querySelectorAll('.rq-pop:not([hidden])').forEach(p => { p.hidden = true; });
        window.dispatchEvent(new Event('rq-relayout'));
        (show ? det.querySelector('button') : document.querySelector('.rv textarea.page'))?.focus(); }
    });
    document.addEventListener('click', (e) => {
      document.querySelectorAll('.rq-pop:not([hidden])').forEach(p => {
        if (!p.contains(e.target) && !e.target.closest('[data-toggle="' + p.id + '"]')) p.hidden = true; }); });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') document.querySelectorAll('.rq-pop:not([hidden])').forEach(p => { p.hidden = true; });
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') document.querySelector('[data-act="save_next"]')?.click();
    });
  }
})();
"""

PAGER_JS = """
(() => {
  let page = 0, lastSel = null;
  const layout = () => {
    const list = element.querySelector('[data-paged]');
    if (!list) return;
    const items = Array.from(list.children);
    const info = element.querySelector('[data-pageinfo]');
    if (!items.length) { if (info && info.textContent !== '') info.textContent = ''; return; }
    items.forEach(it => { it.hidden = false; });
    const avail = list.getBoundingClientRect().height - 1;
    const gap = parseFloat(getComputedStyle(list).rowGap) || 0;
    const pages = []; let cur = [], h = 0;
    for (const it of items) { const ih = it.getBoundingClientRect().height;
      if (cur.length && h + gap + ih > avail) { pages.push(cur); cur = []; h = 0; }
      h += (cur.length ? gap : 0) + ih; cur.push(it); }
    if (cur.length) pages.push(cur);
    const sel = list.querySelector('[aria-current="true"]');
    const key = sel ? sel.dataset.value : null;
    if (sel && key !== lastSel) page = Math.max(0, pages.findIndex(p => p.includes(sel)));
    lastSel = key;
    page = Math.max(0, Math.min(page, pages.length - 1));
    items.forEach(it => { it.hidden = true; }); pages[page].forEach(it => { it.hidden = false; });
    const tpl = (info && info.dataset.tpl) || '{i} / {n}';
    const txt = tpl.replace('{i}', page + 1).replace('{n}', pages.length);
    if (info && info.textContent !== txt) info.textContent = txt;
    element.querySelectorAll('[data-pg]').forEach(b => { const d = +b.dataset.pg;
      b.disabled = (d < 0 && page === 0) || (d > 0 && page === pages.length - 1); });
    element.dataset.pages = String(pages.length);
  };
  element.addEventListener('click', (e) => { const pg = e.target.closest('[data-pg]');
    if (pg) { page += +pg.dataset.pg; layout(); } });
  new MutationObserver(() => requestAnimationFrame(layout)).observe(element, {childList: true, subtree: true, characterData: true});
  new ResizeObserver(() => requestAnimationFrame(layout)).observe(element);
  requestAnimationFrame(layout);
})();
"""

# Segment player + paginated editor (re-initialised after every server render).
REVIEW_JS = """
(() => {
  let stopAt = null, raf = null, ed = null;
  const $ = (s) => element.querySelector(s);
  const words = (s) => s.split(/\\s+/).filter(Boolean);
  const norm = (s) => words(s).join(' ');
  function tickPlayer() {
    const a = $('#rq-audio'), root = $('.player'); if (!a || !root) return;
    const st = +root.dataset.start, en = +root.dataset.end;
    const full = a.classList.contains('full');
    if (!full && stopAt !== null && a.currentTime >= stopAt) { a.pause(); a.currentTime = stopAt; stopAt = null; }
    const pos = Math.min(Math.max(a.currentTime - st, 0), en - st);
    const bar = $('.seek i'); if (bar) bar.style.width = (100 * pos / Math.max(en - st, 0.01)) + '%';
    const tm = $('.ptime'); if (tm) { const f = (x) => Math.floor(x / 60) + ':' + String(Math.floor(x % 60)).padStart(2, '0');
      const txt = f(pos) + ' / ' + f(en - st); if (tm.textContent !== txt) tm.textContent = txt; }
    const pb = $('[data-player="toggle"]');
    if (pb) { const playing = !a.paused; if (pb.dataset.state !== String(playing)) { pb.dataset.state = String(playing);
      pb.innerHTML = playing ? pb.dataset.pauseIcon : pb.dataset.playIcon;
      pb.setAttribute('aria-label', playing ? pb.dataset.pauseLabel : pb.dataset.playLabel); } }
    if (!a.paused) raf = requestAnimationFrame(tickPlayer);
  }
  function playSegment(fromStart) {
    const a = $('#rq-audio'), root = $('.player'); if (!a || !root) return;
    const st = +root.dataset.start, en = +root.dataset.end;
    a.classList.remove('full'); a.removeAttribute('controls');
    if (fromStart || a.currentTime < st || a.currentTime >= en - 0.02) a.currentTime = st;
    stopAt = en; cancelAnimationFrame(raf);
    a.play().then(() => { raf = requestAnimationFrame(tickPlayer); }).catch(() => {});
  }
  // ---------- paginated editor ----------
  function probeFits(ta, text) {
    let p = document.getElementById('rq-probe');
    if (!p) { p = document.createElement('textarea'); p.id = 'rq-probe'; p.setAttribute('aria-hidden', 'true'); p.tabIndex = -1;
      p.style.cssText = 'position:fixed;left:-9999px;top:0;visibility:hidden;overflow:hidden;resize:none;'; document.body.appendChild(p); }
    const cs = getComputedStyle(ta);
    ['font', 'fontFamily', 'fontSize', 'lineHeight', 'letterSpacing', 'padding', 'border', 'boxSizing', 'direction'].forEach(k => p.style[k] = cs[k]);
    p.style.width = ta.clientWidth + 'px'; p.style.height = ta.clientHeight + 'px'; p.dir = ta.dir;
    p.value = text; return p.scrollHeight <= ta.clientHeight + 1;
  }
  function paginate(ta, full) {
    const ws = words(full); if (!ws.length) return [''];
    const pages = []; let cur = [];
    for (const w of ws) { const cand = cur.concat([w]).join(' ');
      if (cur.length && !probeFits(ta, cand)) { pages.push(cur.join(' ')); cur = [w]; } else cur.push(w); }
    pages.push(cur.join(' ')); return pages;
  }
  function renderEditor() {
    if (!ed) return;
    const ta = $('textarea.page'), hidden = $('#rq-ed-text'); if (!ta || !hidden) return;
    const source = ed.mode === 'original' ? ed.original : ed.text;
    ed.pages = paginate(ta, source);
    ed.cur = Math.max(0, Math.min(ed.cur, ed.pages.length - 1));
    ta.value = ed.pages[ed.cur]; ta.readOnly = ed.mode === 'original';
    const parts = $('.parts'); if (parts) { parts.hidden = ed.pages.length < 2;
      const lbl = parts.querySelector('span'); const txt = (parts.dataset.tpl || '{i} / {n}').replace('{i}', ed.cur + 1).replace('{n}', ed.pages.length);
      if (lbl.textContent !== txt) lbl.textContent = txt;
      parts.querySelector('[data-part="-1"]').disabled = ed.cur === 0;
      parts.querySelector('[data-part="1"]').disabled = ed.cur === ed.pages.length - 1; }
    const un = $('.unsaved'); if (un) un.hidden = norm(ed.text) === norm(ed.saved);
    const so = $('[data-ed="original"]'); if (so) so.textContent = ed.mode === 'original' ? so.dataset.back : so.dataset.show;
  }
  function initEditor() {
    const root = $('.ed'); if (!root) { ed = null; return; }
    const key = root.dataset.key + '|' + root.dataset.text;
    if (ed && ed.key === key) return;
    ed = {key, text: root.dataset.text, saved: root.dataset.saved, original: root.dataset.original, mode: 'edit', cur: 0, pages: []};
    const hidden = $('#rq-ed-text'); if (hidden) hidden.value = ed.text;
    requestAnimationFrame(renderEditor);
  }
  element.addEventListener('input', (e) => {
    if (!ed || !e.target.matches('textarea.page') || ed.mode === 'original') return;
    const ta = e.target; ed.pages[ed.cur] = ta.value; ed.text = ed.pages.join(' ');
    $('#rq-ed-text').value = ed.text;
    if (ta.scrollHeight > ta.clientHeight + 1) { const caret = ta.selectionStart; renderEditor(); ta.focus();
      ta.selectionStart = ta.selectionEnd = Math.min(caret, ta.value.length); }
    const un = $('.unsaved'); if (un) un.hidden = norm(ed.text) === norm(ed.saved);
  });
  element.addEventListener('click', (e) => {
    const pl = e.target.closest('[data-player]');
    if (pl) { const a = $('#rq-audio'); if (!a) return;
      if (pl.dataset.player === 'toggle') { if (!a.paused) { a.pause(); stopAt = null; } else playSegment(false); }
      if (pl.dataset.player === 'replay') playSegment(true);
      if (pl.dataset.player === 'full') { const on = !a.classList.contains('full'); stopAt = null;
        a.classList.toggle('full', on); if (on) a.setAttribute('controls', ''); else a.removeAttribute('controls');
        pl.setAttribute('aria-pressed', String(on)); }
      return; }
    const part = e.target.closest('[data-part]');
    if (part && ed) { ed.cur += +part.dataset.part; renderEditor(); return; }
    const so = e.target.closest('[data-ed="original"]');
    if (so && ed) { ed.mode = ed.mode === 'original' ? 'edit' : 'original'; ed.cur = 0; renderEditor(); return; }
    const mo = e.target.closest('[data-more]');
    if (mo) { const p = element.querySelector('#' + mo.dataset.more); if (p) { p.hidden = !p.hidden;
      mo.setAttribute('aria-expanded', String(!p.hidden)); } return; }
  });
  window.addEventListener('rq-relayout', () => requestAnimationFrame(renderEditor));
  new MutationObserver(() => { initEditor(); const a = $('#rq-audio'); if (a && !a.dataset.bound) { a.dataset.bound = '1';
    a.addEventListener('play', () => { raf = requestAnimationFrame(tickPlayer); });
    a.addEventListener('pause', tickPlayer); a.addEventListener('seeked', tickPlayer); a.addEventListener('loadedmetadata', tickPlayer); } })
    .observe(element, {childList: true, subtree: true});
  new ResizeObserver(() => requestAnimationFrame(renderEditor)).observe(element);
  initEditor();
})();
"""

# --------------------------------------------------------------------------- #
# Warning wording (plain language, no technical terms)
# --------------------------------------------------------------------------- #
def warning_kind(w: dict) -> str:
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
    return "generic"


# --------------------------------------------------------------------------- #
# Renderers
# --------------------------------------------------------------------------- #
def _settings_pop(ws, pop_id: str, include_asr: bool) -> str:
    def select(key: str, label: str, options: list[tuple[str, str]], value: str) -> str:
        opts = "".join(f"<option value='{esc(v)}'{' selected' if v == value else ''}>{esc(lbl)}</option>" for v, lbl in options)
        return (f"<label class='f' for='{pop_id}-{key}'>{esc(label)}</label>"
                f"<select id='{pop_id}-{key}' data-change='setting' data-key='{key}'>{opts}</select>")
    L = ws.lang
    parts = []
    if include_asr:
        parts += [select("language", t(L, "set_language"), [(k, t(L, f"lang_{k}")) for k in ("auto", "ar", "he", "en")],
                         ws.settings["language"]),
                  select("model", t(L, "set_model"), [("turbo", t(L, "model_turbo")), ("large-v3", t(L, "model_large"))],
                         ws.settings["model"]),
                  select("device", t(L, "set_device"), [(k, t(L, f"device_{k}")) for k in ("auto", "mps", "cpu")],
                         ws.settings["device"])]
    parts.append(select("ui", t(L, "set_ui"), list(UI_LANGUAGES.items()), L))
    return f"<div class='rq-pop' id='{pop_id}' hidden role='dialog' aria-label='{esc(t(L, 'settings'))}'>{''.join(parts)}</div>"


def render_top(ws, wf) -> str:
    L = ws.lang
    left = (f"<div class='brand'><span class='mark' aria-hidden='true'>R</span>{esc(t(L, 'brand'))}</div>"
            f"<span class='proto'>{esc(t(L, 'disclaimer'))}</span><span class='grow'></span>")
    right = ""
    if ws.screen in ("new", "processing"):
        if ws.screen == "new":
            right = (f"<div class='menuwrap'><button class='tbtn' data-toggle='pop-settings' aria-haspopup='dialog' "
                     f"aria-expanded='false'>{icon('gear', 16)}{esc(t(L, 'settings'))}</button>"
                     f"{_settings_pop(ws, 'pop-settings', True)}</div>")
    elif ws.review is not None:
        c = wf.summary_counts(ws)
        pct = round(100 * c["reviewed"] / max(c["total"], 1))
        right = (f"<div class='tprog' title='{esc(t(L, 'reviewed_progress', n=c['reviewed'], total=c['total']))}'>"
                 f"<span>{esc(t(L, 'reviewed_progress', n=c['reviewed'], total=c['total']))}</span>"
                 f"<div class='bar'><i style='width:{pct}%'></i></div></div>")
        if ws.screen == "review":
            right += f"<button class='tbtn' data-act='transcript'>{icon('list', 16)}{esc(t(L, 'full_transcript'))}</button>"
        if ws.screen != "done":
            menu = [("summary", "m_summary")]
            if ws.screen == "review":
                menu += [("reset", "m_reset")]
            items = "".join(f"<button class='mi' data-act='{a}'>{esc(t(L, k))}</button>" for a, k in menu)
            if ws.screen == "review":
                items += f"<button class='mi' data-view='details'>{esc(t(L, 'm_details'))}</button>"
            ui_sel = _settings_pop(ws, "pop-ui-inner", False).replace("class='rq-pop'", "class='inline'").replace(" hidden", "")
            items += f"<div class='sep'></div>{ui_sel}<div class='sep'></div><button class='mi' data-act='new'>{esc(t(L, 'm_new'))}</button>"
            right += (f"<div class='menuwrap'><button class='tbtn icon' data-toggle='pop-menu' aria-haspopup='menu' "
                      f"aria-expanded='false' aria-label='{esc(t(L, 'menu'))}'>{icon('more', 18)}</button>"
                      f"<div class='rq-pop' id='pop-menu' hidden role='menu'>{items}</div></div>")
    return f"<div class='top' dir='{direction(L)}'>{left}{right}</div>"


def render_new_head(ws) -> str:
    L = ws.lang

    def opt(mode: str, ic: str, title: str, hint: str) -> str:
        return (f"<button class='opt' data-act='mode' data-value='{mode}' aria-pressed='{str(ws.input_mode == mode).lower()}'>"
                f"<span class='ic'>{icon(ic, 22)}</span><span><b>{esc(t(L, title))}</b><span>{esc(t(L, hint))}</span></span></button>")
    return (f"<div class='nh' dir='{direction(L)}'><h1>{esc(t(L, 'new_title'))}</h1><p>{esc(t(L, 'new_sub'))}</p>"
            f"<div class='opts'>{opt('record', 'mic', 'opt_record', 'opt_record_hint')}"
            f"{opt('upload', 'upload', 'opt_upload', 'opt_upload_hint')}</div>"
            f"<div class='note'>{esc(t(L, 'consent_notice'))}</div></div>")


def render_new_foot(ws, media_url=None, agreed: bool = False) -> str:
    L = ws.lang
    rows = []
    if ws.pending:
        p = ws.pending
        badge = f" · {esc(t(L, 'demo_badge'))}" if p.source == "demo" else ""
        preview = (f"<audio controls preload='metadata' src='{esc(media_url(p.preview_token))}'></audio>"
                   if p.preview_token and media_url else "")
        rows.append(f"<div class='ready' role='status'><span class='ok'>{icon('check', 18)}</span>"
                    f"<span class='grow'><b>{esc(t(L, 'ready_audio'))}</b> · {esc(p.name)}{badge} · {fmt_time(p.duration_s)}</span>"
                    f"{preview}<button class='link' data-act='remove_audio'>{esc(t(L, 'remove'))}</button></div>")
    msg = f"<div class='msg err' role='alert'>{esc(ws.intake_error)}</div>" if ws.intake_error else ""
    demos = "".join(f"<button class='link' data-act='demo' data-value='{d}'>{esc(t(L, d.replace('demo', 'demo_')))}</button>"
                    for d in ("demo1", "demo2"))
    return (f"<div class='nf' dir='{direction(L)}' data-scope>{''.join(rows)}{msg}"
            f"<div class='startrow'><div class='field'><label for='rq-reviewer'>{esc(t(L, 'reviewer_label'))}</label>"
            f"<input id='rq-reviewer' type='text' data-field='reviewer' data-change='reviewer' maxlength='64' autocomplete='off' "
            f"value='{esc(ws.reviewer)}' placeholder='{esc(t(L, 'reviewer_ph'))}'></div>"
            f"<button class='rq-btn rq-primary' data-act='start' data-ev='submit' data-once {'disabled' if ws.busy else ''}>"
            f"{esc(t(L, 'start'))}</button></div>"
            f"<label class='note'><input type='checkbox' id='rq-consent' data-change='consent' {'checked' if agreed else ''}> "
            f"{esc(t(L, 'consent_confirm'))}</label>"
            f"<div class='demo'>{esc(t(L, 'demo_link'))} {demos}</div>"
            f"<div class='note'>{esc(t(L, 'synthetic_note'))}</div></div>")


def render_processing(ws) -> str:
    L = ws.lang
    pr = ws.progress or {}
    err = pr.get("error")
    if err:
        detail = t(L, f"err_{err['code']}") if f"err_{err['code']}" in STRINGS["en"] else t(L, "err_generic")
        return (f"<div class='proc' dir='{direction(L)}' data-scope><div class='failic'>{icon('alert', 26)}</div>"
                f"<h2>{esc(t(L, 'fail_title'))}</h2><div class='sub'>{esc(detail)}</div>"
                f"<div class='row'><button class='rq-btn' data-act='back'>{esc(t(L, 'back'))}</button>"
                f"<button class='rq-btn rq-primary' data-act='start' data-ev='submit' data-once>{esc(t(L, 'retry'))}</button></div></div>")
    stage = pr.get("stage", "validate")
    total = 6
    step = min(int(pr.get("step", 1)), total)
    title = t(L, "st_wait") if pr.get("waiting") else t(L, f"st_{stage}")
    elapsed = int(time.time() - pr.get("started", time.time()))
    done_steps = step - 1 if stage != "done" else total
    return (f"<div class='proc' dir='{direction(L)}' role='status' aria-live='polite'>"
            f"<div class='wave' aria-hidden='true'><i></i><i></i><i></i><i></i><i></i></div>"
            f"<h2>{esc(title)}</h2><div class='sub'>{esc(t(L, 'step', n=step, total=total))} · "
            f"{esc(t(L, 'elapsed', t=fmt_time(elapsed)))}</div>"
            f"<div class='pbar' role='progressbar' aria-valuemin='0' aria-valuemax='{total}' aria-valuenow='{done_steps}'>"
            f"<i style='width:{round(100 * done_steps / total)}%'></i></div></div>")


def _highlight(seg: dict, attention_only: bool = False) -> str:
    if seg["corrected"] or not seg["words"]:
        return esc(seg["text"])
    marks: dict[int, str] = {}
    for w in seg["warnings"]:
        if w.get("source") != "guardrails" or w.get("review_status", "open") != "open":
            continue
        if not (w.get("requires_confirmation") or w["severity"] == "critical"):
            continue
        for i in w.get("word_indices", []):
            if marks.get(i) != "critical":
                marks[i] = "critical" if w["severity"] == "critical" else "warning"
    return " ".join(f"<mark class='{marks[i]}'>{esc(x['text'])}</mark>" if i in marks else esc(x["text"])
                    for i, x in enumerate(seg["words"]))


def _warning_card(ws, wf, seg: dict) -> str:
    L = ws.lang
    req = wf.required_warnings(seg)
    if not req:
        return ""
    i = max(0, min(ws.warn_index, len(req) - 1))
    w = req[i]
    is_open = w.get("review_status", "open") == "open"
    kind = warning_kind(w)
    sev = "done" if not is_open else ("critical" if w["severity"] == "critical" else "warning")
    nav = ""
    if len(req) > 1:
        nav = (f"<span class='cnt'><button data-act='warn_nav' data-value='-1' aria-label='‹' {'disabled' if i == 0 else ''}>"
               f"{icon('left' if direction(L) == 'ltr' else 'right', 16)}</button>{esc(t(L, 'w_count', i=i + 1, n=len(req)))}"
               f"<button data-act='warn_nav' data-value='1' aria-label='›' {'disabled' if i == len(req) - 1 else ''}>"
               f"{icon('right' if direction(L) == 'ltr' else 'left', 16)}</button></span>")
    flagged = f"<q dir='{direction(seg['lang'])}'>{esc(w['text'])}</q>"
    body = f"<div class='wtxt'>{esc(t(L, 'e_' + kind))} {flagged}</div>"
    actions = ""
    if is_open:
        sugg = ""
        for k, s in enumerate(w.get("suggestions") or []):
            sugg += (f"<span class='sugg'><span>{esc(t(L, 'suggested'))}:</span><span class='to' dir='{direction(seg['lang'])}'>"
                     f"{esc(s['text'])}</span><button class='rq-btn rq-small' data-act='apply' data-warning='{esc(w['id'])}' "
                     f"data-index='{k}'>{esc(t(L, 'apply'))}</button></span>")
        more_id = f"more-{w['id']}"
        more = (f"<div class='wmore' id='{more_id}' hidden data-scope>"
                + (f"<button class='rq-btn rq-small' data-act='keep' data-warning='{esc(w['id'])}'>{esc(t(L, 'keep_wording'))}</button>"
                   if w.get("suggestions") else "")
                + f"<button class='rq-btn rq-small' data-act='fixed' data-warning='{esc(w['id'])}'>{esc(t(L, 'fixed_by_edit'))}</button>"
                f"<input type='text' data-field='reason' maxlength='200' placeholder='{esc(t(L, 'dismiss_ph'))}' "
                f"aria-label='{esc(t(L, 'dismiss_ph'))}'><button class='rq-btn rq-small' data-act='dismiss' data-warning='{esc(w['id'])}'>"
                f"{esc(t(L, 'dismiss_submit'))}</button></div>")
        actions = (f"{sugg}<div class='wact'><button class='rq-btn rq-small rq-primary' data-act='confirm' data-warning='{esc(w['id'])}'>"
                   f"{icon('check', 16)}{esc(t(L, 'confirm'))}</button>"
                   f"<button class='link' data-more='{more_id}' aria-expanded='false'>{esc(t(L, 'more'))}</button>"
                   f"<button class='link' data-view='details'>{esc(t(L, 'm_details'))}</button></div>{more}")
    else:
        actions = f"<div class='done-note'>{icon('check', 16)}{esc(t(L, 'w_resolved'))}</div>"
    return (f"<div class='wcard {sev}' role='group'><div class='wtop'><span class='dot {sev}'></span>"
            f"<b>{esc(t(L, 'w_' + kind))}</b><span class='grow'></span>{nav}</div>{body}{actions}</div>")


def _details(ws, wf, seg: dict) -> str:
    L = ws.lang
    c = seg["confidence"]
    rows = [(t(L, "d_segment"), seg["id"]), (t(L, "d_time"), f"{fmt_ts(seg['start'])} – {fmt_ts(seg['end'])}"),
            (t(L, "d_lang"), f"{seg['lang']} · {t(L, 'd_lang_note')}")]
    if c.get("mean_word_probability") is not None:
        rows.append((t(L, "d_confidence"), f"{c['mean_word_probability']:.2f} (min {c['min_word_probability']:.2f})"))
    dl = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in rows)
    items = []
    for w in seg["warnings"]:
        if w.get("source") != "guardrails":
            continue
        d = w.get("details", {})
        tech = [w["type"], w["severity"], w.get("review_status", "")]
        if d.get("probability") is not None:
            tech.append(f"{t(L, 'd_confidence')} {d['probability']:.2f}")
        for s in w.get("suggestions") or []:
            tech.append(f"{t(L, 'd_similarity')} {s['text']} {s['score']:.2f}")
        items.append(f"<li>{esc(t(L, 'w_' + warning_kind(w)))} <q dir='{direction(seg['lang'])}'>{esc(w['text'])}</q> "
                     f"<span class='tech'>{esc(' · '.join(tech))}</span></li>")
    log = [e for e in ws.review.transcript.get("review_log", []) if e.get("segment_id") == seg["id"]][-4:]
    hist = "".join(f"<li><span class='tech'>{esc(e['at'][11:19])}</span> {esc(e['event'].replace('_', ' '))} · {esc(e['by'])}</li>"
                   for e in log)
    return (f"<div class='details' hidden><dl>{dl}</dl><h3>{esc(t(L, 'd_notes'))}</h3>"
            f"<ul>{''.join(items) or '<li>' + esc(t(L, 'd_none')) + '</li>'}</ul>"
            f"<h3>{esc(t(L, 'd_history'))}</h3><ul>{hist or '<li>' + esc(t(L, 'd_none')) + '</li>'}</ul>"
            f"<div><button class='rq-btn rq-small' data-view='main'>{esc(t(L, 'back_to_edit'))}</button></div></div>")


def _speaker_row(L: str, seg: dict) -> str:
    """Who said this unit: the automatic proposal and the clinician's decision (three buttons)."""
    sp = seg.get("speaker")
    if not sp or not seg["text"].strip():
        return ""
    verified = sp["status"] in ("confirmed", "corrected")
    current = sp["role"] if verified else (sp["proposed_role"] if sp["status"] == "proposed" else "")
    buttons = "".join(f"<button class='rq-btn rq-small' data-act='speaker' data-value='{r}' "
                      f"aria-pressed='{str(verified and r == sp['role']).lower()}'>{esc(t(L, 'spk_' + r))}</button>"
                      for r in ("doctor", "patient", "unknown"))
    hint = t(L, "spk_ok", role=t(L, "spk_" + sp["role"])) if verified else (
        t(L, "spk_proposed", role=t(L, "spk_" + current)) if current else t(L, "spk_check"))
    return f"<div class='rv-spk row'><b>{esc(t(L, 'spk_label'))}</b><span>{esc(hint)}</span>{buttons}</div>"


def render_review(ws, wf, media_url) -> str:
    L = ws.lang
    if ws.review is None:
        return ""
    seg = wf.segment(ws)
    n = len(ws.review.segments)
    reviewed = seg["review"]["status"] == "reviewed"
    status = (f"<span class='pill ok'>{esc(t(L, 'status_reviewed'))}</span>" if reviewed
              else f"<span class='pill'>{esc(t(L, 'status_todo'))}</span>")
    text = wf.editor_text(ws)
    sdir = direction(seg["lang"])
    play_i, pause_i = icon("play", 18), icon("pause", 18)
    player = (f"<div class='player' data-start='{seg['start']}' data-end='{seg['end']}'>"
              f"<button class='pbtn' data-player='toggle' data-state='false' aria-label='{esc(t(L, 'play'))}' "
              f"data-play-label='{esc(t(L, 'play'))}' data-pause-label='{esc(t(L, 'pause'))}' "
              f"data-play-icon=\"{esc(play_i)}\" data-pause-icon=\"{esc(pause_i)}\">{play_i}</button>"
              f"<button class='pbtn ghost' data-player='replay' aria-label='{esc(t(L, 'replay'))}'>{icon('replay', 16)}</button>"
              f"<div class='seek' aria-hidden='true'><i></i></div><span class='ptime'>0:00 / {fmt_time(seg['end'] - seg['start'])}</span>"
              f"<button class='link' data-player='full' aria-pressed='false'>{esc(t(L, 'full_rec'))}</button></div>"
              f"<audio id='rq-audio' preload='auto' src='{esc(media_url(ws.media_token))}'></audio>")
    unsaved = (f"<span class='unsaved' {'hidden' if seg['id'] not in ws.drafts else ''}>{esc(t(L, 'unsaved'))} · "
               f"<button class='link' data-act='discard'>{esc(t(L, 'discard'))}</button></span>")
    editor = (f"<div class='ed' data-key='{esc(seg['id'])}' data-text='{esc(text)}' data-saved='{esc(seg['text'])}' "
              f"data-original='{esc(seg['original_text'])}'>"
              f"<textarea class='page' dir='{sdir}' aria-label='{esc(t(L, 'seg_pos', i=ws.index + 1, n=n))}'>{esc(text)}</textarea>"
              f"<textarea id='rq-ed-text' data-field='text' hidden aria-hidden='true' tabindex='-1'>{esc(text)}</textarea>"
              f"<div class='ed-foot'><button class='link' data-ed='original' data-show='{esc(t(L, 'show_original'))}' "
              f"data-back='{esc(t(L, 'back_to_edit'))}'>{esc(t(L, 'show_original'))}</button>{unsaved}<span class='grow'></span>"
              f"<span class='parts' hidden data-tpl='{esc(t(L, 'part', i='{i}', n='{n}'))}'>"
              f"<button data-part='-1' aria-label='‹'>‹</button><span></span><button data-part='1' aria-label='›'>›</button></span>"
              f"</div></div>")
    msg = ""
    if ws.message:
        kind, text_msg = ws.message
        msg = f"<div class='msg {kind}' role='{'alert' if kind == 'err' else 'status'}'>{esc(text_msg)}</div>"
    else:
        msg = "<div class='msg' role='status'></div>"
    last = ws.index == n - 1
    foot = (f"<div class='rv-foot' data-scope><label class='chk'><input type='checkbox' data-field='checked' "
            f"{'checked' if wf.ticked(ws) else ''}>{esc(t(L, 'checked'))}</label><span class='grow'></span>"
            f"<button class='rq-btn' data-act='prev' {'disabled' if ws.index == 0 else ''}>{esc(t(L, 'prev'))}</button>"
            f"<button class='rq-btn rq-primary' data-act='save_next'>{esc(t(L, 'save_finish' if last else 'save_next'))}</button></div>")
    modal = ""
    if ws.confirm_new:
        modal = (f"<div class='modal-bg'><div class='modal' role='dialog' aria-modal='true'><h3>{esc(t(L, 'n_title'))}</h3>"
                 + (f"<p>{esc(t(L, 'n_drafts', n=len(ws.drafts)))}</p>" if ws.drafts else "")
                 + f"<p>{esc(t(L, 'n_saved'))}</p><div class='row'><button class='rq-btn' data-act='new_cancel'>"
                 f"{esc(t(L, 'n_keep'))}</button><button class='rq-btn rq-primary' data-act='new_confirm'>{esc(t(L, 'n_go'))}</button>"
                 f"</div></div></div>")
    head = (f"<div class='rv-head'><b>{esc(t(L, 'seg_pos', i=ws.index + 1, n=n))}</b><span>{fmt_ts(seg['start'])}</span>"
            f"{status}</div>") + _speaker_row(L, seg)
    return (f"<div class='rv' dir='{direction(L)}' data-scope>{head}{player}"
            f"<div class='rv-main' style='display:contents'>{editor}{_warning_card(ws, wf, seg)}{msg}{foot}</div>"
            f"{_details(ws, wf, seg)}{modal}</div>")


def render_transcript(ws, wf) -> str:
    L = ws.lang
    if ws.review is None:
        return ""
    rows = []
    for i, seg in enumerate(ws.review.segments):
        attention = bool(wf.open_required(seg)) or seg["review"]["status"] != "reviewed" or seg["id"] in ws.drafts
        if ws.filter_attention and not attention:
            continue
        reviewed = seg["review"]["status"] == "reviewed"
        st = icon("check", 16) if reviewed else ("<span class='dot critical'></span>" if any(
            w["severity"] == "critical" for w in wf.open_required(seg)) else
            ("<span class='dot'></span>" if wf.open_required(seg) else ""))
        rows.append(f"<button class='row-seg' data-act='open' data-value='{esc(seg['id'])}' "
                    f"aria-current='{str(i == ws.index).lower()}'><span class='tm'>{fmt_ts(seg['start'])}</span>"
                    f"<span class='tx' dir='{direction(seg['lang'])}'>{_highlight(seg)}</span><span class='st'>{st}</span></button>")
    if not rows:
        rows = [f"<div class='msg info'>{esc(t(L, 't_empty'))}</div>"]
    return (f"<div class='tr' dir='{direction(L)}'><div class='tr-head'><h2>{esc(t(L, 't_title'))}</h2><span class='grow'></span>"
            f"<label class='switch'><input type='checkbox' data-change='filter' {'checked' if ws.filter_attention else ''}>"
            f"{esc(t(L, 't_filter'))}</label><button class='rq-btn rq-small' data-act='to_review'>{esc(t(L, 't_back'))}</button></div>"
            f"<div class='pg-list' data-paged role='list'>{''.join(rows)}</div>"
            f"<nav class='pg-nav'><button class='rq-btn rq-small' data-pg='-1' aria-label='‹'>‹</button>"
            f"<span class='legend'><span><span class='dot critical'></span>{esc(t(L, 'legend_attention'))}</span>"
            f"<span>{icon('check', 14)}{esc(t(L, 'legend_reviewed'))}</span></span>"
            f"<span data-pageinfo data-tpl='{esc(t(L, 'page', i='{i}', n='{n}'))}'></span>"
            f"<button class='rq-btn rq-small' data-pg='1' aria-label='›'>›</button></nav></div>")


def render_summary(ws, wf) -> str:
    L = ws.lang
    if ws.screen == "done" and ws.exported:
        return (f"<div class='rq-summary' dir='{direction(L)}'><div class='donec'><div class='big'>{icon('check', 30)}</div>"
                f"<h1>{esc(t(L, 'done_title'))}</h1><p>{esc(t(L, 'done_sub'))}</p>"
                f"<p>{esc(t(L, 'done_where'))}</p><div class='path'>{esc(ws.exported['folder'])}</div>"
                f"<button class='rq-btn rq-primary' data-act='new_confirm'>{esc(t(L, 'done_new'))}</button></div></div>")
    if ws.review is None:
        return ""
    c = wf.summary_counts(ws)
    complete = c["reviewed"] == c["total"] and not c["confirmations"] and not c["critical"] and not c["drafts"]

    def stat(v, key, bad=False, good=False):
        return f"<div class='stat{' bad' if bad else ''}{' good' if good else ''}'><b>{v}</b><span>{esc(t(L, key))}</span></div>"
    stats = (stat(f"{c['reviewed']}/{c['total']}", "s_reviewed", good=c["reviewed"] == c["total"])
             + stat(c["corrected"], "s_corrected") + stat(c["confirmations"], "s_confirm", bad=bool(c["confirmations"]))
             + stat(c["critical"], "s_critical", bad=bool(c["critical"])))
    if c["drafts"]:
        stats += stat(c["drafts"], "s_unsaved", bad=True)
    blockers = ("<ul class='blockers' role='alert'>" + "".join(f"<li>{esc(b)}</li>" for b in ws.blockers) + "</ul>"
                if ws.blockers else "")
    if not complete:
        body = (f"<p class='lead'>{esc(t(L, 's_incomplete'))}</p>{blockers}<div class='row'>"
                f"<button class='rq-btn rq-primary' data-act='next_attention'>{esc(t(L, 's_goto'))}</button>"
                f"<button class='rq-btn' data-act='to_review'>{esc(t(L, 's_back'))}</button></div>")
    else:
        body = (f"<p class='lead'>{esc(t(L, 's_ready'))}</p><div data-scope style='display:flex;flex-direction:column;gap:14px'>"
                f"<div class='field'><label for='rq-sum-reviewer'>{esc(t(L, 's_reviewer'))}</label>"
                f"<input id='rq-sum-reviewer' type='text' data-field='reviewer' maxlength='64' value='{esc(ws.reviewer)}'></div>"
                f"<label class='chk'><input type='checkbox' data-field='attest'>{esc(t(L, 's_attest'))}</label>{blockers}"
                f"<div class='row'><button class='rq-btn rq-primary' data-act='approve'>{esc(t(L, 's_approve'))}</button>"
                f"<button class='rq-btn' data-act='to_review'>{esc(t(L, 's_back'))}</button></div>"
                f"<div class='note'>{esc(t(L, 's_note'))}</div></div>")
    return f"<div class='rq-summary' dir='{direction(L)}'><h1>{esc(t(L, 's_title'))}</h1><div class='stats'>{stats}</div>{body}</div>"
