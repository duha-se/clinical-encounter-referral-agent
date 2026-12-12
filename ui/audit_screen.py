"""Audit-log screen (Person 4): integrity status plus the encounter's events."""
from __future__ import annotations

from core.audit_log import AuditLogError
from ui.layout import ScreenContext


def render(ctx: ScreenContext) -> None:
    import streamlit as st

    tr, enc = ctx.tr, ctx.encounter
    st.subheader(tr.t("nav.audit"))
    if enc is None:
        st.info(tr.t("common.no_encounter"))
        return
    try:
        status = ctx.audit.verify_chain()
        events = ctx.audit.events(enc.encounter_id)
    except AuditLogError:
        st.error(tr.t("error.generic"))
        return
    if status.ok:
        st.success(tr.t("audit.chain_ok", count=status.checked))
    else:
        st.error(tr.t("audit.chain_broken", id=status.broken_at))
    if not events:
        st.info(tr.t("audit.empty"))
        return
    st.dataframe(
        [
            {
                tr.t("audit.col_time"): e.ts,
                tr.t("audit.col_stage"): e.stage,
                tr.t("audit.col_event"): e.event_type,
                tr.t("audit.col_actor"): e.actor,
                tr.t("audit.col_sources"): ", ".join(map(str, e.source_ids)),
            }
            for e in events
        ],
        hide_index=True,
    )
