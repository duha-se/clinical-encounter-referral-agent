"""Release-hardening regression for Person 2 through the real ``app.py`` entry point.

Scope, stated plainly:
* Not an audio end-to-end test. Person 1's transcription module and review screen
  do not exist, so each test seeds a synthetic encounter already in state
  ``transcribed`` into session state (the same seam ``NoteScreenAppSmokeTest`` uses).
  The audit log therefore has no ``transcript_created`` event, and the tests assert that.
* Everything after the seed is real: ``app.py`` -> ``core.wiring.load_modules`` ->
  the real ``documentation_agent.draft_note`` -> the real ``Orchestrator`` and its
  guardrails -> ``ui/note_screen.py``. No production code is patched. The only setup
  seams are environment variables (``RAFIQ_DEMO``, ``RAFIQ_NOTE_LANGUAGE``,
  ``RAFIQ_AUDIT_DB``, ``RAFIQ_AUDIO_ROOT``), clearing Streamlit's resource cache, and
  the seeded session state.
* ``RAFIQ_DEMO=1`` is needed only because the P1 and P3 modules are missing; the test
  asserts that the note drafter is the real P2 function, not the demo stub.
* Audit database and audio root live in a temporary directory outside the repository.

Expected statement wording is a literal table here; nothing calls the renderer to
compute an expectation. All data is synthetic.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

pytest.importorskip("streamlit")

from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import Encounter, Orchestrator, State  # noqa: E402
from i18n.loader import Translator  # noqa: E402
from ui.layout import blocked_message  # noqa: E402
from ui.note_screen import LABELS  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "app.py"
REPO = APP.parent
EID = "enc_p2_app_001"
DOCTOR = "dr_synthetic"

P, D = "patient_statement", "doctor_statement"
WORDING = {
    "en": {"knee": "Patient reports knee pain for two weeks",
           "no_known": "Patient reports no known allergies",
           "mri": "Clinician requests an MRI of the knee"},
    "he": {"knee": "דיווח המטופל: כאב בברך מזה שבועיים",
           "no_known": "אין אלרגיות ידועות",
           "mri": "הרופא מבקש בדיקת MRI של הברך"},
}


def _segment(sid, speaker, text, *, corrected, confidence=None, lang="ar", index=0):
    seg = {"id": sid, "start": index * 2.0, "end": index * 2.0 + 1.5, "text": text,
           "lang": lang, "corrected": corrected, "speaker": speaker}
    if confidence is not None:
        seg["confidence"] = confidence
    return seg


def review_transcript(denial_confidence=0.91):
    """Five segments, non-contiguous ids; three are draftable, two (greeting, question) are not."""
    rows = [
        (101, "doctor", "صباح الخير، شو بوجعك؟", dict(corrected=False)),
        (102, "patient", "عندي وجع بالركبة من أسبوعين.", dict(corrected=True, confidence=0.62)),
        (105, "doctor", "عندك حساسية من أي دواء؟", dict(corrected=False)),
        (106, "patient", "لا، ما عندي أي حساسية معروفة.", dict(corrected=False, confidence=denial_confidence)),
        (110, "doctor", "بطلب تصوير رنين مغناطيسي للركبة.", dict(corrected=False)),
    ]
    return {"schema_version": "1.0", "encounter_id": EID,
            "segments": [_segment(sid, sp, text, index=i, **kw) for i, (sid, sp, text, kw) in enumerate(rows)]}


def expected_sections(note_lang):
    w = WORDING[note_lang]
    return [
        {"name": "chief_complaint", "statements": [{"id": 1, "text": w["knee"], "kind": P, "source_ids": [102]}]},
        {"name": "history", "statements": [{"id": 2, "text": w["no_known"], "kind": P, "source_ids": [106]}]},
        {"name": "plan", "statements": [{"id": 3, "text": w["mri"], "kind": D, "source_ids": [110]}]},
    ]


def conflict_transcript(assertion, assertion_lang):
    """Would draft knee pain, a denial and an MRI order, but a clinician contradicts the denial."""
    segs = [
        _segment(30, "patient", "عندي وجع بالركبة من أسبوعين.", corrected=True, index=0),
        _segment(31, "patient", "ما عندي حساسية.", corrected=True, index=1),
        _segment(32, "doctor", assertion, corrected=True, lang=assertion_lang, index=2),
        _segment(33, "doctor", "بطلب صورة MRI للركبة.", corrected=True, index=3),
    ]
    return {"schema_version": "1.0", "encounter_id": EID, "segments": segs}


# ---- harness --------------------------------------------------------------------
@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """Isolated audit DB and audio root; demo only for the missing P1/P3 modules."""
    import streamlit as st

    assert not tmp_path.resolve().is_relative_to(REPO)
    db = tmp_path / "audit.db"
    monkeypatch.setenv("RAFIQ_DEMO", "1")
    monkeypatch.setenv("RAFIQ_AUDIT_DB", str(db))
    monkeypatch.setenv("RAFIQ_AUDIO_ROOT", str(tmp_path))
    st.cache_resource.clear()
    yield db
    st.cache_resource.clear()


def set_note_language(monkeypatch, lang):
    from core import wiring
    from documentation_agent.draft_note import draft_note

    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", lang)
    assert wiring.load_modules().note_drafter is draft_note  # the real P2 module, not the demo stub


def launch(transcript, ui_lang):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP), default_timeout=30)
    at.session_state["encounter"] = Encounter(EID, State.TRANSCRIBED, copy.deepcopy(transcript))
    at.session_state["page"] = "note"
    at.session_state["lang"] = ui_lang
    at.session_state["doctor_id"] = DOCTOR
    return run(at)


def run(at):
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def click(at, key):
    at.button(key=key).click()
    return run(at)


def enc(at) -> Encounter:
    return at.session_state["encounter"]


def buttons(at):
    return {b.key: b.label for b in at.button}


def texts(at):
    return [t.value for t in at.text]


def infos(at):
    return [i.value for i in at.info]


def events(db):
    return AuditLog(db).events(EID)


def assert_no_patient_text_in_audit(db, transcript):
    dumped = json.dumps([[e.details, e.actor] for e in events(db)], ensure_ascii=False)
    for seg in transcript["segments"]:
        assert seg["text"] not in dumped


def assert_reviewer_view(at, transcript, note_lang, ui_lang):
    """Exact on-screen order: each statement, then its source line, then the source verbatim."""
    lbl = LABELS[ui_lang]
    by_id = {s["id"]: s for s in transcript["segments"]}
    w = WORDING[note_lang]
    patient, doctor = lbl["speaker_patient"], lbl["speaker_doctor"]
    assert texts(at) == [
        w["knee"], f"#102 · {patient} · {lbl['corrected']}", by_id[102]["text"],
        w["no_known"], f"#106 · {patient} · {lbl['not_corrected']}", by_id[106]["text"],
        w["mri"], f"#110 · {doctor} · {lbl['not_corrected']}", by_id[110]["text"],
    ]
    captions = [c.value for c in at.caption]
    assert captions.count(lbl["kind_patient_statement"]) == 2
    assert captions.count(lbl["kind_doctor_statement"]) == 1
    assert [s.value for s in at.subheader][-3:] == [
        lbl["section_chief_complaint"], lbl["section_history"], lbl["section_plan"]]


# ---- 1. full review cycle: draft -> reject -> redraft -> approve --------------------
@pytest.mark.parametrize("note_lang,ui_lang", [("en", "ar"), ("he", "en"), ("he", "he")])
def test_review_cycle_through_real_app(scratch, monkeypatch, note_lang, ui_lang):
    set_note_language(monkeypatch, note_lang)
    transcript = review_transcript()
    tr, lbl = Translator(ui_lang), LABELS[ui_lang]

    at = launch(transcript, ui_lang)
    direction = "ltr" if ui_lang == "en" else "rtl"
    assert f"direction: {direction}" in " ".join(str(m.value) for m in at.markdown)
    assert tr.t("common.not_wired") not in infos(at)
    assert buttons(at) == {"note_draft": lbl["draft"]}
    assert enc(at).state == State.TRANSCRIBED and enc(at).note is None  # nothing drafts on render
    assert events(scratch) == []  # seeded at TRANSCRIBED: no transcript_created, no audio step

    # Draft: the real drafter, attributed sources shown verbatim, nothing uncited shown.
    click(at, "note_draft")
    drafted = enc(at)
    assert drafted.state == State.NOTE_DRAFTED
    assert drafted.transcript == transcript
    declared = json.loads((REPO / "schemas" / "note.schema.json").read_text(encoding="utf-8"))
    note_version = declared["properties"]["schema_version"]["const"]  # read independently of the drafter
    assert note_version in ("1.0", "1.1")
    assert drafted.note == {"schema_version": note_version, "encounter_id": EID, "language": note_lang,
                            "status": "draft", "sections": expected_sections(note_lang)}
    assert buttons(at) == {"note_approve": tr.t("common.approve"), "note_reject": tr.t("common.reject")}
    declared_version = json.loads((REPO / "schemas" / "note.schema.json").read_text(encoding="utf-8"))[
        "properties"]["schema_version"]["const"]
    editable = hasattr(Orchestrator, "edit_statement") and declared_version == "1.1"
    assert lbl["edit_hint" if editable else "correction_hint"] in infos(at)
    assert_reviewer_view(at, transcript, note_lang, ui_lang)
    for seg in transcript["segments"]:
        if seg["id"] in (101, 105):  # greeting and question: cited by nothing, so not shown
            assert seg["text"] not in texts(at)

    # Reject: the rejected draft stays visible read-only; only a redraft is offered.
    click(at, "note_reject")
    rejected = enc(at)
    assert rejected.state == State.NOTE_REJECTED
    assert rejected.note["status"] == "rejected"
    assert rejected.note["approval"]["decided_by"] == DOCTOR
    assert buttons(at) == {"note_draft": lbl["redraft"]}
    assert lbl["rejected_previous"] in infos(at)
    assert_reviewer_view(at, transcript, note_lang, ui_lang)

    # Redraft: a fresh, unapproved draft with identical content.
    click(at, "note_draft")
    redrafted = enc(at)
    assert redrafted.state == State.NOTE_DRAFTED
    assert redrafted.note["status"] == "draft" and "approval" not in redrafted.note
    assert redrafted.note["sections"] == expected_sections(note_lang)

    # Approve: recorded under the sidebar label; read-only afterwards; no referral.
    click(at, "note_approve")
    approved = enc(at)
    assert approved.state == State.NOTE_APPROVED
    assert approved.note["status"] == "approved"
    assert approved.note["approval"]["decided_by"] == DOCTOR
    assert approved.note["sections"] == expected_sections(note_lang)
    assert approved.referral is None
    assert buttons(at) == {}
    assert lbl["read_only"] in infos(at)
    assert_reviewer_view(at, transcript, note_lang, ui_lang)

    log = events(scratch)
    assert [(e.event_type, e.actor) for e in log] == [
        ("note_drafted", "system"), ("note_rejected", DOCTOR),
        ("note_drafted", "system"), ("note_approved", DOCTOR),
    ]
    assert all(e.stage in ("documentation", "review") for e in log)  # nothing from services/referral
    assert [e.source_ids for e in log if e.event_type == "note_approved"] == [(102, 106, 110)]
    assert_no_patient_text_in_audit(scratch, transcript)
    assert AuditLog(scratch).verify_chain().ok


# ---- 2. the orchestrator's approval guardrail applies to the real draft -----------
def test_uncorrected_low_confidence_source_blocks_approval(scratch, monkeypatch):
    set_note_language(monkeypatch, "he")
    transcript = review_transcript(denial_confidence=0.4)  # segment 106 cited, uncorrected, below 0.6
    tr = Translator("ar")

    at = click(launch(transcript, "ar"), "note_draft")
    drafted = copy.deepcopy(enc(at))
    assert drafted.state == State.NOTE_DRAFTED

    click(at, "note_approve")
    assert [e.value for e in at.error] == [blocked_message(tr, ["low_confidence_uncorrected"])]
    assert enc(at) == drafted  # unchanged, still awaiting review
    assert set(buttons(at)) == {"note_approve", "note_reject"}
    types = [e.event_type for e in events(scratch)]
    assert types == ["note_drafted", "guardrail_blocked"]
    assert_no_patient_text_in_audit(scratch, transcript)


# ---- 3. a contradictory transcript is held: no draft, nothing to approve -----------
@pytest.mark.parametrize("note_lang,ui_lang,assertion,assertion_lang", [
    ("en", "en", "You have a penicillin allergy.", "en"),
    ("he", "he", "יש לך אלרגיה לפניצילין.", "he"),
    ("en", "ar", "You are allergic to penicillin.", "en"),
])
def test_conflicting_allergy_transcript_is_held(scratch, monkeypatch, note_lang, ui_lang, assertion, assertion_lang):
    set_note_language(monkeypatch, note_lang)
    transcript = conflict_transcript(assertion, assertion_lang)
    tr, lbl = Translator(ui_lang), LABELS[ui_lang]

    at = launch(transcript, ui_lang)
    seeded = copy.deepcopy(enc(at))
    for attempt in (1, 2):  # a retry is held the same way; the hold is deterministic
        click(at, "note_draft")
        assert [e.value for e in at.error] == [blocked_message(tr, ["module_failed:note_drafter"])], attempt
        assert enc(at) == seeded
        assert enc(at).note is None and enc(at).state == State.TRANSCRIBED
        assert buttons(at) == {"note_draft": lbl["draft"]}  # no approve, no reject
        shown = " ".join(texts(at) + [e.value for e in at.error] + infos(at))
        for seg in transcript["segments"]:
            assert seg["text"] not in shown

    log = events(scratch)
    assert [e.event_type for e in log] == ["module_failed", "module_failed"]
    assert [e.details for e in log] == [{"module": "note_drafter", "error": "ConflictingSafetyFacts", "attempts": 1}] * 2
    assert not {"note_drafted", "note_approved", "note_rejected", "referral_created"} & {e.event_type for e in log}
    assert_no_patient_text_in_audit(scratch, transcript)
