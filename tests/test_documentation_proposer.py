"""Private proposer seam of draft_note(): candidates are verified before rendering.

``_draft(transcript, propose)`` is the shipped path with an injectable candidate
source; ``draft_note(transcript)`` uses the deterministic ``_propose``. These tests
inject proposers directly. No network, no files, synthetic data only.
"""

import dataclasses
from copy import deepcopy

import pytest

from core.validate_schemas import validate
from documentation_agent.claims import ClinicianOrder, KneePain
from documentation_agent.draft_note import (
    ConflictingSafetyFacts,
    NoSupportedStatements,
    UnresolvedOrder,
    UnverifiedCriticalFact,
    UnverifiedProposal,
    UnverifiedSymptom,
    _draft,
    _propose,
    draft_note,
)
from documentation_agent.recognizers import (
    AllergyDenial,
    recognize_clinician_order,
    recognize_denial,
    recognize_knee_pain,
)

PAIN = "عندي وجع بالركبة من أسبوعين."
DENIAL = "ما عندي حساسية."
ORDER = "بطلب صورة MRI للركبة."


@pytest.fixture(autouse=True)
def _english(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")


def transcript(*segments):
    doc = {"schema_version": "1.0", "encounter_id": "SYN-PROP-001", "segments": []}
    for index, (sid, speaker, text) in enumerate(segments):
        doc["segments"].append({"id": sid, "start": index * 2.0, "end": index * 2.0 + 1.5,
                                "text": text, "lang": "ar", "corrected": True, "speaker": speaker})
    assert validate("transcript", doc) == []
    return doc


def base():
    return transcript((1, "patient", PAIN), (2, "patient", DENIAL), (3, "doctor", ORDER))


def genuine():
    return [recognize_knee_pain(PAIN, 1), recognize_denial(DENIAL, 2), recognize_clinician_order(ORDER, 3)]


def fixed(*candidates):
    return lambda _transcript: list(candidates)


def statement_texts(note):
    return [st["text"] for section in note["sections"] for st in section["statements"]]


def assert_safe(raised, doc):
    message = str(raised.value)
    for segment in doc["segments"]:
        assert segment["text"].strip() not in message


# ---- the shipped path is unchanged -------------------------------------------
@pytest.mark.parametrize("doc", [
    base(),
    transcript((1, "patient", DENIAL)),
    transcript((1, "patient", "عندي ألم بركبتي من يومين"), (2, "doctor", "رح أطلب صورة أشعة للركبة")),
])
def test_default_proposer_is_the_shipped_path(doc):
    assert _draft(doc, _propose) == draft_note(doc)


# ---- genuine candidates are accepted -------------------------------------------
def test_genuine_candidates_in_any_order_render_canonically():
    doc = base()
    assert _draft(doc, fixed(*reversed(genuine()))) == draft_note(doc)


def test_genuine_subset_renders_only_what_was_proposed():
    doc = base()
    note = _draft(doc, fixed(recognize_knee_pain(PAIN, 1)))
    assert note["sections"] == [{"name": "chief_complaint", "statements": [
        {"id": 1, "text": "Patient reports knee pain for two weeks",
         "kind": "patient_statement", "source_ids": [1]}]}]


# ---- real source id, but a forged claim ------------------------------------------
def _replace(claim, **changes):
    return dataclasses.replace(claim, **changes)


FORGERIES = {
    "invented_duration": lambda: _replace(recognize_knee_pain(PAIN, 1), duration="month"),
    "invented_exam": lambda: _replace(recognize_clinician_order(ORDER, 3), exam="knee_xray"),
    "invented_known_flag": lambda: _replace(recognize_denial(DENIAL, 2), known=True),
    "false_start": lambda: _replace(recognize_knee_pain(PAIN, 1), start=1),
    "false_end": lambda: _replace(recognize_clinician_order(ORDER, 3), end=3),
    "pain_on_doctor_segment": lambda: _replace(recognize_knee_pain(PAIN, 1), segment_id=3),
    "order_on_patient_segment": lambda: _replace(recognize_clinician_order(ORDER, 3), segment_id=1),
    "denial_on_doctor_segment": lambda: _replace(recognize_denial(DENIAL, 2), segment_id=3),
    "unknown_segment": lambda: _replace(recognize_knee_pain(PAIN, 1), segment_id=99),
    "bool_segment_id": lambda: _replace(recognize_knee_pain(PAIN, 1), segment_id=True),
    "invalid_duration_value": lambda: _replace(recognize_knee_pain(PAIN, 1), duration="forever"),
}


@pytest.mark.parametrize("name", sorted(FORGERIES))
def test_forged_candidate_is_rejected(name):
    doc = base()
    with pytest.raises(UnverifiedProposal) as raised:
        _draft(doc, fixed(FORGERIES[name]()))
    assert str(raised.value) == "candidate claim could not be verified"
    assert_safe(raised, doc)


def test_wrong_speaker_with_matching_text_is_rejected():
    # The doctor repeats the patient's words; the text matches, the speaker does not.
    doc = transcript((1, "patient", PAIN), (4, "doctor", PAIN), (5, "patient", ORDER), (6, "doctor", DENIAL))
    for candidate in (recognize_knee_pain(PAIN, 4), recognize_clinician_order(ORDER, 5),
                      recognize_denial(DENIAL, 6)):
        with pytest.raises(UnverifiedProposal):
            _draft(doc, fixed(candidate))


class _AlwaysEqual(KneePain):
    def __eq__(self, other):
        return True

    __hash__ = KneePain.__hash__


@pytest.mark.parametrize("candidate", [
    {"segment_id": 1, "text": "FREE TEXT FROM PROPOSER"},
    "FREE TEXT FROM PROPOSER",
    None,
    _AlwaysEqual(1, 0, 1, None),
])
def test_untyped_or_subclassed_candidate_is_rejected(candidate):
    doc = base()
    with pytest.raises(UnverifiedProposal) as raised:
        _draft(doc, fixed(candidate))
    assert "FREE TEXT" not in str(raised.value)


def test_duplicate_candidates_are_rejected():
    claim = recognize_knee_pain(PAIN, 1)
    with pytest.raises(UnverifiedProposal):
        _draft(base(), fixed(claim, claim))


def test_empty_proposal_drafts_nothing():
    with pytest.raises(NoSupportedStatements):
        _draft(base(), fixed())


# ---- transcript-level holds do not depend on the proposer --------------------------
def _spy():
    calls = []

    def propose(doc):
        calls.append(doc)
        return [recognize_denial(DENIAL, 2)]
    return propose, calls


@pytest.mark.parametrize("segments, error", [
    # Conflicting allergy evidence: the proposer offers only the genuine denial.
    (((2, "patient", DENIAL), (7, "patient", "عندي حساسية من البنسلين")), ConflictingSafetyFacts),
    (((2, "patient", DENIAL), (8, "doctor", "عندك حساسية من البنسلين.")), ConflictingSafetyFacts),
    (((2, "patient", DENIAL), (9, "unknown", DENIAL)), UnverifiedCriticalFact),
    # Same-modality cancellation of the knee MRI, before or after the request.
    (((2, "patient", DENIAL), (3, "doctor", ORDER), (10, "doctor", "شطبنا الرنين.")), UnresolvedOrder),
    (((2, "patient", DENIAL), (10, "doctor", "خلص، ما في داعي للـMRI."), (3, "doctor", ORDER)), UnresolvedOrder),
    # Two durations: the proposer would omit one of them.
    (((2, "patient", DENIAL), (1, "patient", PAIN), (11, "patient", "عندي وجع بالركبة من يومين")), UnverifiedSymptom),
])
def test_holds_run_on_the_transcript_before_any_proposal(segments, error):
    doc = transcript(*segments)
    propose, calls = _spy()
    with pytest.raises(error):
        _draft(doc, propose)
    assert calls == []  # the proposer is never consulted once a hold applies
    with pytest.raises(error):
        _draft(doc, fixed())  # an absent candidate cannot bypass the hold either


# ---- proposer failures stay generic --------------------------------------------------
def test_proposer_exception_is_generic_and_unchained():
    doc = base()

    def leaky(d):
        raise RuntimeError(d["segments"][0]["text"])

    with pytest.raises(UnverifiedProposal) as raised:
        _draft(doc, leaky)
    assert str(raised.value) == "candidate proposal failed"
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert_safe(raised, doc)


def test_non_iterable_result_is_generic():
    with pytest.raises(UnverifiedProposal) as raised:
        _draft(base(), lambda d: 42)
    assert str(raised.value) == "candidate proposal failed"


def test_raising_candidate_comparison_is_generic():
    class Boom:
        def __eq__(self, other):
            raise RuntimeError(PAIN)

        __hash__ = object.__hash__

    candidate = KneePain(Boom(), 0, 1, None)
    with pytest.raises(UnverifiedProposal) as raised:
        _draft(base(), fixed(candidate))
    assert PAIN.strip(".") not in str(raised.value)


def test_proposer_cannot_mutate_the_transcript():
    doc = base()
    original = deepcopy(doc)

    def vandal(d):
        d["segments"][0]["text"] = "عندي وجع بالركبة من شهر"
        d["segments"][0]["speaker"] = "doctor"
        return genuine()

    assert _draft(doc, vandal) == draft_note(original)
    assert doc == original


def test_rendered_text_comes_only_from_the_fixed_table():
    note = _draft(base(), fixed(*genuine()))
    assert statement_texts(note) == ["Patient reports knee pain for two weeks",
                                     "Patient reports no allergies",
                                     "Clinician requests an MRI of the knee"]
    assert all(isinstance(i, int) and not isinstance(i, bool)
               for section in note["sections"] for st in section["statements"] for i in st["source_ids"])


def test_allergy_denial_type_is_the_recognizer_dataclass():
    assert type(recognize_denial(DENIAL, 2)) is AllergyDenial
    assert type(recognize_clinician_order(ORDER, 3)) is ClinicianOrder
