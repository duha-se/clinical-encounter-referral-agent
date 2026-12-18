"""Only a doctor's explicit, supported imaging request enters the draft plan."""

from dataclasses import replace

import pytest

from core.validate_schemas import check_consistency
from documentation_agent.draft_note import NoSupportedStatements, draft_note
from tests.test_documentation_rules import make_transcript


@pytest.mark.parametrize("language,expected", [
    ("en", "Clinician requests an MRI of the knee"),
    ("he", "הרופא מבקש בדיקת MRI של הברך"),
])
def test_order_is_an_unapproved_doctor_statement_with_its_own_source(monkeypatch, language, expected):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", language)
    transcript = make_transcript(("عندي وجع بالركبة من أسبوعين", "patient", "ar"),
                                 ("بطلب تصوير رنين مغناطيسي للركبة.", "doctor", "ar"))
    note = draft_note(transcript)
    assert note["status"] == "draft" and "approval" not in note
    assert note["language"] == language and check_consistency(transcript, note=note) == []
    assert note["sections"][0]["statements"][0]["source_ids"] == [17]
    assert note["sections"][1] == {"name": "plan", "statements": [{
        "id": 2, "text": expected, "kind": "doctor_statement", "source_ids": [20],
    }]}


def test_distinguishes_mri_from_xray(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    note = draft_note(make_transcript(("رح أطلب صورة أشعة للركبة", "doctor", "ar")))
    assert note["sections"][0]["statements"][0]["text"] == "Clinician requests an X-ray of the knee"


@pytest.mark.parametrize("text,speaker", [
    ("بطلب صورة MRI للركبة", "patient"),
    ("بطلب صورة MRI للركبة", "unknown"),
    ("بطلب صورة MRI للركبة", None),
    ("بنحتاج صورة MRI للركبة؟", "doctor"),
    ("هل بطلب صورة MRI للركبة", "doctor"),
    ("ممكن نطلب صورة MRI للركبة", "doctor"),
    ("رح أطلب صورة MRI للركبة إذا زاد الوجع", "doctor"),
    ("ما بنحتاج صورة MRI للركبة", "doctor"),
    ("بفكر بطلب صورة MRI للركبة", "doctor"),
    ("رح أطلب صورة MRI", "doctor"),
    ("رح أطلب تحويلة لأخصائي عظام", "doctor"),
])
def test_nonorders_or_unsupported_requests_are_not_recorded_as_orders(text, speaker):
    with pytest.raises(NoSupportedStatements):
        draft_note(make_transcript((text, speaker, "ar")))


def test_discussion_of_imaging_does_not_erase_supported_symptom():
    note = draft_note(make_transcript(("عندي وجع بالركبة", "patient", "ar"),
                                     ("ممكن نطلب صورة MRI للركبة", "doctor", "ar")))
    assert [s["name"] for s in note["sections"]] == ["chief_complaint"]


def test_withdrawn_order_not_shown_as_active():
    from documentation_agent.draft_note import UnresolvedOrder
    with pytest.raises(UnresolvedOrder):
        draft_note(make_transcript(("بطلب صورة MRI للركبة", "doctor", "ar"),
                                   ("ألغيت طلب صورة MRI للركبة", "doctor", "ar")))


def test_verifier_checks_modality_exact_span_and_doctor_source():
    from documentation_agent.recognizers import recognize_clinician_order
    from documentation_agent.verify import verifies_order
    clause = "رَح أَطلب صورة MRI للركبة"
    segments = make_transcript((f"  {clause}. ", "doctor", "ar"),
                               ("بطلب صورة أشعة للركبة", "doctor", "ar"))["segments"]
    source = segments[0]
    claim = recognize_clinician_order(source["text"], source["id"])
    assert claim is not None
    assert source["text"][claim.start:claim.end] == clause
    sources = {segment["id"]: segment for segment in segments}
    assert verifies_order(claim, sources)
    assert not verifies_order(replace(claim, exam="knee_xray"), sources)
    assert not verifies_order(replace(claim, segment_id=segments[1]["id"]), sources)
    assert not verifies_order(replace(claim, start=0), sources)
    assert not verifies_order(claim, {source["id"]: {**source, "speaker": "patient"}})
