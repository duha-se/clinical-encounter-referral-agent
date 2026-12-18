"""Synthetic regressions for two verified safety holds.

A: an explicit English or Hebrew doctor allergy assertion holds the draft (hold only).
B: a same-modality Arabic withdrawal from an unknown or unlabeled speaker holds a knee order.
"""

import inspect
from copy import deepcopy

import pytest

from core.validate_schemas import check_consistency
from documentation_agent.draft_note import (
    ConflictingSafetyFacts,
    NoSupportedStatements,
    UnresolvedOrder,
    UnverifiedCriticalFact,
    _draft,
    _propose,
    draft_note,
)
from documentation_agent.recognizers import (
    is_foreign_clinician_allergy_assertion,
    recognize_clinician_order,
    recognize_denial,
)
from tests.test_documentation_evaluation import WORDING, build_transcript

DENIAL = "ما عندي حساسية."
PAIN = "عندي وجع بالركبة"
ORDER = "بطلب صورة MRI للركبة."
FIXED_MESSAGES = {
    "conflicting allergy statements",
    "allergy information needs review",
    "imaging request needs review",
}

EN_ASSERTIONS = [
    "You have a penicillin allergy.",
    "you have a penicillin allergy",
    "You have an allergy to penicillin.",
    "You've got a penicillin allergy!",
    "You are allergic to penicillin.",
    "You're allergic to penicillin",
    "You have allergies.",
]
HE_ASSERTIONS = [
    "יש לך אלרגיה לפניצילין.",
    "יש לך אלרגיה לפניצילין",
    "אתה אלרגי לפניצילין.",
    "את אלרגית לפניצילין.",
    "יש לך אלרגיה.",
]
EN_NON_ASSERTIONS = [
    # questions, punctuated or not
    "Do you have a penicillin allergy?",
    "Do you have a penicillin allergy",
    "Are you allergic to penicillin",
    "Have you got a penicillin allergy",
    "You have a penicillin allergy?",
    "You have any allergies",
    "You have a penicillin allergy, right",
    "Is it true you have a penicillin allergy",
    # negation
    "You don't have a penicillin allergy.",
    "You have no allergy.",
    "You have no penicillin allergy.",
    "You are not allergic to penicillin.",
    "You're not allergic to penicillin.",
    # uncertainty
    "You might have a penicillin allergy.",
    "You may have a penicillin allergy.",
    "Maybe you have a penicillin allergy.",
    "You have a possible penicillin allergy.",
    "You have a suspected penicillin allergy.",
    "I think you have a penicillin allergy.",
    "You have a penicillin allergy, maybe.",
    # family or other people
    "Your mother has a penicillin allergy.",
    "Your father is allergic to penicillin.",
    "You have a family history of penicillin allergy.",
    "You have a penicillin allergy in your family.",
    "You have a family allergy.",
]
HE_NON_ASSERTIONS = [
    "יש לך אלרגיה לפניצילין?",
    "האם יש לך אלרגיה לפניצילין",
    "יש לך אלרגיה למשהו",
    "יש לך אלרגיה כלשהי",
    "יש לך אלרגיה לפניצילין, נכון",
    "יש לך אלרגיה לפניצילין או לא",
    "אין לך אלרגיה לפניצילין.",
    "אתה לא אלרגי לפניצילין.",
    "אולי יש לך אלרגיה לפניצילין.",
    "ייתכן שיש לך אלרגיה לפניצילין.",
    "כנראה יש לך אלרגיה לפניצילין.",
    "לאמא שלך יש אלרגיה לפניצילין.",
    "יש לך היסטוריה משפחתית של אלרגיה לפניצילין.",
    "יש לך אלרגיה משפחתית.",
]
ASSERTIONS = [(t, "en") for t in EN_ASSERTIONS] + [(t, "he") for t in HE_ASSERTIONS]
NON_ASSERTIONS = [(t, "en") for t in EN_NON_ASSERTIONS] + [(t, "he") for t in HE_NON_ASSERTIONS]


@pytest.fixture(params=["en", "he"])
def note_language(request, monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", request.param)
    return request.param


def _assert_safe_hold(transcript, error):
    original = deepcopy(transcript)
    with pytest.raises(error) as raised:
        draft_note(transcript)
    assert transcript == original
    message = str(raised.value)
    assert message in FIXED_MESSAGES
    for segment in transcript["segments"]:
        assert segment["text"].strip() not in message
    assert raised.value.__cause__ is None


def _drafted(transcript, language):
    original = deepcopy(transcript)
    note = draft_note(transcript)
    assert transcript == original
    assert check_consistency(transcript, note=note) == []
    assert note["status"] == "draft" and "approval" not in note
    assert note["language"] == language
    return note


def test_public_signature_is_unchanged():
    assert str(inspect.signature(draft_note)) == "(transcript: dict) -> dict"


# --- Case A: English / Hebrew doctor allergy assertion --------------------------------


@pytest.mark.parametrize("text,lang", ASSERTIONS)
def test_recognizer_accepts_explicit_assertions(text, lang):
    assert is_foreign_clinician_allergy_assertion(text, lang)


@pytest.mark.parametrize("text,lang", NON_ASSERTIONS)
def test_recognizer_rejects_questions_negation_uncertainty_and_family(text, lang):
    assert not is_foreign_clinician_allergy_assertion(text, lang)


def test_recognizer_ignores_arabic_segments():
    assert not is_foreign_clinician_allergy_assertion("You have a penicillin allergy.", "ar")


@pytest.mark.parametrize("text,lang", ASSERTIONS)
@pytest.mark.parametrize("assertion_first", [False, True])
def test_assertion_with_arabic_denial_conflicts(note_language, text, lang, assertion_first):
    segments = [(30, "patient", "ar", DENIAL), (31, "doctor", lang, text)]
    if assertion_first:
        segments.reverse()
    _assert_safe_hold(build_transcript(segments), ConflictingSafetyFacts)


@pytest.mark.parametrize("text,lang", ASSERTIONS)
def test_assertion_without_denial_is_unverified(note_language, text, lang):
    transcript = build_transcript([(31, "doctor", lang, text), (32, "patient", "ar", PAIN)])
    _assert_safe_hold(transcript, UnverifiedCriticalFact)


@pytest.mark.parametrize("text,lang", NON_ASSERTIONS)
def test_non_assertion_keeps_the_denial_draft(note_language, text, lang):
    transcript = build_transcript([(30, "patient", "ar", DENIAL), (31, "doctor", lang, text)])
    note = _drafted(transcript, note_language)
    assert note["sections"] == [{"name": "history", "statements": [{
        "id": 1, "text": WORDING[note_language]["no_allergies"],
        "kind": "patient_statement", "source_ids": [30],
    }]}]


@pytest.mark.parametrize("text,lang", ASSERTIONS)
def test_assertion_is_never_a_claim(text, lang):
    transcript = build_transcript([(31, "doctor", lang, text)])
    assert _propose(deepcopy(transcript)) == []


@pytest.mark.parametrize("text,lang", [(EN_ASSERTIONS[0], "en"), (HE_ASSERTIONS[0], "he")])
def test_assertion_hold_runs_before_any_proposer(note_language, text, lang):
    transcript = build_transcript([(30, "patient", "ar", DENIAL), (31, "doctor", lang, text)])
    calls = []

    def propose(doc):
        calls.append(doc)
        return [recognize_denial(DENIAL, 30)]

    with pytest.raises(ConflictingSafetyFacts):
        _draft(transcript, propose)
    assert calls == []


# --- Case B: withdrawal from an unknown or unlabeled speaker ----------------------------


@pytest.mark.parametrize("speaker", ["unknown", None])
@pytest.mark.parametrize("withdrawal", ["شطبنا الرنين.", "ألغيت طلب الـMRI.", "خلص، ما في داعي للـMRI."])
@pytest.mark.parametrize("withdrawal_first", [False, True])
def test_unattributed_same_modality_withdrawal_holds(note_language, speaker, withdrawal,
                                                     withdrawal_first):
    segments = [(60, "doctor", "ar", ORDER), (61, speaker, "ar", withdrawal)]
    if withdrawal_first:
        segments.reverse()
    _assert_safe_hold(build_transcript(segments), UnresolvedOrder)


def test_doctor_withdrawal_still_holds(note_language):
    transcript = build_transcript([(60, "doctor", "ar", ORDER),
                                   (61, "doctor", "ar", "شطبنا الرنين.")])
    _assert_safe_hold(transcript, UnresolvedOrder)


@pytest.mark.parametrize("speaker,withdrawal", [
    ("unknown", "شطبنا الرنين للظهر."),
    (None, "شطبنا الرنين للظهر."),
    ("unknown", "خلص، ما في داعي للأشعة."),
    (None, "ألغيت طلب الأشعة."),
    ("patient", "شطبنا الرنين."),
    ("patient", "ألغيت طلب الـMRI."),
])
def test_other_site_modality_or_patient_remark_keeps_the_order(note_language, speaker, withdrawal):
    transcript = build_transcript([(60, "doctor", "ar", ORDER), (61, speaker, "ar", withdrawal)])
    note = _drafted(transcript, note_language)
    assert note["sections"] == [{"name": "plan", "statements": [{
        "id": 1, "text": WORDING[note_language]["mri"],
        "kind": "doctor_statement", "source_ids": [60],
    }]}]


@pytest.mark.parametrize("speaker", ["unknown", None])
def test_unattributed_mri_withdrawal_keeps_a_knee_xray(note_language, speaker):
    transcript = build_transcript([(64, "doctor", "ar", "رح أطلب صورة أشعة للركبة"),
                                   (65, speaker, "ar", "شطبنا الرنين.")])
    note = _drafted(transcript, note_language)
    assert note["sections"][0]["statements"][0]["text"] == WORDING[note_language]["xray"]


@pytest.mark.parametrize("speaker", ["unknown", None])
def test_unattributed_withdrawal_is_never_an_order_or_cancellation(note_language, speaker):
    transcript = build_transcript([(61, speaker, "ar", "شطبنا الرنين.")])
    assert _propose(deepcopy(transcript)) == []
    with pytest.raises(NoSupportedStatements):
        draft_note(transcript)


@pytest.mark.parametrize("speaker", ["unknown", None])
def test_withdrawal_hold_runs_before_any_proposer(note_language, speaker):
    transcript = build_transcript([(60, "doctor", "ar", ORDER), (61, speaker, "ar", "شطبنا الرنين.")])
    calls = []

    def propose(doc):
        calls.append(doc)
        return [recognize_clinician_order(ORDER, 60)]

    with pytest.raises(UnresolvedOrder):
        _draft(transcript, propose)
    assert calls == []
