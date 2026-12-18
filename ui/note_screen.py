"""Draft-review screen (Person 2): the doctor reviews, approves or rejects a note draft.

* Every step goes through the orchestrator, called on a copy of the encounter. The
  session encounter is replaced only when a step succeeds; a blocked step shows the
  localized reason and leaves everything as it was.
* Decisions are recorded under ``ctx.doctor_id`` only. Nothing is approved, drafted
  or referred without an explicit click, and nothing is edited without an explicit Save. A source correction
  goes through ``Orchestrator.correct_segment``, which discards the draft; this screen
  does not call it.
* Note and transcript content is rendered with ``st.text`` only, never Markdown or HTML,
  and is never logged.
* Contract v1.1 only: while a draft awaits review, the doctor may rewrite one patient or doctor
  statement at a time through an explicit form and its own Save button. The edit goes through
  the audited ``Orchestrator.edit_statement``; the edited text is labelled clinician-authored and
  the cited transcript source stays visible. Suggestions are never editable here. The form is
  shown only when the orchestrator offers ``edit_statement`` and the active note schema is v1.1.
"""
from __future__ import annotations

import copy
from typing import Any, Callable, Mapping

from core.audit_log import fingerprint
from core.orchestrator import Encounter, State, StepResult
from documentation_agent.schema_version import EDITABLE_NOTE_VERSIONS, note_schema_version
from ui.layout import ScreenContext, blocked_message

# Review-only labels that have no shared catalog key yet. Static text, no placeholders.
# If they move to the shared catalogs, use the "note" namespace in all three files.
LABELS: Mapping[str, Mapping[str, str]] = {
    "ar": {
        "transcript_first": "لا يوجد تفريغ صوتي بعد.",
        "draft": "إنشاء مسودة",
        "redraft": "إنشاء مسودة جديدة",
        "no_draft": "لا توجد مسودة.",
        "rejected_previous": "رُفضت هذه المسودة. تظهر هنا للاطلاع فقط.",
        "read_only": "هذه المسودة للعرض فقط ولا يمكن تغييرها هنا.",
        "correction_hint": "لا يمكن تعديل المسودة هنا. تصحيح أي جملة في التفريغ يلغي هذه المسودة ويتطلب مسودة جديدة.",
        "sources": "المصادر",
        "no_sources": "بلا مصدر (اقتراح)",
        "source_missing": "المصدر غير موجود",
        "speaker_patient": "المريض",
        "speaker_doctor": "الطبيب",
        "speaker_unknown": "متحدث غير معروف",
        "corrected": "صحّحه الطبيب",
        "not_corrected": "غير مُعلَّم كمصحَّح",
        "kind_patient_statement": "كلام المريض",
        "kind_doctor_statement": "كلام الطبيب",
        "kind_suggestion": "اقتراح",
        "section_chief_complaint": "الشكوى الرئيسية",
        "section_history": "السوابق",
        "section_medications": "الأدوية",
        "section_assessment": "التقييم",
        "section_plan": "الخطة",
        "section_other": "أخرى",
        "edit_pick": "تعديل جملة",
        "edit_none": "—",
        "edit_label": "الصياغة الجديدة (يكتبها الطبيب)",
        "edit_save": "حفظ التعديل",
        "edited": "نص كتبه الطبيب (معدَّل)",
        "edit_unchanged": "لا يوجد تغيير للحفظ.",
        "edit_hint": "يمكن تعديل صياغة جملة واحدة في كل مرة عبر النموذج أدناه، ويُسجَّل كل حفظ باسمك. يبقى المصدر الأصلي ظاهراً، وتصحيح جملة في التفريغ يلغي هذه المسودة.",
    },
    "en": {
        "transcript_first": "There is no transcript yet.",
        "draft": "Create draft",
        "redraft": "Create a new draft",
        "no_draft": "There is no draft.",
        "rejected_previous": "This draft was rejected. It is shown for reference only.",
        "read_only": "This note is read-only and cannot be changed here.",
        "correction_hint": "The draft cannot be edited here. Correcting a source sentence in the transcript discards this draft, and a new draft is needed.",
        "sources": "Sources",
        "no_sources": "No source (suggestion)",
        "source_missing": "Source not found",
        "speaker_patient": "Patient",
        "speaker_doctor": "Doctor",
        "speaker_unknown": "Unknown speaker",
        "corrected": "Corrected by doctor",
        "not_corrected": "Not marked corrected",
        "kind_patient_statement": "Patient statement",
        "kind_doctor_statement": "Doctor statement",
        "kind_suggestion": "Suggestion",
        "section_chief_complaint": "Chief complaint",
        "section_history": "History",
        "section_medications": "Medications",
        "section_assessment": "Assessment",
        "section_plan": "Plan",
        "section_other": "Other",
        "edit_pick": "Edit a statement",
        "edit_none": "—",
        "edit_label": "New wording (written by the doctor)",
        "edit_save": "Save edit",
        "edited": "Clinician-authored (edited by the doctor)",
        "edit_unchanged": "There is no change to save.",
        "edit_hint": "You can reword one statement at a time with the form below; each save is recorded under your label. The original source stays visible. Correcting a source sentence in the transcript discards this draft.",
    },
    "he": {
        "transcript_first": "עדיין אין תמלול.",
        "draft": "יצירת טיוטה",
        "redraft": "יצירת טיוטה חדשה",
        "no_draft": "אין טיוטה.",
        "rejected_previous": "הטיוטה נדחתה. היא מוצגת לעיון בלבד.",
        "read_only": "הסיכום לקריאה בלבד ואי אפשר לשנות אותו כאן.",
        "correction_hint": "אי אפשר לערוך את הטיוטה כאן. תיקון משפט מקור בתמלול מבטל את הטיוטה הזו ונדרשת טיוטה חדשה.",
        "sources": "מקורות",
        "no_sources": "ללא מקור (הצעה)",
        "source_missing": "המקור לא נמצא",
        "speaker_patient": "מטופל",
        "speaker_doctor": "רופא",
        "speaker_unknown": "דובר לא ידוע",
        "corrected": "תוקן על ידי הרופא",
        "not_corrected": "לא סומן כמתוקן",
        "kind_patient_statement": "דברי המטופל",
        "kind_doctor_statement": "דברי הרופא",
        "kind_suggestion": "הצעה",
        "section_chief_complaint": "תלונה עיקרית",
        "section_history": "היסטוריה",
        "section_medications": "תרופות",
        "section_assessment": "הערכה",
        "section_plan": "תוכנית",
        "section_other": "אחר",
        "edit_pick": "עריכת משפט",
        "edit_none": "—",
        "edit_label": "ניסוח חדש (נכתב על ידי הרופא)",
        "edit_save": "שמירת העריכה",
        "edited": "טקסט שכתב הרופא (נערך)",
        "edit_unchanged": "אין שינוי לשמירה.",
        "edit_hint": "אפשר לנסח מחדש משפט אחד בכל פעם בטופס שלמטה; כל שמירה נרשמת תחת התווית שלך. המקור המקורי נשאר מוצג. תיקון משפט מקור בתמלול מבטל את הטיוטה הזו.",
    },
}

_READ_ONLY = frozenset({State.NOTE_APPROVED, State.REFERRAL_READY, State.COMPLETED})
_CAN_DRAFT = frozenset({State.TRANSCRIBED, State.NOTE_REJECTED})
_EDITABLE_KINDS = ("patient_statement", "doctor_statement")  # never a suggestion
_EDIT_PREFIX = "note_edit_"


def _labels(lang: str) -> Mapping[str, str]:
    return LABELS.get(lang, LABELS["en"])


def _clear_pending_edits(state: Any) -> None:
    """Drop unsaved edit widgets so typed text never outlives the draft it was typed for."""
    for key in [k for k in list(state.keys()) if isinstance(k, str) and k.startswith(_EDIT_PREFIX)]:
        del state[key]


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
    _clear_pending_edits(ctx.state)
    st.rerun()


def _can_edit(ctx: ScreenContext, enc: Encounter) -> bool:
    """Edit only a v1.1 draft awaiting review, and only through an orchestrator that audits edits."""
    if enc.state != State.NOTE_DRAFTED or enc.note is None:
        return False
    if not callable(getattr(ctx.orchestrator, "edit_statement", None)):
        return False
    try:
        version = note_schema_version()
    except ValueError:  # unknown contract: fail closed, no edit controls
        return False
    return version in EDITABLE_NOTE_VERSIONS and enc.note.get("schema_version") == version


def _edit_form(note: Mapping[str, Any], lbl: Mapping[str, str]) -> tuple[bool, tuple[int, str] | None]:
    """One explicit form for one chosen statement.

    Returns ``(saved, edit)``: ``saved`` is whether Save was pressed at all; ``edit`` is
    ``(statement id, new text)`` only when the text actually changed.
    """
    import streamlit as st

    editable = {
        stmt["id"]: stmt for section in note.get("sections", []) for stmt in section.get("statements", [])
        if stmt.get("kind") in _EDITABLE_KINDS
    }
    if not editable:
        return False, None
    token = fingerprint(note)[:16]  # a new draft or a saved edit gets fresh widgets
    choice = st.selectbox(
        lbl["edit_pick"], [None, *editable], key=f"{_EDIT_PREFIX}pick_{token}",
        format_func=lambda i: lbl["edit_none"] if i is None else f"#{i} · {lbl['kind_' + editable[i]['kind']]}",
    )
    if choice is None:
        return False, None
    original = editable[choice]["text"]
    with st.form(key=f"{_EDIT_PREFIX}form_{choice}_{token}", enter_to_submit=False):
        text = st.text_area(lbl["edit_label"], value=original, max_chars=2000,
                            key=f"{_EDIT_PREFIX}text_{choice}_{token}")
        saved = st.form_submit_button(lbl["edit_save"])  # scoped by the form key; no key= (Streamlit 1.40)
    if not saved:
        return False, None
    return True, (None if text == original else (choice, text))


def _source_line(sid: int, segment: Mapping[str, Any] | None, lbl: Mapping[str, str]) -> str:
    if segment is None:
        return f"#{sid} · {lbl['source_missing']}"
    speaker = segment.get("speaker")
    speaker_label = lbl.get(f"speaker_{speaker}") if speaker in ("patient", "doctor") else None
    corrected = lbl["corrected"] if segment.get("corrected") is True else lbl["not_corrected"]
    return f"#{sid} · {speaker_label or lbl['speaker_unknown']} · {corrected}"


def _render_note(note: Mapping[str, Any], transcript: Mapping[str, Any] | None, lbl: Mapping[str, str]) -> None:
    """Each statement beside the transcript segments it cites. Content only via st.text."""
    import streamlit as st

    segments = {s.get("id"): s for s in (transcript or {}).get("segments", [])}
    for section in note.get("sections", []):
        st.subheader(lbl.get(f"section_{section.get('name')}", lbl["section_other"]))
        for statement in section.get("statements", []):
            left, right = st.columns(2)
            with left:
                kind = lbl.get(f"kind_{statement.get('kind')}", lbl["kind_suggestion"])
                # Edited wording is the doctor's own text, not drafted from the transcript.
                st.caption(f"{kind} · {lbl['edited']}" if statement.get("edited") is True else kind)
                st.text(statement.get("text", ""))
            with right:
                st.caption(lbl["sources"])
                source_ids = statement.get("source_ids") or []
                if not source_ids:
                    st.text(lbl["no_sources"])
                for sid in source_ids:
                    segment = segments.get(sid)
                    st.text(_source_line(sid, segment, lbl))
                    if segment is not None:
                        st.text(segment.get("text", ""))
            st.divider()


def render(ctx: ScreenContext) -> None:
    import streamlit as st

    tr, enc = ctx.tr, ctx.encounter
    lbl = _labels(tr.lang)
    st.subheader(tr.t("nav.note"))
    if enc is None:
        st.info(tr.t("common.no_encounter"))
        return
    st.caption(f"{tr.t('state.label')}: {tr.t('state.' + enc.state.value)}")
    if enc.state == State.CREATED or enc.transcript is None:
        st.info(lbl["transcript_first"])
        return

    if enc.state in _CAN_DRAFT:
        rejected = enc.state == State.NOTE_REJECTED
        if rejected and enc.note is not None:
            st.info(lbl["rejected_previous"])
            _render_note(enc.note, enc.transcript, lbl)
        if st.button(lbl["redraft" if rejected else "draft"], key="note_draft", type="primary"):
            _run_step(ctx, ctx.orchestrator.draft_note)
        return

    if enc.note is None:
        st.info(lbl["no_draft"])
        return

    if enc.state in _READ_ONLY:
        st.info(lbl["read_only"])
        _render_note(enc.note, enc.transcript, lbl)
        return

    # NOTE_DRAFTED: review, then an explicit decision recorded under the sidebar label.
    can_edit = _can_edit(ctx, enc)
    st.info(lbl["edit_hint" if can_edit else "correction_hint"])
    _render_note(enc.note, enc.transcript, lbl)
    saved, edit = _edit_form(enc.note, lbl) if can_edit else (False, None)
    approve_col, reject_col = st.columns(2)
    with approve_col:
        approve = st.button(tr.t("common.approve"), key="note_approve", type="primary")
    with reject_col:
        reject = st.button(tr.t("common.reject"), key="note_reject")
    if (approve and reject) or (saved and (approve or reject)):
        st.error(blocked_message(tr, ["invalid_decision"]))  # ambiguous input: fail closed, never pick one
    elif saved and edit is None:
        st.info(lbl["edit_unchanged"])  # nothing to save: no audit event, no change
    elif edit is not None:
        statement_id, text = edit
        _run_step(ctx, lambda e: ctx.orchestrator.edit_statement(e, statement_id, text, ctx.doctor_id))
    elif approve or reject:
        decision = "approved" if approve else "rejected"
        _run_step(ctx, lambda e: ctx.orchestrator.decide_note(e, decision, ctx.doctor_id))
