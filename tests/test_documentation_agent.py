"""First documentation-agent acceptance case. All data is synthetic."""
from core.validate_schemas import check_consistency, validate
from tests.fixtures import valid_transcript


def test_draft_note_preserves_patient_allergy_negation_and_source():
    # Arrange: one corrected statement from the patient, with a stable source ID.
    transcript = valid_transcript()
    patient = transcript["segments"][1]
    patient["text"] = "ما عندي حساسية معروفة"
    transcript["segments"] = [patient]
    assert validate("transcript", transcript) == []

    # Act: use the real Person 2 entry point, not the team's demo stub.
    from documentation_agent.draft_note import draft_note

    note = draft_note(transcript)

    # Assert: valid draft, exactly one supported claim, and no lost negation.
    assert check_consistency(transcript, note=note) == []
    assert note["status"] == "draft"
    statements = [s for section in note["sections"] for s in section["statements"]]
    assert len(statements) == 1
    statement = statements[0]
    assert statement["kind"] == "patient_statement"
    assert statement["source_ids"] == [patient["id"]]
    # Short accepted rewrites for this specific case, not a general polarity classifier.
    accepted = {
        "en": {"no known allergies", "the patient reports no known allergies",
               "patient reports no known allergies", "the patient denies known allergies",
               "patient denies known allergies"},
        "he": {"אין אלרגיות ידועות", "ללא אלרגיות ידועות",
               "המטופל מדווח שאין לו אלרגיות ידועות",
               "המטופלת מדווחת שאין לה אלרגיות ידועות"},
    }
    assert statement["text"].strip().rstrip(".").casefold() in accepted[note["language"]], (
        "The note did not preserve the patient's report of no known allergies."
    )
