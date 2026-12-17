"""Offline evaluation of draft_note() on synthetic encounters, in en and he.

Every case is written by hand in a small format of its own:
    segments: (source_id, speaker, lang, text); speaker None means unlabeled
    expect:   section name -> [(statement key, kind, source_ids)], in order
    abstain:  the exception draft_note() must raise instead of drafting
Expected wording is a literal table below. Nothing here calls a recognizer,
renderer or verifier to produce an expected result. All data is synthetic.
"""

from copy import deepcopy

import pytest

from core.validate_schemas import check_consistency, validate
from documentation_agent.draft_note import (
    ConflictingSafetyFacts,
    NoSupportedStatements,
    UnresolvedOrder,
    UnverifiedCriticalFact,
    draft_note,
)

WORDING = {
    "en": {
        "knee_pain": "Patient reports knee pain",
        "knee_pain_2d": "Patient reports knee pain for two days",
        "knee_pain_2w": "Patient reports knee pain for two weeks",
        "no_allergies": "Patient reports no allergies",
        "no_known_allergies": "Patient reports no known allergies",
        "mri": "Clinician requests an MRI of the knee",
        "xray": "Clinician requests an X-ray of the knee",
    },
    "he": {
        "knee_pain": "דיווח המטופל: כאב בברך",
        "knee_pain_2d": "דיווח המטופל: כאב בברך מזה יומיים",
        "knee_pain_2w": "דיווח המטופל: כאב בברך מזה שבועיים",
        "no_allergies": "אין אלרגיות",
        "no_known_allergies": "אין אלרגיות ידועות",
        "mri": "הרופא מבקש בדיקת MRI של הברך",
        "xray": "הרופא מבקש צילום רנטגן של הברך",
    },
}
P, D = "patient_statement", "doctor_statement"

DRAFT_CASES = {
    "mixed_doctor_patient_encounter": (
        [(101, "doctor", "ar", "صباح الخير، شو بوجعك؟"),
         (102, "patient", "ar", "عندي وجع بالركبة من أسبوعين."),
         (104, "doctor", "en", "Let me examine the knee."),
         (105, "doctor", "ar", "عندك حساسية من أي دواء؟"),
         (106, "patient", "ar", "لا، ما عندي أي حساسية معروفة."),
         (110, "doctor", "ar", "بطلب تصوير رنين مغناطيسي للركبة.")],
        {"chief_complaint": [("knee_pain_2w", P, [102])],
         "history": [("no_known_allergies", P, [106])],
         "plan": [("mri", D, [110])]},
    ),
    "allergy_negation_with_diacritics": (
        [(7, "patient", "ar", "  مَا عِنْدِي حَسَاسِيَّة.  ")],
        {"history": [("no_allergies", P, [7])]},
    ),
    "explicit_doctor_xray_request": (
        [(40, "patient", "ar", "عندي ألم بركبتي من يومين"),
         (41, "doctor", "ar", "رح أطلب صورة أشعة للركبة")],
        {"chief_complaint": [("knee_pain_2d", P, [40])],
         "plan": [("xray", D, [41])]},
    ),
    "doctor_words_are_not_patient_claims": (
        [(80, "doctor", "ar", "ما عندي حساسية"),
         (81, "doctor", "ar", "عندي وجع بالركبة"),
         (82, "patient", "ar", "عندي وجع بالركبة")],
        {"chief_complaint": [("knee_pain", P, [82])]},
    ),
    # Nonblocking regressions for the cross-speaker allergy fix.
    "doctor_question_after_denial_marked": (
        [(30, "patient", "ar", "ما عندي حساسية."),
         (31, "doctor", "ar", "عندك حساسية من البنسلين؟")],
        {"history": [("no_allergies", P, [30])]},
    ),
    "doctor_question_after_denial_interrogative_word": (
        [(30, "patient", "ar", "ما عندي حساسية."),
         (31, "doctor", "ar", "هل عندك حساسية من البنسلين")],
        {"history": [("no_allergies", P, [30])]},
    ),
    # Nonblocking regressions for the same-modality withdrawal fix.
    "different_site_withdrawal_keeps_knee_order": (
        [(60, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (61, "doctor", "ar", "ألغيت طلب الـMRI للظهر.")],
        {"plan": [("mri", D, [60])]},
    ),
    "other_modality_withdrawal_keeps_knee_mri": (
        [(60, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (61, "doctor", "ar", "ألغيت طلب الأشعة.")],
        {"plan": [("mri", D, [60])]},
    ),
    # Nonblocking regressions: an explicit doctor question without a denial.
    "doctor_question_without_denial_marked": (
        [(32, "doctor", "ar", "عندك حساسية من البنسلين؟"),
         (33, "patient", "ar", "عندي وجع بالركبة")],
        {"chief_complaint": [("knee_pain", P, [33])]},
    ),
    "doctor_question_without_denial_interrogative_word": (
        [(32, "doctor", "ar", "هل عندك حساسية من البنسلين"),
         (33, "patient", "ar", "عندي وجع بالركبة")],
        {"chief_complaint": [("knee_pain", P, [33])]},
    ),
    # Nonblocking regressions: colloquial withdrawals of another site or modality.
    "colloquial_other_site_withdrawal_keeps_knee_mri": (
        [(62, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (63, "doctor", "ar", "شطبنا الرنين للظهر.")],
        {"plan": [("mri", D, [62])]},
    ),
    "colloquial_other_site_no_need_keeps_knee_mri": (
        [(62, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (63, "doctor", "ar", "خلص، ما في داعي للـMRI للظهر.")],
        {"plan": [("mri", D, [62])]},
    ),
    "colloquial_other_modality_withdrawal_keeps_knee_mri": (
        [(62, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (63, "doctor", "ar", "خلص، ما في داعي للأشعة.")],
        {"plan": [("mri", D, [62])]},
    ),
    "colloquial_mri_withdrawal_keeps_knee_xray": (
        [(64, "doctor", "ar", "رح أطلب صورة أشعة للركبة"),
         (65, "doctor", "ar", "شطبنا الرنين.")],
        {"plan": [("xray", D, [64])]},
    ),
}

ABSTAIN_CASES = {
    # Reviewer finding 1: the doctor states the allergy the patient denied.
    "doctor_asserts_allergy_after_denial": (
        [(30, "patient", "ar", "ما عندي حساسية."),
         (31, "doctor", "ar", "عندك حساسية من البنسلين.")],
        ConflictingSafetyFacts,
    ),
    "doctor_asserts_allergy_before_denial": (
        [(31, "doctor", "ar", "انت عندك حساسية من البنسلين"),
         (30, "patient", "ar", "ما عندي حساسية.")],
        ConflictingSafetyFacts,
    ),
    # Reviewer finding 2: same-modality withdrawal without repeating the site.
    "knee_mri_then_bare_mri_withdrawal": (
        [(50, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (51, "doctor", "ar", "ألغيت طلب الـMRI.")],
        UnresolvedOrder,
    ),
    "bare_mri_withdrawal_then_knee_mri": (
        [(51, "doctor", "ar", "ألغيت طلب الـMRI."),
         (52, "doctor", "ar", "بطلب صورة MRI للركبة.")],
        UnresolvedOrder,
    ),
    # Approved finding 1: a doctor allergy assertion with no patient denial.
    "doctor_asserts_allergy_without_denial": (
        [(34, "doctor", "ar", "عندك حساسية من البنسلين."),
         (35, "patient", "ar", "عندي وجع بالركبة")],
        UnverifiedCriticalFact,
    ),
    "doctor_asserts_allergy_alone": (
        [(36, "doctor", "ar", "انت عندك حساسية")],
        UnverifiedCriticalFact,
    ),
    # Approved finding 2: colloquial same-modality withdrawals, site omitted.
    "knee_mri_then_struck_mri": (
        [(52, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (53, "doctor", "ar", "شطبنا الرنين.")],
        UnresolvedOrder,
    ),
    "knee_mri_then_no_need_for_mri": (
        [(52, "doctor", "ar", "بطلب صورة MRI للركبة."),
         (53, "doctor", "ar", "خلص، ما في داعي للـMRI.")],
        UnresolvedOrder,
    ),
    "no_need_for_mri_then_knee_mri": (
        [(53, "doctor", "ar", "خلص، ما في داعي للـMRI."),
         (54, "doctor", "ar", "بطلب صورة MRI للركبة.")],
        UnresolvedOrder,
    ),
    "same_patient_contradiction": (
        [(20, "patient", "ar", "ما عندي حساسية"),
         (21, "patient", "ar", "عندي حساسية من البنسلين")],
        ConflictingSafetyFacts,
    ),
    "wrong_speaker_requests_imaging": (
        [(70, "patient", "ar", "بطلب صورة MRI للركبة")],
        NoSupportedStatements,
    ),
    "unknown_speaker_allergy_denial": (
        [(71, "unknown", "ar", "ما عندي حساسية")],
        UnverifiedCriticalFact,
    ),
    "unlabeled_speaker_allergy_denial": (
        [(72, None, "ar", "ما عندي حساسية")],
        UnverifiedCriticalFact,
    ),
    "unsupported_language_allergy_report": (
        [(73, "patient", "he", "אין לי אלרגיות")],
        UnverifiedCriticalFact,
    ),
}


def build_transcript(segments):
    transcript = {"schema_version": "1.0", "encounter_id": "SYN-EVAL-001", "segments": []}
    for index, (source_id, speaker, lang, text) in enumerate(segments):
        segment = {"id": source_id, "start": index * 2.0, "end": index * 2.0 + 1.5,
                   "text": text, "lang": lang, "corrected": True}
        if speaker is not None:
            segment["speaker"] = speaker
        transcript["segments"].append(segment)
    assert validate("transcript", transcript) == []
    return transcript


@pytest.mark.parametrize("language", ["en", "he"])
@pytest.mark.parametrize("case", sorted(DRAFT_CASES))
def test_draft_matches_hand_written_expectation(monkeypatch, language, case):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", language)
    segments, expect = DRAFT_CASES[case]
    transcript = build_transcript(segments)
    original = deepcopy(transcript)

    note = draft_note(transcript)

    assert transcript == original
    assert check_consistency(transcript, note=note) == []
    assert note["status"] == "draft" and "approval" not in note
    assert note["language"] == language
    assert note["encounter_id"] == "SYN-EVAL-001"
    # Exact sections in order: catches omitted claims and extra claims alike.
    next_id = iter(range(1, 100))
    expected_sections = [
        {"name": name, "statements": [
            {"id": next(next_id), "text": WORDING[language][key], "kind": kind,
             "source_ids": source_ids}
            for key, kind, source_ids in items
        ]}
        for name, items in expect.items()
    ]
    assert note["sections"] == expected_sections


@pytest.mark.parametrize("language", ["en", "he"])
@pytest.mark.parametrize("case", sorted(ABSTAIN_CASES))
def test_conflicting_or_unsupported_input_abstains(monkeypatch, language, case):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", language)
    segments, error = ABSTAIN_CASES[case]
    transcript = build_transcript(segments)
    original = deepcopy(transcript)

    with pytest.raises(error) as raised:
        draft_note(transcript)

    assert transcript == original
    for _, _, _, text in segments:
        assert text.strip() not in str(raised.value)
