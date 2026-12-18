"""Synthetic cases for the first symptom slice: reported knee pain."""

from copy import deepcopy
from dataclasses import replace

import pytest

from core.validate_schemas import check_consistency
from documentation_agent.draft_note import NoSupportedStatements, draft_note
from tests.test_documentation_rules import make_transcript


@pytest.mark.parametrize("lang,expected", [
    ("en", "Patient reports knee pain for two weeks"),
    ("he", "דיווח המטופל: כאב בברך מזה שבועיים"),
])
def test_note_preserves_duration_speaker_and_source(monkeypatch, lang, expected):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", lang)
    transcript = make_transcript(("صباح الخير", "doctor", "ar"),
                                 ("عندي وجع بالركبة من أسبوعين", "patient", "ar"))
    old = deepcopy(transcript)
    note = draft_note(transcript)
    assert transcript == old
    assert check_consistency(transcript, note=note) == []
    assert note["language"] == lang and note["status"] == "draft" and "approval" not in note
    assert note["sections"] == [{"name": "chief_complaint", "statements": [{
        "id": 1, "text": expected, "kind": "patient_statement", "source_ids": [20],
    }]}]


@pytest.mark.parametrize("text,expected", [
    ("عندي وجع بالركبة", "Patient reports knee pain"),
    ("عندي ألم بركبتي من يومين", "Patient reports knee pain for two days"),
    ("عندي وجع بالركبة من شهر", "Patient reports knee pain for one month"),
])
def test_duration_is_neither_guessed_nor_hardcoded(monkeypatch, text, expected):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    note = draft_note(make_transcript((text, "patient", "ar")))
    assert note["sections"][0]["statements"][0]["text"] == expected


def test_doctor_question_does_not_become_patient_report():
    with pytest.raises(NoSupportedStatements):
        draft_note(make_transcript(("عندك وجع بالركبة من أسبوعين؟", "doctor", "ar")))


@pytest.mark.parametrize("text,speaker", [
    ("أمي عندها وجع بالركبة من أسبوعين", "patient"),
    ("ما عندي وجع بالركبة", "patient"),
    ("مش متأكد إذا عندي وجع بالركبة", "patient"),
    ("عندي وجع بالركبة من زمان", "patient"),
    ("عندي وجع بالركبة من أسبوعين", "unknown"),
    ("عندي وجع بالركبة؟", "patient"),
])
def test_unverified_pain_never_becomes_a_positive_claim(text, speaker):
    from documentation_agent.draft_note import UnverifiedSymptom
    with pytest.raises(UnverifiedSymptom) as raised:
        draft_note(make_transcript((text, speaker, "ar")))
    assert text not in str(raised.value)


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_reports_hold_the_draft(reverse):
    from documentation_agent.draft_note import UnverifiedSymptom
    cases = [("عندي وجع بالركبة من أسبوعين", "patient", "ar"),
             ("ما عندي وجع بالركبة", "patient", "ar")]
    with pytest.raises(UnverifiedSymptom):
        draft_note(make_transcript(*(cases[::-1] if reverse else cases)))


def test_symptom_and_allergy_keep_distinct_sections_and_unique_statement_ids():
    transcript = make_transcript(("ما عندي حساسية معروفة", "patient", "ar"),
                                 ("عندي وجع بالركبة من أسبوعين", "patient", "ar"))
    note = draft_note(transcript)
    assert check_consistency(transcript, note=note) == []
    assert {section["name"]: section["statements"][0]["source_ids"]
            for section in note["sections"]} == {"chief_complaint": [20], "history": [17]}
    assert len({statement["id"] for section in note["sections"]
                for statement in section["statements"]}) == 2


def test_allergy_guardrail_still_blocks_when_there_is_a_verified_symptom():
    from documentation_agent.draft_note import UnverifiedCriticalFact
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(make_transcript(("مش متأكد إذا عندي حساسية", "patient", "ar"),
                                   ("عندي وجع بالركبة", "patient", "ar")))


def test_verifier_rejects_fabricated_duration_and_other_valid_source_id():
    from documentation_agent.recognizers import recognize_knee_pain
    from documentation_agent.verify import verifies_symptom

    clause = "عِنْدِي وَجَع بالركبة من أسبوعين"
    segments = make_transcript((f"  {clause}.  ", "patient", "ar"),
                               ("ألم بالركبة من شهر", "patient", "ar"))["segments"]
    source = segments[0]
    claim = recognize_knee_pain(source["text"], source["id"])
    assert claim is not None
    assert source["text"][claim.start:claim.end] == clause
    sources = {segment["id"]: segment for segment in segments}
    assert verifies_symptom(claim, sources)
    assert not verifies_symptom(replace(claim, duration="month"), sources)
    assert not verifies_symptom(replace(claim, segment_id=segments[1]["id"]), sources)
    assert not verifies_symptom(replace(claim, start=0), sources)
    assert not verifies_symptom(claim, {source["id"]: {**source, "speaker": "doctor"}})
