"""Referral screen (Person 3): the doctor picks a service and answers the Form 17 question.

* Every action goes through the orchestrator, called on a copy of the encounter. The session
  encounter is replaced only when a step succeeds; a refused step shows its localized reason and
  leaves everything as it was. The orchestrator hands the doctor's choice to ``build_referral``,
  which checks it again: an identifier from a widget is never trusted.
* What this screen computes itself is display only: the suggestions of the approved plan
  (``suggest_referrals``) and the manual search (``manual_search``). Both are read-only and
  change no state.
* The note's text is shown with ``st.text`` only. No widget on this screen renders Markdown or
  HTML built from note text, query text or a value typed by the doctor; there is no
  raw-HTML switch anywhere. Names, codes and card fields come from the catalog and from
  fixed templates, never from the note.
* Widget keys carry the encounter id, so an answer given for one visit can never be
  pre-selected for the next one. The Form 17 question has no default.
* Nothing here invents a value: where a fact is unknown the referral says "ask the secretary".
"""
from __future__ import annotations

import copy
from typing import Any, Callable, Mapping

from core.orchestrator import Encounter, State, StepResult
from services_guide.referral_agent import manual_search, suggest_referrals
from ui.layout import ScreenContext, blocked_message

_LANGS = ("ar", "en", "he")
_STATUS_KEYS = {"verified": "referral.verified", "illustrative": "referral.illustrative",
                "unverified": "referral.unverified"}
_CARD_FIELDS = ("where_to_book", "how_much", "coverage_confirmed_by", "appointment_confirmed_by")


def _lang(tr: Any) -> str:
    return tr.lang if tr.lang in _LANGS else "en"


def _name(names: Mapping[str, str], lang: str) -> str:
    return names.get(lang) or names.get("en") or ""


def _code_line(tr: Any, code: Mapping[str, Any]) -> str:
    """``MOH 73721 - Unverified``. A code is never shown as verified unless the data says so."""
    line = tr.t("referral.code_line", authority=str(code["authority"]).upper(), code=code["code"])
    status = code.get("verification_status", "unverified")
    return f"{line} ({tr.t(_STATUS_KEYS.get(status, 'referral.unverified'))})"


def _option_label(tr: Any, entry: Mapping[str, Any], codes: list[Mapping[str, Any]] | None, partial: bool) -> str:
    label = _name(entry["name"], _lang(tr))
    if codes:
        label += " | " + "; ".join(_code_line(tr, c) for c in codes)
    if partial:
        label += f" | {tr.t('referral.partial')}"
    return label


def _run_step(ctx: ScreenContext, step: Callable[[Encounter], StepResult]) -> None:
    """Run one orchestrator step on a copy; keep its result only if it succeeded."""
    import streamlit as st

    try:
        result = step(copy.deepcopy(ctx.encounter))
        ok = result.ok is True and isinstance(result.encounter, Encounter)
        reasons = tuple(result.reasons)
    except Exception:  # never show the message: it may contain patient text
        st.error(ctx.tr.t("error.generic"))
        return
    if not ok:
        st.error(blocked_message(ctx.tr, reasons))
        return
    ctx.set_encounter(result.encounter)
    st.rerun()


# --------------------------------------------------------------------------
# Pieces
# --------------------------------------------------------------------------
def _render_suggestions(st: Any, tr: Any, note: Mapping[str, Any], suggestions: Mapping[str, Any],
                        options: dict[str, str], partial: set[str]) -> None:
    """The plan's statements and what the catalog found for each. Fills ``options`` with the
    services the doctor may choose; services under review are shown but never offered."""
    st.subheader(tr.t("referral.suggestions_title"))
    if suggestions["status"] == "no_explicit_services":
        st.info(tr.t("referral.no_explicit_services"))
        return
    texts = {s["id"]: s["text"] for section in note["sections"] for s in section["statements"]}
    lang = _lang(tr)
    for item in suggestions["items"]:
        st.text(texts.get(item["statement_id"], ""))  # note text: st.text only
        if item["status"] == "not_found":
            st.info(tr.t("referral.not_found_item"))
        for suggestion in item["suggestions"]:
            if suggestion.get("candidate") and suggestion["service_id"] not in options:
                partial.add(suggestion["service_id"])  # a price-list candidate is never preselected
            label = _option_label(tr, suggestion, suggestion["suggested_codes"], False)
            if suggestion.get("name_ar_source") == "machine_unreviewed":
                label += f" | {tr.t('referral.machine_name')}"
            if suggestion.get("candidate"):
                label += f" | {suggestion['score']:.2f} | {suggestion['reason']}"
            options.setdefault(suggestion["service_id"], label)
            st.text(options[suggestion["service_id"]])
        for review in item["needs_review"]:
            st.warning(tr.t("referral.needs_review_item", service=_name(review["name"], lang)))


def _render_search(st: Any, tr: Any, key: str, options: dict[str, str], partial: set[str]) -> None:
    """Manual multilingual search. Matches and partial candidates become choosable options."""
    st.subheader(tr.t("referral.search_title"))
    query = st.text_input(tr.t("referral.search_label"), key=f"referral_query_{key}", max_chars=200)
    if not query or not query.strip():
        return
    try:
        found = manual_search(query)
    except (TypeError, ValueError):
        st.error(tr.t("error.generic"))
        return
    for match in found["matches"]:
        options.setdefault(match["service_id"], _option_label(tr, match, match["codes"], False))
    for candidate in found["candidates"]:
        if candidate["service_id"] not in options:
            partial.add(candidate["service_id"])
        options.setdefault(candidate["service_id"], _option_label(tr, candidate, None, True))
    lang = _lang(tr)
    for review in found["excluded"]:
        st.warning(tr.t("referral.needs_review_item", service=_name(review["name"], lang)))
    if not (found["matches"] or found["candidates"] or found["excluded"]):
        st.info(tr.t("referral.search_none"))


def _render_result(st: Any, tr: Any, referral: Mapping[str, Any]) -> None:
    """The created referral: what the doctor does next, then the facts. Read-only."""
    lang = _lang(tr)
    service = referral["service"]
    step = referral.get("next_step") or ("secretary" if referral.get("needs_form17") else "referral_ready")
    st.subheader(tr.t("referral.result_title"))
    if step == "secretary":
        st.warning(tr.t("referral.go_secretary"))
    else:
        st.success(tr.t("referral.ready"))
    st.text(f"{tr.t('referral.service_label')}: {_name(service['name'], lang)}")
    for code in service["codes"]:
        st.text(f"{tr.t('referral.codes_label')}: {_code_line(tr, code)}")
    for location in service.get("locations", []):
        st.text(f"{tr.t('referral.location_label')}: {location['name']}")
    actions = referral.get("required_actions", [])
    if actions:
        st.text(tr.t("referral.required_actions"))
        for action in actions:
            st.text(f"- {action}")
    card = referral["patient_card"]
    st.subheader(tr.t("referral.card_title"))
    for field in _CARD_FIELDS:
        st.text(f"{tr.t('referral.card_' + field)}: {card[field]}")
    st.text(f"{tr.t('referral.card_what_to_bring')}: {'; '.join(card['what_to_bring'])}")
    st.caption(tr.t("referral.doctor_decides"))


# --------------------------------------------------------------------------
# Screen
# --------------------------------------------------------------------------
def render(ctx: ScreenContext) -> None:
    import streamlit as st

    tr, enc = ctx.tr, ctx.encounter
    st.subheader(tr.t("referral.title"))
    if enc is None:
        st.info(tr.t("common.no_encounter"))
        return
    st.caption(f"{tr.t('state.label')}: {tr.t('state.' + enc.state.value)}")

    if enc.state == State.REFERRAL_READY and enc.referral:
        _render_result(st, tr, enc.referral)
        return
    if enc.state == State.COMPLETED:
        st.info(tr.t("referral.completed"))
        return
    if enc.state != State.NOTE_APPROVED or enc.note is None:
        st.info(tr.t("referral.approve_first"))
        return

    # NOTE_APPROVED: the doctor chooses; nothing happens without an explicit click.
    key = enc.encounter_id
    options: dict[str, str] = {}
    partial: set[str] = set()  # search candidates (part of a word or a typo): never preselected
    try:
        suggestions = suggest_referrals(copy.deepcopy(enc.note))
    except ValueError:  # an invalid note: say so, never show the message
        st.error(tr.t("referral.suggestions_unavailable"))
    else:
        _render_suggestions(st, tr, enc.note, suggestions, options, partial)
    _render_search(st, tr, key, options, partial)

    service_id = None
    if options:
        service_id = st.radio(tr.t("referral.choose_service"), list(options), format_func=options.__getitem__,
                              index=0 if len(options) == 1 and not partial & set(options) else None, key=f"referral_service_{key}")
    answer = st.radio(tr.t("referral.form17_question"), ["yes", "no"], index=None, horizontal=True,
                      format_func=lambda value: tr.t(f"referral.form17_{value}"), key=f"referral_form17_{key}")
    needs_form17 = {"yes": True, "no": False}.get(answer)  # no answer stays None: the step refuses

    create_col, none_col = st.columns(2)
    with create_col:
        create = st.button(tr.t("referral.create"), key=f"referral_create_{key}", type="primary")
    with none_col:
        no_referral = st.button(tr.t("referral.no_referral_needed"), key=f"referral_none_{key}")
    if create and no_referral:
        st.error(blocked_message(tr, ["invalid_decision"]))  # ambiguous input: fail closed
    elif create:
        _run_step(ctx, lambda e: ctx.orchestrator.refer(e, ctx.doctor_id, service_id=service_id,
                                                         needs_form17=needs_form17))
    elif no_referral:
        _run_step(ctx, lambda e: ctx.orchestrator.complete_without_referral(e, ctx.doctor_id))
    st.caption(tr.t("referral.doctor_decides"))
