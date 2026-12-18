"""Demo screen (Person 4): runs one whole visit step by step. Shown only with RAFIQ_DEMO=1.

Also a reference for the real screens: how to call the orchestrator, keep the encounter in the session and
show blocked steps with ``blocked_message``.
"""
from __future__ import annotations

from core.demo_flow import STEPS, DemoRun
from ui.layout import KEY_ENCOUNTER, ScreenContext, blocked_message, explain_reasons

KEY_DEMO, KEY_DEMO_LAST = "demo_run", "demo_last"


def render(ctx: ScreenContext) -> None:
    import streamlit as st

    tr, state = ctx.tr, ctx.state
    run = state.get(KEY_DEMO)
    if not isinstance(run, DemoRun):
        run = state[KEY_DEMO] = DemoRun(ctx.orchestrator, ctx.doctor_id)
    run.doctor_id = ctx.doctor_id

    st.subheader(tr.t("nav.demo"))
    st.caption(tr.t("demo.intro"))
    for i, step in enumerate(STEPS):
        mark = "⏭️" if step.id in run.skipped else "✅" if i < run.index else ("▶️" if i == run.index else "⬜")
        st.text(f"{mark} {i + 1}. {tr.t('demo.step_' + step.id)}")

    left, right = st.columns(2)
    if not run.finished and left.button(tr.t("demo.run_next"), key="demo_next"):
        outcome = run.advance()
        state[KEY_DEMO_LAST] = outcome
        if run.encounter is not None:
            ctx.set_encounter(run.encounter)
        st.rerun()
    if right.button(tr.t("demo.restart"), key="demo_restart"):
        state.pop(KEY_DEMO, None)
        state.pop(KEY_DEMO_LAST, None)
        state[KEY_ENCOUNTER] = None
        st.rerun()

    outcome = state.get(KEY_DEMO_LAST)
    if outcome is not None:
        if outcome.as_expected and not outcome.step.expect_ok:
            st.info(tr.t("demo.result_blocked", reasons=tr.t("common.list_separator").join(explain_reasons(tr, outcome.result.reasons))))
        elif outcome.as_expected:
            st.success(tr.t("demo.result_ok"))
        else:
            st.error(blocked_message(tr, outcome.result.reasons) if outcome.result.reasons else tr.t("error.generic"))

    enc = run.encounter
    if run.finished and enc is not None and enc.referral:
        ref = enc.referral
        st.success(tr.t("demo.finished"))
        st.subheader(tr.t("demo.card_title"))
        card = ref["patient_card"]
        codes = ", ".join(f"{c['authority']}: {c['code']}" for c in ref["service"]["codes"])
        rows = [
            (tr.t("demo.card_service"), ref["service"]["name"][tr.lang]),
            (tr.t("demo.card_codes"), codes),
            (tr.t("demo.card_where"), card["where_to_book"]),
            (tr.t("demo.card_bring"), "؛ ".join(card["what_to_bring"]) if tr.lang == "ar" else "; ".join(card["what_to_bring"])),
            (tr.t("demo.card_cost"), card["how_much"]),
            (tr.t("demo.card_coverage"), card["coverage_confirmed_by"]),
            (tr.t("demo.card_appointment"), card["appointment_confirmed_by"]),
            (tr.t("demo.card_support"), "; ".join(s["description"] for s in ref["support"]) or "-"),
        ]
        for label, value in rows:
            st.text(f"{label}: {value}")  # plain text: nothing from a module is ever rendered as Markdown or HTML
