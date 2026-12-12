"""Streamlit entry point: ``streamlit run app.py`` (add ``RAFIQ_DEMO=1`` until modules are wired).

Create doctor accounts first: ``python3 -m core.auth add DOCTOR_ID``.
"""
from __future__ import annotations

import os
from pathlib import Path

import streamlit as st

from core.audit_log import AuditLog
from core.auth import DoctorRegistry, default_doctors_path
from core.orchestrator import Orchestrator, OrchestratorConfig
from core.wiring import load_modules
from i18n.loader import Translator
from ui import layout, login

ROOT = Path(__file__).resolve().parent


@st.cache_resource
def get_services() -> tuple[Orchestrator, AuditLog, DoctorRegistry]:
    """Built once per server process. Paths come from env vars; there are no secrets in code."""
    audit = AuditLog()  # honours RAFIQ_AUDIT_DB, defaults to data/audit.db
    registry = DoctorRegistry.from_file(default_doctors_path(), allow_missing=True)  # RAFIQ_AUTH_SECRET optional
    modules = load_modules()
    audio_root = Path(os.environ.get("RAFIQ_AUDIO_ROOT") or ROOT / "data" / "sample_audio")
    orchestrator = Orchestrator(
        transcriber=modules.transcriber,
        note_drafter=modules.note_drafter,
        referral_service=modules.referral_service,
        audit=audit,
        config=OrchestratorConfig(audio_root=audio_root),
        verifier=registry,
    )
    return orchestrator, audit, registry


def main() -> None:
    orchestrator, audit, registry = get_services()
    state = st.session_state
    layout.init_session(state, st.query_params)
    tr = Translator(state[layout.KEY_LANG])

    principal = login.current_principal(state, registry, audit)
    if principal is None:  # nothing patient-related is rendered before sign-in
        layout.configure_page(tr)
        layout.render_language_selector(tr, state)
        login.render_login(tr=tr, state=state, registry=registry, audit=audit)
        return

    page = layout.render_shell(
        tr=tr, state=state,
        sidebar_extra=lambda: login.render_account_box(tr=tr, state=state, audit=audit, principal=principal),
    )
    ctx = layout.ScreenContext(tr=tr, orchestrator=orchestrator, audit=audit, state=state, principal=principal)
    layout.load_screen(page)(ctx)


main()
