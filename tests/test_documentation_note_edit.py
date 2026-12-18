"""Clinician statement editing on the P2 review screen (note contract v1.1).

The screen offers an edit form only in ``note_drafted``, only when the orchestrator has
an audited ``edit_statement`` and the active note schema declares v1.1. These tests drive
``ui/note_screen.render`` through Streamlit ``AppTest`` with the real ``Orchestrator``, the
real P2 ``draft_note`` and a temporary audit database. Tests marked ``needs_v11`` skip on a
v1.0 checkout, where the edit API does not exist; everything else runs on both versions.
All data is synthetic.
"""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

pytest.importorskip("streamlit")

from core.audit_log import AuditLog  # noqa: E402
from core.orchestrator import Encounter, Orchestrator, OrchestratorConfig, State  # noqa: E402
from documentation_agent import schema_version as sv  # noqa: E402
from documentation_agent.draft_note import draft_note  # noqa: E402
from i18n.loader import Translator  # noqa: E402
from tests.fixtures import mock_note_drafter, mock_referral_service, mock_transcriber, valid_transcript  # noqa: E402
from ui.layout import blocked_message  # noqa: E402
from ui.note_screen import LABELS  # noqa: E402

EID = "enc_p2_edit_001"
DOCTOR = "dr_synthetic"
NEW_TEXT = "Knee pain for two weeks, worse on stairs (synthetic clinician wording)"
LANGS = ("ar", "en", "he")

V11 = hasattr(Orchestrator, "edit_statement") and sv.note_schema_version() in sv.EDITABLE_NOTE_VERSIONS
needs_v11 = pytest.mark.skipif(not V11, reason="contract v1.1 edit_statement is not in this checkout")


def _screen_script() -> None:
    import streamlit as st

    from i18n.loader import Translator
    from ui.layout import ScreenContext
    from ui.note_screen import render

    deps = st.session_state["_test_deps"]
    tr = Translator(st.session_state["_test_lang"])
    render(ScreenContext(tr=tr, orchestrator=deps["orch"], audit=deps["audit"], state=st.session_state))


def transcript():
    """Real P2 drafts three statements: 1 -> segment 102, 2 -> 106, 3 -> 110."""
    rows = [
        (101, "doctor", "صباح الخير، شو بوجعك؟", False),
        (102, "patient", "عندي وجع بالركبة من أسبوعين.", True),
        (106, "patient", "لا، ما عندي أي حساسية معروفة.", True),
        (110, "doctor", "بطلب تصوير رنين مغناطيسي للركبة.", False),
    ]
    return {"schema_version": "1.0", "encounter_id": EID, "segments": [
        {"id": sid, "start": i * 2.0, "end": i * 2.0 + 1.5, "text": text, "lang": "ar",
         "corrected": corrected, "speaker": speaker}
        for i, (sid, speaker, text, corrected) in enumerate(rows)]}


class _LegacyOrchestrator:
    """Delegates to the real orchestrator but has no edit_statement, like contract v1.0."""

    def __init__(self, orch):
        self._orch = orch

    def draft_note(self, enc):
        return self._orch.draft_note(enc)

    def decide_note(self, enc, decision, decided_by):
        return self._orch.decide_note(enc, decision, decided_by)


# ---- harness -----------------------------------------------------------------------
@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    audit = AuditLog(tmp_path / "audit.db")
    orch = Orchestrator(transcriber=mock_transcriber, note_drafter=draft_note, referral_service=mock_referral_service,
                        audit=audit, config=OrchestratorConfig(audio_root=tmp_path))
    return orch, audit


def drafted(orch, doc=None):
    enc = Encounter(EID, State.TRANSCRIBED, doc or transcript())
    result = orch.draft_note(enc)
    assert result.ok, result.reasons
    return result.encounter


def app(orch, audit, enc, lang):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(_screen_script, default_timeout=30)
    at.session_state["_test_deps"] = {"orch": orch, "audit": audit}
    at.session_state["_test_lang"] = lang
    at.session_state["doctor_id"] = DOCTOR
    at.session_state["encounter"] = enc
    return run(at)


def run(at):
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def keyed(elements, prefix):
    return [e for e in elements if (e.key or "").startswith(prefix)]


def pick(at, statement_id):
    [box] = keyed(at.selectbox, "note_edit_pick_")
    box.set_value(statement_id)
    return run(at)


def type_text(at, text):
    [area] = keyed(at.text_area, "note_edit_text_")
    area.input(text)
    return at


def press_save(at):
    lang = at.session_state["_test_lang"]
    [save] = [b for b in at.button if b.label == LABELS[lang]["edit_save"]]  # the form's single Save control
    save.click()
    return at


def edit_controls(at):
    lang = at.session_state["_test_lang"]
    saves = [b for b in at.button if b.label == LABELS[lang]["edit_save"]]
    return keyed(at.selectbox, "note_edit_") + keyed(at.text_area, "note_edit_") + saves


def infos(at):
    return [i.value for i in at.info]


def event_types(audit):
    return [e.event_type for e in audit.events(EID)]


def sha256_of(text):
    return hashlib.sha256(json.dumps(text, ensure_ascii=False).encode("utf-8")).hexdigest()


# ---- the version gate ----------------------------------------------------------------
def test_declared_version_matches_the_schema_file():
    declared = json.loads((sv.SCHEMA_DIR / "note.schema.json").read_text(encoding="utf-8"))
    assert sv.note_schema_version() == declared["properties"]["schema_version"]["const"]


@pytest.mark.parametrize("const,ok", [("1.0", True), ("1.1", True), ("1.2", False), ("2.0", False),
                                      (1.1, False), (None, False), ("1.1 ", False)])
def test_version_allowlist_is_exact_and_fails_closed(tmp_path, monkeypatch, const, ok):
    (tmp_path / "note.schema.json").write_text(
        json.dumps({"properties": {"schema_version": {"const": const}}}), encoding="utf-8")
    monkeypatch.setattr(sv, "SCHEMA_DIR", tmp_path)  # setup seam: a scratch schema directory
    if ok:
        assert sv.note_schema_version.__wrapped__() == const
    else:
        with pytest.raises(ValueError, match="^unsupported note schema version$"):
            sv.note_schema_version.__wrapped__()


def test_missing_schema_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(sv, "SCHEMA_DIR", tmp_path)
    with pytest.raises(ValueError, match="^note schema version unavailable$"):
        sv.note_schema_version.__wrapped__()


# ---- no edit controls where editing is not allowed (both versions) -------------------
@pytest.mark.parametrize("lang", LANGS)
def test_legacy_orchestrator_keeps_the_exact_legacy_hint_and_no_controls(env, lang):
    orch, audit = env
    enc = drafted(orch)
    at = app(_LegacyOrchestrator(orch), audit, enc, lang)
    assert edit_controls(at) == []
    assert LABELS[lang]["correction_hint"] in infos(at)
    assert LABELS[lang]["edit_hint"] not in infos(at)
    assert {b.key for b in at.button} == {"note_approve", "note_reject"}


@pytest.mark.skipif(V11, reason="checks the v1.0 checkout itself")
def test_v10_contract_offers_no_edit_even_with_the_real_orchestrator(env):
    orch, audit = env
    at = app(orch, audit, drafted(orch), "en")
    assert edit_controls(at) == []
    assert LABELS["en"]["correction_hint"] in infos(at)


@pytest.mark.parametrize("decision,state", [("approved", State.NOTE_APPROVED), ("rejected", State.NOTE_REJECTED)])
def test_no_edit_controls_after_a_decision(env, decision, state):
    orch, audit = env
    enc = drafted(orch)
    assert orch.decide_note(enc, decision, DOCTOR).ok
    at = app(orch, audit, enc, "he")
    assert enc.state == state
    assert edit_controls(at) == []


# ---- v1.1: audited, clinician-authored edits -----------------------------------------
@needs_v11
@pytest.mark.parametrize("lang", LANGS)
def test_saved_edit_is_audited_and_labelled_clinician_authored(env, lang):
    orch, audit = env
    enc = drafted(orch)
    before = copy.deepcopy(enc)
    lbl = LABELS[lang]

    at = app(orch, audit, enc, lang)
    assert lbl["edit_hint"] in infos(at) and lbl["correction_hint"] not in infos(at)
    assert {b.key for b in at.button} == {"note_approve", "note_reject"}  # no form until one is chosen
    run(press_save(type_text(pick(at, 1), NEW_TEXT)))

    edited = at.session_state["encounter"]
    assert edited.state == State.NOTE_DRAFTED
    assert edited.transcript == before.transcript
    assert edited.note["status"] == "draft" and "approval" not in edited.note
    statement = edited.note["sections"][0]["statements"][0]
    assert statement == {"id": 1, "text": NEW_TEXT, "kind": "patient_statement", "source_ids": [102], "edited": True}
    assert edited.note["sections"][1:] == before.note["sections"][1:]
    assert enc == before  # the stored encounter was never mutated in place

    texts = [t.value for t in at.text]
    assert texts[:3] == [NEW_TEXT, f"#102 · {lbl['speaker_patient']} · {lbl['corrected']}", before.transcript["segments"][1]["text"]]
    captions = [c.value for c in at.caption]
    assert f"{lbl['kind_patient_statement']} · {lbl['edited']}" in captions
    assert captions.count(lbl["kind_patient_statement"]) == 1  # the unedited statement keeps its plain label

    last = audit.events(EID)[-1]
    assert (last.event_type, last.actor, last.source_ids) == ("statement_edited", DOCTOR, (102,))
    assert last.details == {"statement_id": 1, "text_sha256": sha256_of(NEW_TEXT)}
    assert NEW_TEXT not in json.dumps([e.details for e in audit.events(EID)], ensure_ascii=False)
    assert event_types(audit) == ["note_drafted", "statement_edited"]  # no approval, no referral


@needs_v11
def test_blank_edit_is_blocked_and_changes_nothing(env):
    orch, audit = env
    enc = drafted(orch)
    at = pick(app(orch, audit, enc, "ar"), 3)
    snapshot = copy.deepcopy(at.session_state["encounter"])
    run(press_save(type_text(at, "   ")))
    assert [e.value for e in at.error] == [blocked_message(Translator("ar"), ["schema_consistency"])]
    assert at.session_state["encounter"] == snapshot
    assert "statement_edited" not in event_types(audit)


@needs_v11
def test_unchanged_save_neither_audits_nor_mutates(env):
    orch, audit = env
    enc = drafted(orch)
    at = pick(app(orch, audit, enc, "en"), 2)
    snapshot, events_before = copy.deepcopy(at.session_state["encounter"]), event_types(audit)
    run(press_save(at))
    assert LABELS["en"]["edit_unchanged"] in infos(at)
    assert at.session_state["encounter"] == snapshot
    assert event_types(audit) == events_before


@needs_v11
@pytest.mark.parametrize("decision_key", ["note_approve", "note_reject"])
@pytest.mark.parametrize("changed", [True, False])
def test_save_with_a_decision_in_one_run_fails_closed(env, decision_key, changed):
    orch, audit = env
    enc = drafted(orch)
    at = pick(app(orch, audit, enc, "he"), 1)
    snapshot, events_before = copy.deepcopy(at.session_state["encounter"]), event_types(audit)
    if changed:
        type_text(at, NEW_TEXT)
    press_save(at)
    at.button(key=decision_key).click()
    run(at)
    assert [e.value for e in at.error] == [blocked_message(Translator("he"), ["invalid_decision"])]
    assert at.session_state["encounter"] == snapshot
    assert event_types(audit) == events_before


@needs_v11
def test_unsaved_text_does_not_survive_reject_and_redraft(env):
    orch, audit = env
    enc = drafted(orch)
    original = enc.note["sections"][0]["statements"][0]["text"]
    at = type_text(pick(app(orch, audit, enc, "en"), 1), NEW_TEXT)  # typed, never saved
    at.button(key="note_reject").click()
    run(at)
    assert at.session_state["encounter"].state == State.NOTE_REJECTED
    assert edit_controls(at) == []
    at.button(key="note_draft").click()
    run(at)
    assert at.session_state["encounter"].state == State.NOTE_DRAFTED
    [box] = keyed(at.selectbox, "note_edit_pick_")
    assert box.value is None and keyed(at.text_area, "note_edit_") == []
    [area] = keyed(pick(at, 1).text_area, "note_edit_text_")
    assert area.value == original
    assert "statement_edited" not in event_types(audit)


@needs_v11
def test_approval_after_an_edit_stays_explicit_and_read_only(env):
    orch, audit = env
    enc = drafted(orch)
    at = run(press_save(type_text(pick(app(orch, audit, enc, "ar"), 1), NEW_TEXT)))
    assert at.session_state["encounter"].state == State.NOTE_DRAFTED  # an edit never approves
    at.button(key="note_approve").click()
    run(at)
    approved = at.session_state["encounter"]
    assert approved.state == State.NOTE_APPROVED and approved.referral is None
    assert approved.note["approval"]["decided_by"] == DOCTOR
    assert edit_controls(at) == [] and len(at.button) == 0
    assert f"{LABELS['ar']['kind_patient_statement']} · {LABELS['ar']['edited']}" in [c.value for c in at.caption]
    assert event_types(audit) == ["note_drafted", "statement_edited", "note_approved"]


@needs_v11
def test_suggestions_are_never_offered_for_editing(env):
    """The team fixture's draft carries a suggestion; P2 never generates one, and the screen never edits one."""
    orch, audit = env
    orch_with_fixture = Orchestrator(transcriber=mock_transcriber, note_drafter=mock_note_drafter,
                                     referral_service=mock_referral_service, audit=audit,
                                     config=OrchestratorConfig(audio_root=orch.audio_root))
    doc = valid_transcript()
    enc = Encounter(doc["encounter_id"], State.TRANSCRIBED, doc)
    result = orch_with_fixture.draft_note(enc)
    assert result.ok, result.reasons
    at = app(orch_with_fixture, audit, result.encounter, "en")
    [box] = keyed(at.selectbox, "note_edit_pick_")
    lbl = LABELS["en"]
    assert box.options == [lbl["edit_none"], f"#1 · {lbl['kind_patient_statement']}", f"#3 · {lbl['kind_doctor_statement']}"]
