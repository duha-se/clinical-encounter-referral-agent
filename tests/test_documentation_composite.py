"""One segment holding exactly two supported Arabic claims: knee pain and a drug allergy.

All inputs are synthetic. Nothing here is clinical validation.
"""
from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from core.validate_schemas import check_consistency
from documentation_agent.draft_note import (
    ConflictingSafetyFacts, NoSupportedStatements, UnverifiedCriticalFact, UnverifiedProposal,
    UnverifiedSymptom, _draft, _propose, draft_note,
)
from tests.fixtures import mock_referral_service
from tests.test_documentation_evaluation import build_transcript
from tests.test_documentation_positive_allergy import _orchestrator
from tests.test_documentation_scripted_allergy import REACTION, full

LIVE = "عندي وجع بالركبة اليسرى من أسبوعين وعندي حساسية من السلفا"
KNEE_TEXT = "Patient reports left knee pain for two weeks"
PREFIX = "Patient-reported medication allergy (not clinically verified): "
REFUSALS = (ConflictingSafetyFacts, UnverifiedCriticalFact, UnverifiedSymptom)


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")


def one(text, speaker="patient", lang="ar", segment_id=9):
    return build_transcript([(segment_id, speaker, lang, text)])


def statements(note):
    return [(section["name"], s["text"], s["source_ids"])
            for section in note["sections"] for s in section["statements"]]


def expected(knee=KNEE_TEXT, drug="السلفا", source=9):
    return [("chief_complaint", knee, [source]), ("history", PREFIX + drug, [source])]


@pytest.mark.parametrize("text,knee,drug", [
    (LIVE, KNEE_TEXT, "السلفا"),
    (LIVE + ".", KNEE_TEXT, "السلفا"),
    ("عندي حساسية من السلفا وعندي وجع بالركبة اليسرى من أسبوعين", KNEE_TEXT, "السلفا"),
    ("عندي وجع بالركبة، وعندي حساسية من البنسلين", "Patient reports knee pain", "البنسلين"),
    ("عندي وجع بالركبة اليمنى. عندي حساسية من البنسلين.", "Patient reports right knee pain", "البنسلين"),
    ("أنا عندي ألم في ركبتي من شهر، وأنا عندي حساسية من الأسبرين",
     "Patient reports knee pain for one month", "الأسبرين"),
    ("آه، عندي حساسية من السلفا، وعندي وجع بركبتي", "Patient reports knee pain", "السلفا"),
    ("  عِنْدِي وَجَع بالركبة وَعِنْدِي حَسَاسِيَّة من البِنِسْلِين  ", "Patient reports knee pain", "البِنِسْلِين"),
])
def test_both_claims_are_drafted_from_the_one_segment(text, knee, drug):
    transcript = one(text)
    original = copy.deepcopy(transcript)
    note = draft_note(transcript)
    assert transcript == original
    assert check_consistency(transcript, note=note) == []
    assert note["status"] == "draft" and "approval" not in note
    assert statements(note) == expected(knee, drug)


def test_claims_keep_exact_original_spans():
    claims = {type(c).__name__: c for c in _propose(one(LIVE))}
    assert LIVE[claims["KneePain"].start:claims["KneePain"].end] == "عندي وجع بالركبة اليسرى من أسبوعين"
    assert LIVE[claims["AllergyReport"].start:claims["AllergyReport"].end] == "عندي حساسية من السلفا"


@pytest.mark.parametrize("text", [
    # unverified or unknown drug names are never corrected
    "عندي وجع بالركبة وعندي حساسية من السلفى",
    "عندي وجع بالركبة وعندي حساسية من البنسليم",
    "عندي وجع بالركبة وعندي حساسية من الغبار",
    "عندي وجع بالركبة وعندي حساسية من السلفا والغبار",
    # negation, doubt, question
    "عندي وجع بالركبة وما عندي حساسية من السلفا",
    "ما عندي وجع بالركبة وعندي حساسية من السلفا",
    "عندي وجع بالركبة ويمكن عندي حساسية من السلفا",
    "يمكن عندي وجع بالركبة وعندي حساسية من السلفا",
    "عندي وجع بالركبة وعندي حساسية من السلفا؟",
    "عندي وجع بالركبة وعندي حساسية من السلفا بس مش متأكد",
    # relative or third party
    "عندي وجع بالركبة وأمي عندها حساسية من السلفا",
    "أمي عندها وجع بالركبة وعندي حساسية من السلفا",
    "عندي وجع بالركبة وعنده حساسية من السلفا",
    # a third or unsupported clause
    "عندي وجع بالركبة وعندي حساسية من السلفا وعندي سكري",
    "عندي وجع بالركبة وعندي حساسية من السلفا وعندي وجع بالركبة",
    "صباح الخير، عندي وجع بالركبة وعندي حساسية من السلفا",
    f"{LIVE}. {REACTION}",
    # not two independently complete claims joined clearly
    "عندي وجع بالركبة وحساسية من السلفا",
    "عندي وجع بالركبة عندي حساسية من السلفا",
    "عندي وجع بالركبة بس عندي حساسية من السلفا",
    "عندي وجع بالركبتين وعندي حساسية من السلفا",
])
def test_anything_else_stays_held(text):
    transcript = one(text)
    with pytest.raises(REFUSALS) as raised:
        draft_note(transcript)
    assert text not in str(raised.value)


@pytest.mark.parametrize("speaker", ["unknown", None])
def test_unattributed_speaker_is_held(speaker):
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(one(LIVE, speaker))


def test_doctor_first_person_remark_is_still_not_patient_evidence():
    with pytest.raises(NoSupportedStatements):
        draft_note(one(LIVE, "doctor"))


@pytest.mark.parametrize("lang", ["en", "he"])
def test_wrong_language_label_is_held(lang):
    with pytest.raises(REFUSALS):
        draft_note(one(LIVE, lang=lang))


@pytest.mark.parametrize("other,error", [
    ("ما عندي حساسية.", ConflictingSafetyFacts),
    ("أخدت السلفا وما صار معي إشي", UnverifiedCriticalFact),
    ("بس مش متأكدة", UnverifiedCriticalFact),
    (REACTION, UnverifiedCriticalFact),  # not attached to a composed segment
    ("ما عندي وجع بالركبة", UnverifiedSymptom),
    ("عندي وجع بالركبة اليمنى", UnverifiedSymptom),
])
def test_other_segments_still_hold_the_composed_one(other, error):
    with pytest.raises(error):
        draft_note(build_transcript([(1, "patient", "ar", LIVE), (2, "patient", "ar", other)]))


@pytest.mark.parametrize("omitted", ["KneePain", "AllergyReport", None])
def test_proposer_cannot_omit_either_claim(omitted):
    def propose(doc):
        return [c for c in _propose(doc) if omitted and type(c).__name__ != omitted]

    with pytest.raises(UnverifiedProposal):
        _draft(one(LIVE), propose)


@pytest.mark.parametrize("kind,change", [
    ("KneePain", {"side": "right"}), ("KneePain", {"duration": "month"}),
    ("KneePain", {"start": 1}), ("KneePain", {"segment_id": 1}),
    ("AllergyReport", {"allergens": ("البنسلين",)}), ("AllergyReport", {"start": 0}),
    ("AllergyReport", {"reaction": REACTION}), ("AllergyReport", {"segment_id": 1}),
])
def test_forged_claim_is_rejected(kind, change):
    def propose(doc):
        return [replace(c, **change) if type(c).__name__ == kind else c for c in _propose(doc)]

    with pytest.raises(UnverifiedProposal):
        _draft(one(LIVE), propose)


def test_low_confidence_blocks_approval_of_both_until_corrected(tmp_path):
    transcript = one(LIVE)
    transcript["segments"][0].update(confidence=0.3, corrected=False)
    orch, enc, _ = _orchestrator(tmp_path, transcript, mock_referral_service)
    assert orch.draft_note(enc).ok
    assert orch.decide_note(enc, "approved", "dr_synthetic").reasons == ("low_confidence_uncorrected",)
    assert orch.correct_segment(enc, 9, LIVE, "dr_synthetic").ok
    assert orch.draft_note(enc).ok and "approval" not in enc.note
    assert orch.refer(enc).reasons == ("referral_requires_approved_note",)
    assert orch.decide_note(enc, "approved", "dr_synthetic").ok
    assert orch.refer(enc).ok
    assert statements(enc.note) == expected()


def test_full_script_still_drafts_the_sulfa_report():
    (statement,) = statements(draft_note(full()))
    assert statement[0] == "history" and statement[1].startswith(PREFIX + "السلفا; reaction")


# --- "السلفة" is not "السلفا": a misheard drug name is never accepted or corrected ---------

MISHEARD = ["السلفة", "السلفه", "سلفة", "سلفه", "السَّلْفَة", "أدوية السلفة"]


@pytest.mark.parametrize("name", MISHEARD)
@pytest.mark.parametrize("template", [
    "عندي حساسية من {}",
    "آه، عندي حساسية من {}.",
    "عندي وجع بالركبة وعندي حساسية من {}",
    "عندي حساسية من {} وعندي وجع بالركبة",
    "عندي حساسية من البنسلين و{}",
])
def test_misheard_sulfa_is_held_alone_and_composed(template, name):
    transcript = one(template.format(name))
    assert _propose(copy.deepcopy(transcript)) == []
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(transcript)


@pytest.mark.parametrize("other", [
    "عندي وجع بالركبة", "ما عندي حساسية.", "عندي حساسية من البنسلين.",
])
def test_unverified_composite_never_leaves_a_partial_note(other):
    """Neither the knee claim nor another verified claim survives on its own."""
    composite = "عندي وجع بالركبة وعندي حساسية من السلفة"
    with pytest.raises((UnverifiedCriticalFact, ConflictingSafetyFacts)):
        draft_note(build_transcript([(1, "patient", "ar", other), (2, "patient", "ar", composite)]))


@pytest.mark.parametrize("speaker,text", [
    ("patient", "أخدت السلفة وما صار معي إشي"),
    ("doctor", "تمام، بسجلها بالملف: حساسية من السلفة."),
])
def test_misheard_name_still_holds_a_verified_report(speaker, text):
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(build_transcript([(1, "patient", "ar", "عندي حساسية من السلفا."), (2, speaker, "ar", text)]))


def test_vocabulary_has_no_name_shared_between_substances():
    from documentation_agent.medications import MEDICATIONS
    from documentation_agent.normalize import normalize

    rows: dict[str, set[int]] = {}
    for row, names in enumerate(MEDICATIONS):
        for name in names:
            rows.setdefault(normalize(name)[0].lower(), set()).add(row)
    assert [name for name, found in rows.items() if len(found) > 1] == []
    assert "سلفه" not in rows
