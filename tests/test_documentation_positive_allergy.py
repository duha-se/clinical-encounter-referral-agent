"""Patient-reported medication allergies: grounded statements, holds and proposer attacks.

All inputs are synthetic. Nothing here is clinical validation.
"""
from __future__ import annotations

import copy

import pytest

from core.audit_log import AuditLog
from core.orchestrator import Orchestrator, OrchestratorConfig, State
from core.validate_schemas import check_consistency
from documentation_agent.draft_note import (
    ConflictingSafetyFacts,
    UnverifiedCriticalFact,
    UnverifiedProposal,
    _draft,
    _propose,
    draft_note,
)
from tests.fixtures import mock_referral_service
from tests.test_documentation_evaluation import build_transcript

EN_PREFIX = "Patient-reported medication allergy (not clinically verified): "
HE_PREFIX = "דיווח המטופל (לא אומת קלינית): אלרגיה לתרופה: "
PREFIX = {"en": EN_PREFIX, "he": HE_PREFIX}

PENICILLIN = "عندي حساسية من البنسلين."
PAIN = "عندي وجع بالركبة"
ORDER = "بطلب صورة MRI للركبة."
DENIAL = "ما عندي حساسية."

# (segment text, language, exact allergen substrings expected in the note)
SUPPORTED = [
    (PENICILLIN, "ar", ["البنسلين"]),
    ("عندي حساسية من بنسلين", "ar", ["بنسلين"]),
    ("أنا عندي حساسية على الأسبرين", "ar", ["الأسبرين"]),
    ("آه، عندي حساسية من السلفا.", "ar", ["السلفا"]),
    ("وعندي حساسية من البنسلين", "ar", ["البنسلين"]),
    ("  عِنْدِي حَسَاسِيَّةٌ مِنَ البِنِسْلِين.  ", "ar", ["البِنِسْلِين"]),
    ("عندي حساسية من البنسلين والأسبرين", "ar", ["البنسلين", "الأسبرين"]),
    ("عندي حساسية من البنسلين، ومن الإيبوبروفين", "ar", ["البنسلين", "الإيبوبروفين"]),
    ("عندي حساسية من أدوية السلفا", "ar", ["أدوية السلفا"]),
    ("عندي حساسية من أوجمنتين", "ar", ["أوجمنتين"]),
    ("عندي حساسية من penicillin", "ar", ["penicillin"]),
    ("I have a penicillin allergy", "en", ["penicillin"]),
    ("I have an allergy to Penicillin.", "en", ["Penicillin"]),
    ("I am allergic to penicillin and aspirin.", "en", ["penicillin", "aspirin"]),
    ("I’m allergic to Augmentin!", "en", ["Augmentin"]),
    ("Yes, I'm allergic to sulfa drugs.", "en", ["sulfa drugs"]),
    ("I have allergies to amoxicillin, ibuprofen and warfarin", "en",
     ["amoxicillin", "ibuprofen", "warfarin"]),
    ("כן, יש לי אלרגיה לסולפה.", "he", ["סולפה"]),
    ("יש לי אלרגיה לפניצילין", "he", ["פניצילין"]),
    ("אני אלרגית לאספירין ולפניצילין.", "he", ["אספירין", "פניצילין"]),
    ("אני אלרגי ל־פניצילין", "he", ["פניצילין"]),
]

UNSUPPORTED = [
    # no named medication, or not a medication
    ("عندي حساسية", "ar"),
    ("عندي حساسية من الغبار", "ar"),
    ("عندي حساسية من الأكل", "ar"),
    ("عندي حساسية من دوا", "ar"),
    ("عندي حساسية من البنسلين والغبار", "ar"),
    ("I am allergic to peanuts", "en"),
    ("I am allergic to something", "en"),
    ("I have a bad allergy", "en"),
    ("I am allergic to penicillin and cats", "en"),
    ("יש לי אלרגיה למזון", "he"),
    # qualified, negated, uncertain, historical, severity or reaction text
    ("يمكن عندي حساسية من البنسلين", "ar"),
    ("مش متأكد إذا عندي حساسية من البنسلين", "ar"),
    ("ما عندي حساسية من البنسلين", "ar"),
    ("عندي حساسية من البنسلين بس مش أكيد", "ar"),
    ("كان عندي حساسية من البنسلين", "ar"),
    ("عندي حساسية شديدة من البنسلين", "ar"),
    ("عندي حساسية من الإبوبروفين بس ما عندي حساسية من البنسلين", "ar"),
    ("I am not allergic to penicillin", "en"),
    ("I think I am allergic to penicillin", "en"),
    ("I was allergic to penicillin", "en"),
    ("I am severely allergic to penicillin", "en"),
    ("I am allergic to penicillin but I took it last week", "en"),
    ("אין לי אלרגיה לפניצילין", "he"),
    ("אולי יש לי אלרגיה לפניצילין", "he"),
    ("יש לי רגישות לפניצילין", "he"),
    # questions
    ("عندي حساسية من البنسلين؟", "ar"),
    ("Am I allergic to penicillin?", "en"),
    ("I am allergic to penicillin?", "en"),
    ("יש לי אלרגיה לפניצילין?", "he"),
    # family or third party
    ("أمي عندها حساسية من البنسلين", "ar"),
    ("ابني عنده حساسية من البنسلين", "ar"),
    ("My father is allergic to penicillin", "en"),
    ("לאבא שלי יש אלרגיה לפניצילין", "he"),
    # pattern of one language, segment labelled as another
    ("I am allergic to penicillin", "ar"),
    ("عندي حساسية من البنسلين", "en"),
    # alternative Arabic root, not supported as a positive claim but never ignored
    ("بتحسس من البنسلين", "ar"),
]


@pytest.fixture(params=["en", "he"])
def note_language(request, monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", request.param)
    return request.param


def _statements(note):
    return [s for section in note["sections"] for s in section["statements"]]


def _held(segments, error=UnverifiedCriticalFact):
    transcript = build_transcript(segments)
    original = copy.deepcopy(transcript)
    with pytest.raises(error) as raised:
        draft_note(transcript)
    assert transcript == original
    for segment in transcript["segments"]:
        assert segment["text"].strip() not in str(raised.value)


@pytest.mark.parametrize("text,lang,names", SUPPORTED)
def test_explicit_report_is_a_grounded_patient_statement(note_language, text, lang, names):
    transcript = build_transcript([(41, "patient", lang, text)])
    original = copy.deepcopy(transcript)

    note = draft_note(transcript)

    assert transcript == original
    assert check_consistency(transcript, note=note) == []
    assert note["status"] == "draft" and "approval" not in note
    assert note["sections"] == [{"name": "history", "statements": [{
        "id": 1, "text": PREFIX[note_language] + ", ".join(names),
        "kind": "patient_statement", "source_ids": [41],
    }]}]
    assert all(name in text for name in names)


@pytest.mark.parametrize("text,lang", UNSUPPORTED)
def test_unsupported_phrasing_stays_held(note_language, text, lang):
    _held([(1, "patient", "ar", PAIN), (2, "patient", lang, text)])


@pytest.mark.parametrize("speaker", ["unknown", None, "doctor"])
@pytest.mark.parametrize("text,lang", [
    (PENICILLIN, "ar"), ("I am allergic to penicillin", "en"), ("יש לי אלרגיה לפניצילין", "he"),
])
def test_only_the_patient_can_report(monkeypatch, speaker, text, lang):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    transcript = build_transcript([(1, "patient", "ar", PAIN), (2, speaker, lang, text)])
    if speaker == "doctor":  # a doctor's first-person remark is not about the patient
        note = draft_note(transcript)
        assert all(EN_PREFIX not in s["text"] for s in _statements(note))
    else:
        with pytest.raises(UnverifiedCriticalFact):
            draft_note(transcript)


def test_repeated_and_multiple_reports_keep_their_own_sources(note_language):
    note = draft_note(build_transcript([
        (8, "patient", "ar", PENICILLIN),
        (3, "patient", "en", "I am allergic to aspirin"),
        (5, "patient", "ar", PENICILLIN),
    ]))
    assert [(s["text"].removeprefix(PREFIX[note_language]), s["source_ids"]) for s in _statements(note)] == [
        ("البنسلين", [8]), ("aspirin", [3]), ("البنسلين", [5]),
    ]
    assert [s["id"] for s in _statements(note)] == [1, 2, 3]


@pytest.mark.parametrize("question_speaker_text,lang", [
    ("عندك حساسية من أي دوا؟", "ar"),
    ("هل عندك حساسية من البنسلين", "ar"),
    ("Do you have any allergies?", "en"),
    ("Are you allergic to penicillin", "en"),
    ("יש לך אלרגיה לתרופות?", "he"),
])
def test_a_doctor_question_does_not_block_the_answer(note_language, question_speaker_text, lang):
    note = draft_note(build_transcript([
        (1, "doctor", lang, question_speaker_text), (2, "patient", "ar", PENICILLIN),
    ]))
    assert [s["source_ids"] for s in _statements(note)] == [[2]]


@pytest.mark.parametrize("speaker,lang,text", [
    ("doctor", "ar", "ما عندك حساسية من البنسلين."),
    ("doctor", "en", "You are not allergic to penicillin."),
    ("doctor", "en", "You are not allergic to penicillin. Any pain?"),
    ("doctor", "he", "אין לך אלרגיה לפניצילין."),
    ("doctor", "ar", "رح أعطيك بنسلين."),
    ("doctor", "en", "You have a penicillin allergy."),
    ("patient", "ar", "أخدت بنسلين الأسبوع الماضي وما صار إشي"),
    ("patient", "en", "I took penicillin last week with no problem"),
    ("patient", "ar", "ما عندي حساسية من البنسلين"),
    ("patient", "en", "I have no allergies"),
    ("unknown", "ar", "البنسلين عادي"),
    (None, "ar", "هو عنده حساسية"),
    ("patient", "ar", "بس مش متأكد"),
    ("patient", "ar", "يمكن، ما بعرف"),
    ("patient", "en", "Actually, I'm not sure."),
    ("patient", "he", "אבל אני לא בטוח"),
])
def test_anything_else_about_the_allergy_holds(note_language, speaker, lang, text):
    _held([(1, "patient", "ar", PENICILLIN), (2, speaker, lang, text)])


@pytest.mark.parametrize("denial_first", [False, True])
@pytest.mark.parametrize("report,lang", [
    (PENICILLIN, "ar"), ("I am allergic to penicillin", "en"), ("יש לי אלרגיה לפניצילין", "he"),
])
def test_report_and_denial_conflict(note_language, report, lang, denial_first):
    segments = [(1, "patient", "ar", DENIAL), (2, "patient", lang, report)]
    _held(segments if denial_first else segments[::-1], ConflictingSafetyFacts)


def test_existing_denial_and_symptom_flow_is_unchanged(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    note = draft_note(build_transcript([(1, "patient", "ar", PAIN), (2, "patient", "ar", DENIAL)]))
    assert [s["text"] for s in _statements(note)] == [
        "Patient reports knee pain", "Patient reports no allergies",
    ]


# --- Adversarial proposer ---------------------------------------------------------------

MIXED = [(1, "patient", "ar", PAIN), (2, "patient", "ar", PENICILLIN),
         (3, "doctor", "ar", ORDER), (4, "patient", "en", "I am allergic to aspirin")]


def _report_claims(transcript):
    return [c for c in _propose(transcript) if type(c).__name__ == "AllergyReport"]


def _attack(transcript, propose):
    with pytest.raises(UnverifiedProposal) as raised:
        _draft(transcript, propose)
    assert raised.value.__cause__ is None


@pytest.mark.parametrize("omitted", [(2,), (4,), (2, 4)])
def test_proposer_cannot_omit_a_positive_allergy(note_language, omitted):
    _attack(build_transcript(MIXED),
            lambda doc: [c for c in _propose(doc) if c.segment_id not in omitted])


def test_proposer_cannot_omit_the_only_allergy(note_language):
    _attack(build_transcript([(2, "patient", "ar", PENICILLIN)]), lambda doc: [])


def test_proposer_may_still_propose_the_complete_set(note_language):
    transcript = build_transcript(MIXED)
    assert _draft(transcript, _propose) == draft_note(transcript)


@pytest.mark.parametrize("change", [
    {"allergens": ("aspirin",)},
    {"allergens": ("البنسلين", "aspirin")},
    {"allergens": ()},
    {"segment_id": 4},
    {"segment_id": 99},
    {"start": 1},
    {"end": 5},
])
def test_forged_allergen_source_or_span_is_rejected(note_language, change):
    def propose(doc):
        return [replace(c, **change) if c.segment_id == 2 and type(c).__name__ == "AllergyReport" else c
                for c in _propose(doc)]

    from dataclasses import replace
    _attack(build_transcript(MIXED), propose)


def test_forged_report_alongside_the_genuine_one_is_rejected(note_language):
    from dataclasses import replace

    def propose(doc):
        return _propose(doc) + [replace(_report_claims(doc)[0], allergens=("aspirin",))]

    _attack(build_transcript(MIXED), propose)


@pytest.mark.parametrize("speaker", ["doctor", "unknown"])
def test_proposer_cannot_swap_the_speaker(note_language, speaker):
    """The claim is genuine for a patient copy, but the real source is not the patient's."""
    genuine = _report_claims(build_transcript([(2, "patient", "ar", PENICILLIN)]))
    assert len(genuine) == 1
    _attack(build_transcript([(1, "patient", "ar", PAIN), (2, speaker, "ar", "صباح الخير")]),
            lambda doc: _propose(doc) + genuine)


@pytest.mark.parametrize("mutate", [
    lambda seg: seg.update(text="عندي حساسية من الأسبرين."),
    lambda seg: seg.update(speaker="doctor"),
    lambda seg: seg.update(text=PAIN),
])
def test_input_mutation_by_the_proposer_cannot_change_the_note(note_language, mutate):
    transcript = build_transcript(MIXED)
    expected = draft_note(copy.deepcopy(transcript))

    def propose(doc):
        honest = _propose(doc)
        mutate(doc["segments"][1])          # the proposer's own copy
        mutate(transcript["segments"][1])   # the caller's object, through a closure
        return honest

    assert _draft(transcript, propose) == expected


# --- Workflow: draft -> doctor review -> referral -----------------------------------------


def _orchestrator(tmp_path, transcript, referrals):
    (tmp_path / "audio").mkdir()
    (tmp_path / "audio" / "synthetic.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    audit = AuditLog(tmp_path / "audit.db")
    orch = Orchestrator(
        transcriber=lambda encounter_id, path: copy.deepcopy(transcript),
        note_drafter=draft_note, referral_service=referrals, audit=audit,
        config=OrchestratorConfig(tmp_path / "audio"),
    )
    started = orch.start(transcript["encounter_id"], "synthetic.wav", consent=True, recorded_by="dr_synthetic")
    assert started.ok, started.reasons
    return orch, started.encounter, audit


def test_review_and_referral_proceed_with_a_reported_allergy(tmp_path, monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    orch, enc, audit = _orchestrator(tmp_path, build_transcript(MIXED), mock_referral_service)

    assert orch.draft_note(enc).ok
    assert enc.state == State.NOTE_DRAFTED and "approval" not in enc.note
    assert orch.refer(enc).reasons == ("referral_requires_approved_note",)
    assert orch.decide_note(enc, "approved", "dr_synthetic").ok
    assert orch.refer(enc).ok
    assert enc.state == State.REFERRAL_READY
    history = next(s for s in enc.note["sections"] if s["name"] == "history")["statements"]
    assert [s["source_ids"] for s in history] == [[2], [4]]
    dumped = str([e.details for e in audit.events(enc.encounter_id)])
    assert "البنسلين" not in dumped and "aspirin" not in dumped
    assert audit.verify_chain().ok


def test_low_confidence_report_blocks_approval_until_corrected(tmp_path, monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    transcript = build_transcript([(2, "patient", "ar", PENICILLIN)])
    transcript["segments"][0].update(confidence=0.3, corrected=False)
    orch, enc, _ = _orchestrator(tmp_path, transcript, mock_referral_service)

    assert orch.draft_note(enc).ok
    assert orch.decide_note(enc, "approved", "dr_synthetic").reasons == ("low_confidence_uncorrected",)
    assert enc.state == State.NOTE_DRAFTED
    assert orch.correct_segment(enc, 2, PENICILLIN, "dr_synthetic").ok
    assert orch.draft_note(enc).ok
    assert orch.decide_note(enc, "approved", "dr_synthetic").ok
