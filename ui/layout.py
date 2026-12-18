"""App shell: navigation rules, RTL styling, session handling and the Streamlit frame.

Everything except :func:`render_shell` is framework-free so it can be unit
tested without Streamlit. Screens from Persons 1-3 plug in by exposing
``render(ctx: ScreenContext) -> None`` in ``ui/review_screen.py``,
``ui/note_screen.py`` and ``ui/referral_screen.py``; until a module exists a
placeholder is shown.
"""
from __future__ import annotations

import importlib
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, MutableMapping, Sequence

from core.audit_log import AuditLog
from core.orchestrator import Encounter, Orchestrator, State
from i18n.loader import LANGUAGES, Translator, normalize_language

PAGE_IDS = ("transcript", "note", "referral", "audit", "demo")
KEY_LANG, KEY_PAGE, KEY_ENCOUNTER, KEY_DOCTOR = "lang", "page", "encounter", "doctor_id"
DEFAULT_DOCTOR = "doctor"

_PAGES_BY_STATE: Mapping[State | None, tuple[str, ...]] = {
    None: ("transcript", "audit"),
    State.CREATED: ("transcript", "audit"),
    State.TRANSCRIBED: ("transcript", "note", "audit"),
    State.NOTE_DRAFTED: ("transcript", "note", "audit"),
    State.NOTE_REJECTED: ("transcript", "note", "audit"),
    State.NOTE_APPROVED: ("transcript", "note", "referral", "audit"),
    State.REFERRAL_READY: ("transcript", "note", "referral", "audit"),
    State.COMPLETED: ("transcript", "note", "audit"),
}
_DEFAULT_PAGE: Mapping[State | None, str] = {
    None: "transcript", State.CREATED: "transcript", State.TRANSCRIBED: "transcript",
    State.NOTE_DRAFTED: "note", State.NOTE_REJECTED: "note", State.NOTE_APPROVED: "referral",
    State.REFERRAL_READY: "referral", State.COMPLETED: "note",
}
_SCREEN_MODULES = {
    "transcript": "ui.review_screen",
    "note": "ui.note_screen",
    "referral": "ui.referral_screen",
    "audit": "ui.audit_screen",
    "demo": "ui.demo_screen",
}
_KNOWN_STATES = frozenset(s.value for s in State)
_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_DOCTOR_DROP_RE = re.compile(r"[^A-Za-z0-9_.@-]")


# --------------------------------------------------------------------------
# Navigation
# --------------------------------------------------------------------------
def demo_enabled() -> bool:
    """The demo page exists only when RAFIQ_DEMO=1."""
    return os.environ.get("RAFIQ_DEMO") == "1"


def available_pages(state: State | None, demo: bool = False) -> tuple[str, ...]:
    """Pages the user may open in this encounter state (plus the demo page in demo mode)."""
    pages = _PAGES_BY_STATE[state]
    return pages + ("demo",) if demo else pages


def default_page(state: State | None, demo: bool = False) -> str:
    if demo and state in (None, State.CREATED):
        return "demo"
    return _DEFAULT_PAGE[state]


def sanitize_page(requested: Any, state: State | None, demo: bool = False) -> str:
    """Return ``requested`` only if it is an allowed page; else the state's default.

    Guards against URL or session tampering (``?page=referral`` before approval).
    """
    if isinstance(requested, str) and requested in available_pages(state, demo):
        return requested
    return default_page(state, demo)


# --------------------------------------------------------------------------
# RTL styling
# --------------------------------------------------------------------------
# Text direction goes on the CONTENT of the sidebar and of the page, never on Streamlit's layout containers
# (.stApp, stAppViewContainer, stSidebar). Streamlit sizes and collapses the sidebar itself (width 300px; collapsed:
# min/max-width 0 plus translateX(-width)). The old `direction: rtl` on those containers drew the sidebar on the right
# but still collapsed it 300px to the left, over the page, where its 40px-minimum content stayed visible as a narrow
# column of squeezed text after every rerun (page change, language change, automatic collapse).
_DIRECTED = ('[data-testid="stSidebarContent"], [data-testid="stMain"], [role="dialog"], '
             '[data-baseweb="popover"], [data-testid="stToast"]')

# The sidebar is on the RIGHT in every language. Placement uses the flex order of the layout container only
# (row-reverse), so Streamlit's own width and collapse logic keep working; the collapse is redirected to the right
# edge, the contents of a collapsed sidebar are hidden (not squeezed) and leave the keyboard order, and the width is
# fixed (the resize handle is built for a left-hand sidebar and would drag the wrong way). At Streamlit's mobile
# width the open sidebar is a drawer over the page from the right. Language-independent: the same rules for ar/he/en.
SIDEBAR_WIDTH = "300px"
DRAWER_WIDTH = "min(300px, 85vw)"
SIDEBAR_CSS = (
    '[data-testid="stAppViewContainer"] { flex-direction: row-reverse; }\n'
    '[data-testid="stSidebar"] { overflow: hidden; }\n'
    f'[data-testid="stSidebar"][data-collapsed="false"] {{ width: {SIDEBAR_WIDTH} !important; '
    f'min-width: {SIDEBAR_WIDTH} !important; max-width: {SIDEBAR_WIDTH} !important; '
    'border-inline-start: 1px solid rgba(49, 51, 63, 0.1); }\n'
    '[data-testid="stSidebar"][data-collapsed="true"] { transform: none !important; visibility: hidden; }\n'
    # Streamlit widget labels set `visibility: visible` themselves; hide them too (also removes them from focus).
    '[data-testid="stSidebar"][data-collapsed="true"] * { visibility: hidden !important; }\n'
    '[data-testid="stSidebar"] > :not([data-testid="stSidebarContent"]) { display: none; }\n'
    '[data-testid="stSidebarHeader"] { flex-direction: row-reverse; }\n'
    '[data-testid="stToolbar"] > div { flex-direction: row-reverse; }\n'
    ':is([data-testid="stSidebarCollapseButton"], [data-testid="stExpandSidebarButton"]) [data-testid="stIconMaterial"] '
    '{ display: inline-block; transform: scaleX(-1); }\n'
    '[data-testid="stToastContainer"] { right: auto !important; left: 0; }\n'
    '@media (max-width: 768px) {\n'
    '  [data-testid="stSidebar"][data-collapsed="false"] { position: fixed !important; top: 0; right: 0; bottom: 0; '
    f'height: 100dvh !important; width: {DRAWER_WIDTH} !important; min-width: {DRAWER_WIDTH} !important; '
    f'max-width: {DRAWER_WIDTH} !important; box-shadow: -8px 0 24px rgba(0, 0, 0, 0.18); }}\n'
    '}\n'
)


def page_css(direction: str) -> str:
    """CSS for the whole app. Only the whitelisted direction is interpolated."""
    if direction not in ("rtl", "ltr"):
        raise ValueError("direction must be 'rtl' or 'ltr'")
    return (
        '.stApp { font-family: Arial, "Noto Sans Arabic", "Noto Sans Hebrew", sans-serif; }\n'
        + SIDEBAR_CSS +
        f'{_DIRECTED} {{ direction: {direction}; text-align: start; }}\n'
        # Streamlit aligns headings and captions left by default; follow the language instead (every page).
        '[data-testid="stHeading"], [data-testid="stHeading"] :is(h1, h2, h3, h4, h5, h6), '
        '[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p { text-align: start; }\n'
        # Per-paragraph detection keeps mixed Arabic/Hebrew/English lines readable.
        '[data-testid="stMarkdownContainer"] p, [data-testid="stMarkdownContainer"] li '
        '{ unicode-bidi: plaintext; text-align: start; }\n'
        'code, pre, [data-testid="stCode"], [data-testid="stDataFrame"] '
        '{ direction: ltr; text-align: left; }\n'
    )


# --------------------------------------------------------------------------
# Session
# --------------------------------------------------------------------------
def _first(query: Mapping[str, Any] | None, key: str) -> Any:
    value = query.get(key) if query is not None else None
    return value[0] if isinstance(value, (list, tuple)) and value else value


def sanitize_doctor_id(value: Any) -> str:
    """Turn what the doctor typed into a safe label: spaces become ``_``, other odd characters are dropped.

    It is an audit-log label, not an account. Falls back to ``doctor`` if nothing usable is left.
    """
    if not isinstance(value, str):
        return DEFAULT_DOCTOR
    cleaned = _DOCTOR_DROP_RE.sub("", "_".join(value.split()))[:64]
    return cleaned if any(ch.isascii() and ch.isalnum() for ch in cleaned) else DEFAULT_DOCTOR


def get_encounter(state: Mapping[str, Any]) -> Encounter | None:
    enc = state.get(KEY_ENCOUNTER)
    return enc if isinstance(enc, Encounter) else None


def init_session(state: MutableMapping[str, Any], query: Mapping[str, Any] | None = None, *, demo: bool = False) -> None:
    """Initialise and re-sanitise session values on every run (never trusts stored values)."""
    if KEY_LANG not in state:
        state[KEY_LANG] = normalize_language(_first(query, "lang"))
    state[KEY_LANG] = normalize_language(state[KEY_LANG])
    state[KEY_DOCTOR] = sanitize_doctor_id(state.get(KEY_DOCTOR))
    enc = get_encounter(state)
    state[KEY_ENCOUNTER] = enc
    requested = state.get(KEY_PAGE) or _first(query, "page")
    state[KEY_PAGE] = sanitize_page(requested, enc.state if enc else None, demo)


@dataclass(frozen=True)
class ScreenContext:
    """What every screen receives. ``state`` is the Streamlit session mapping."""

    tr: Translator
    orchestrator: Orchestrator
    audit: AuditLog
    state: MutableMapping[str, Any]

    @property
    def encounter(self) -> Encounter | None:
        return get_encounter(self.state)

    @property
    def doctor_id(self) -> str:
        """The label the doctor entered in the sidebar; pass it as ``decided_by`` to decision steps."""
        return sanitize_doctor_id(self.state.get(KEY_DOCTOR))

    def set_encounter(self, encounter: Encounter) -> None:
        self.state[KEY_ENCOUNTER] = encounter

    def clear_encounter(self) -> None:
        self.state[KEY_ENCOUNTER] = None


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------
def explain_reasons(tr: Translator, reasons: Sequence[str]) -> list[str]:
    """Turn orchestrator reason codes into localized messages; unknown codes never echo."""
    messages: list[str] = []
    for code in reasons:
        base, _, arg = str(code).partition(":")
        key = f"reason.{base}"
        if not _CODE_RE.fullmatch(base) or not tr.has(key):
            messages.append(tr.t("reason.unknown"))
        elif base == "invalid_state":
            label = tr.t(f"state.{arg}") if arg in _KNOWN_STATES else "?"
            messages.append(tr.t(key, state=label))
        else:
            messages.append(tr.t(key))
    return list(dict.fromkeys(messages))


def blocked_message(tr: Translator, reasons: Sequence[str]) -> str:
    return tr.t("error.blocked", reasons=tr.t("common.list_separator").join(explain_reasons(tr, reasons)))


# --------------------------------------------------------------------------
# Screens
# --------------------------------------------------------------------------
def _placeholder(ctx: ScreenContext) -> None:
    import streamlit as st

    st.info(ctx.tr.t("common.not_wired"))


def load_screen(page_id: str) -> Callable[[ScreenContext], None]:
    """Import the screen's ``render`` function, or a placeholder if the module does not exist yet."""
    module_name = _SCREEN_MODULES.get(page_id)
    if module_name is None:
        raise ValueError("unknown page")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name != module_name:  # a missing *dependency* is a real bug: surface it
            raise
        return _placeholder
    render = getattr(module, "render", None)
    if not callable(render):
        raise TypeError(f"{module_name} must define render(ctx)")
    return render


def configure_page(tr: Translator) -> None:
    """Page config, RTL/LTR styling, title and disclaimer. Must run before other Streamlit output."""
    import streamlit as st

    st.set_page_config(page_title=tr.t("app.title"), layout="wide")
    st.markdown(f"<style>{page_css(tr.direction)}</style>", unsafe_allow_html=True)
    st.title(tr.t("app.title"))
    st.caption(tr.t("app.disclaimer"))


def render_language_selector(tr: Translator, state: MutableMapping[str, Any]) -> None:
    """Sidebar language switch; the callback runs before the rerun so the new language applies at once."""
    import streamlit as st

    def on_language() -> None:
        state[KEY_LANG] = normalize_language(state.get("lang_select"))

    state["lang_select"] = state[KEY_LANG]  # canonical state is the single source of truth
    st.sidebar.selectbox(tr.t("lang.label"), LANGUAGES, format_func=lambda c: tr.t(f"lang.{c}"),
                         key="lang_select", on_change=on_language)


def render_shell(*, tr: Translator, state: MutableMapping[str, Any]) -> str:
    """Draw the page chrome and sidebar navigation; return the selected page id."""
    import streamlit as st

    configure_page(tr)
    enc = get_encounter(state)
    current = enc.state if enc else None
    demo = demo_enabled()
    pages = available_pages(current, demo)
    state[KEY_PAGE] = sanitize_page(state.get(KEY_PAGE), current, demo)

    def on_page() -> None:
        latest = get_encounter(state)
        state[KEY_PAGE] = sanitize_page(state.get("page_radio"), latest.state if latest else None, demo)

    def on_doctor() -> None:
        state[KEY_DOCTOR] = sanitize_doctor_id(state.get("doctor_input"))

    render_language_selector(tr, state)
    state["doctor_input"] = state[KEY_DOCTOR]
    st.sidebar.text_input(tr.t("doctor.label"), key="doctor_input", max_chars=64, on_change=on_doctor)
    state["page_radio"] = state[KEY_PAGE]
    with st.sidebar:
        st.radio(tr.t("nav.title"), pages, format_func=lambda p: tr.t(f"nav.{p}"), key="page_radio", on_change=on_page)
        st.caption(f"{tr.t('state.label')}: {tr.t('state.' + (current.value if current else 'created'))}")
    return state[KEY_PAGE]
