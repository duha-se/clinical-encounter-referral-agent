"""Synthetic cases for the Phase 1 entry point and source evidence."""

from copy import deepcopy

import pytest

from core.validate_schemas import check_consistency
from documentation_agent.draft_note import (
    ConflictingSafetyFacts,
    NoSupportedStatements,
    UnverifiedCriticalFact,
    draft_note,
)
from documentation_agent.recognizers import recognize_denial
from tests.fixtures import valid_transcript


def make_transcript(*cases):
    transcript = valid_transcript()
    seed = transcript["segments"][1]
    transcript["segments"] = [
        {**seed, "id": 17 + i * 3, "text": text, "speaker": speaker, "lang": lang}
        for i, (text, speaker, lang) in enumerate(cases)
    ]
    for segment in transcript["segments"]:
        if segment["speaker"] is None:
            del segment["speaker"]
    return transcript


@pytest.mark.parametrize("language,known_text,plain_text", [
    ("en", "Patient reports no known allergies", "Patient reports no allergies"),
    ("he", "אין אלרגיות ידועות", "אין אלרגיות"),
])
@pytest.mark.parametrize("text,known", [
    ("ما عندي حساسيه", False),
    ("أنا ما عندي أي حساسية معروفة", True),
    ("ليس لدي حساسية", False),
    ("لا، ما عندي حساسية", False),
    ("  مَا عِنْدِي حَسَاسِيَّةٌ مَعْرُوفَةٌ.  ", True),
])
def test_denial_stays_attributed(monkeypatch, language, known_text, plain_text, text, known):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", language)
    transcript = make_transcript((text, "patient", "ar"))
    original = deepcopy(transcript)
    note = draft_note(transcript)
    assert transcript == original
    assert check_consistency(transcript, note=note) == []
    assert note["status"] == "draft" and "approval" not in note
    assert note["language"] == language
    assert note["sections"][0]["statements"] == [{
        "id": 1, "text": known_text if known else plain_text,
        "kind": "patient_statement", "source_ids": [17],
    }]


def test_evidence_span_preserves_original_arabic():
    clause = "مَا عِنْدِي حَسَاسِيَّةٌ"
    text = f"  لا،   {clause}. "
    claim = recognize_denial(text, 57)
    assert claim is not None and claim.segment_id == 57
    assert text[claim.start:claim.end] == clause


@pytest.mark.parametrize("text,speaker,lang", [
    ("مش متأكد إذا عندي حساسية", "patient", "ar"),
    ("يمكن ما عندي حساسية", "patient", "ar"),
    ("أمي ما عندها حساسية", "patient", "ar"),
    ("ابني عنده حساسية، أنا لا", "patient", "ar"),
    ("ما عندي حساسية من الأكل", "patient", "ar"),
    ("ما عندي سخونة وعندي حساسية من الغبار", "patient", "ar"),
    ("ما عندي حساسية بس صار معي طفح من دوا", "patient", "ar"),
    ("ما عندي حساسية؟", "patient", "ar"),
    ("عندي حساسية من البنسلين", "patient", "ar"),
    ("ما عندي حساسية", "unknown", "ar"),
    ("ما عندي حساسية", None, "ar"),
    ("I have a penicillin allergy", "patient", "en"),
    ("יש לי אלרגיה", "patient", "he"),
])
def test_unverified_allergy_blocks_without_echoing_text(text, speaker, lang):
    transcript = make_transcript((text, speaker, lang))
    original = deepcopy(transcript)
    with pytest.raises(UnverifiedCriticalFact) as raised:
        draft_note(transcript)
    assert text not in str(raised.value)
    assert transcript == original


@pytest.mark.parametrize("other", ["عندي حساسية من البنسلين", "ما عندي حساسية من الأكل"])
@pytest.mark.parametrize("reverse", [True, False])
def test_cross_segment_conflict_is_order_independent(other, reverse):
    cases = [("ما عندي حساسية", "patient", "ar"), (other, "patient", "ar")]
    with pytest.raises(ConflictingSafetyFacts):
        draft_note(make_transcript(*(cases[::-1] if reverse else cases)))


def test_unsupported_or_ambiguous_segments_are_not_used_as_patient_evidence():
    with pytest.raises(NoSupportedStatements):
        draft_note(make_transcript(("ما عندي حساسية", "doctor", "ar")))
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(make_transcript(("ما عندي حساسية", "patient", "ar"),
                                   ("مش متأكد إذا عندي حساسية", "unknown", "ar")))
    with pytest.raises(NoSupportedStatements):
        draft_note(make_transcript(("صباح الخير", "patient", "ar")))


def test_rejects_unsupported_output_language(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "ar")
    with pytest.raises(ValueError, match="unsupported note language"):
        draft_note(make_transcript(("ما عندي حساسية", "patient", "ar")))


def test_rejects_duplicate_source_ids():
    transcript = make_transcript(("ما عندي حساسية", "patient", "ar"),
                                 ("ما عندي حساسية", "patient", "ar"))
    transcript["segments"][1]["id"] = transcript["segments"][0]["id"]
    with pytest.raises(ValueError, match="invalid transcript"):
        draft_note(transcript)
