"""Streamlit entry point: ``streamlit run app.py`` (add ``RAFIQ_DEMO=1`` until modules are wired)."""
from __future__ import annotations

import os
from pathlib import Path

import streamlit as st

from core.audit_log import AuditLog
from core.orchestrator import Orchestrator, OrchestratorConfig
from core.wiring import load_modules
from i18n.loader import Translator
from ui import layout

ROOT = Path(__file__).resolve().parent


@st.cache_resource
def get_services() -> tuple[Orchestrator, AuditLog]:
    """Built once per server process. Paths come from env vars; there are no secrets in code."""
    audit = AuditLog()  # honours RAFIQ_AUDIT_DB, defaults to data/audit.db
    modules = load_modules()
    audio_root = Path(os.environ.get("RAFIQ_AUDIO_ROOT") or ROOT / "data" / "sample_audio")
    orchestrator = Orchestrator(
        transcriber=modules.transcriber,
        note_drafter=modules.note_drafter,
        referral_service=modules.referral_service,
        audit=audit,
        config=OrchestratorConfig(audio_root=audio_root),
    )
    return orchestrator, audit


def main() -> None:
    orchestrator, audit = get_services()
    state = st.session_state
    layout.init_session(state, st.query_params, demo=layout.demo_enabled())
    tr = Translator(state[layout.KEY_LANG])
    page = layout.render_shell(tr=tr, state=state)
    ctx = layout.ScreenContext(tr=tr, orchestrator=orchestrator, audit=audit, state=state)
    layout.load_screen(page)(ctx)


main()
