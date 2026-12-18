"""Synthetic regressions: explicitly stated left/right knee pain.

Side comes only from an explicit, whole-clause first-person patient statement.
Absent, bilateral, negated, uncertain, conflicting or unattributed laterality is
never guessed: it renders without a side or is held. Expected wording is literal.
"""

from copy import deepcopy
from dataclasses import replace

import pytest

from core.demo_modules import demo_transcribe
from core.validate_schemas import check_consistency
from documentation_agent.claims import KneePain
from documentation_agent.draft_note import (
    NoSupportedStatements, UnverifiedProposal, UnverifiedSymptom, _draft, _propose, draft_note,
)
from documentation_agent.recognizers import recognize_knee_pain
from tests.harness import OrchestratorTestCase
from tests.fixtures import mock_referral_service
from tests.test_documentation_rules import make_transcript

TEAM_CORRECTION = "عندي وجع بالركبة اليسرى من أسبوعين"
E2E_CORRECTION = "عندي وجع بالركبة اليسرى"


def _statements(note):
    return [(s["text"], s["source_ids"]) for section in note["sections"] for s in section["statements"]]


@pytest.mark.parametrize("lang,expected", [
    ("en", "Patient reports left knee pain for two weeks"),
    ("he", "דיווח המטופל: כאב בברך השמאלית מזה שבועיים"),
])
def test_team_correction_keeps_left_side_and_duration(monkeypatch, lang, expected):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", lang)
    transcript = make_transcript(("صباح الخير", "doctor", "ar"), (TEAM_CORRECTION, "patient", "ar"))
    old = deepcopy(transcript)
    note = draft_note(transcript)
    assert transcript == old
    assert check_consistency(transcript, note=note) == []
    assert note["sections"] == [{"name": "chief_complaint", "statements": [{
        "id": 1, "text": expected, "kind": "patient_statement", "source_ids": [20],
    }]}]


@pytest.mark.parametrize("lang,expected", [
    ("en", "Patient reports left knee pain"),
    ("he", "דיווח המטופל: כאב בברך השמאלית"),
])
def test_e2e_correction_without_duration(monkeypatch, lang, expected):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", lang)
    assert _statements(draft_note(make_transcript((E2E_CORRECTION, "patient", "ar")))) == [(expected, [17])]


@pytest.mark.parametrize("text,side,duration", [
    (TEAM_CORRECTION, "left", "two_weeks"),
    (E2E_CORRECTION, "left", None),
    ("عندي وجع بالركبة اليمنى من شهر", "right", "month"),
    ("عندي ألم بركبتي اليمنى", "right", None),
    ("أنا عندي ألم في ركبتي اليسرى من يومين.", "left", "two_days"),
    ("عندي وجع بركبتي اليمين", "right", None),
    ("عندي وجع بركبتي الشمال من أسبوعين", "left", "two_weeks"),
    ("عندي وجع بالركبة اليسار", "left", None),
    ("عندي وجعٌ بالرُّكبةِ اليُسرى مِن أُسبوعَين", "left", "two_weeks"),
])
def test_recognizer_reads_side_and_keeps_original_offsets(text, side, duration):
    claim = recognize_knee_pain(text, 4)
    assert claim == KneePain(4, 0, len(text.rstrip(".")), duration, side)


@pytest.mark.parametrize("lang,text,expected", [
    ("en", "عندي ألم بركبتي اليمنى من يومين", "Patient reports right knee pain for two days"),
    ("he", "عندي ألم بركبتي اليمنى من يومين", "דיווח המטופל: כאב בברך הימנית מזה יומיים"),
    ("en", "عندي وجع بالركبة من أسبوعين", "Patient reports knee pain for two weeks"),
    ("he", "عندي وجع بالركبة", "דיווח המטופל: כאב בברך"),
])
def test_rendering_is_exact_and_absent_side_is_not_guessed(monkeypatch, lang, text, expected):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", lang)
    assert _statements(draft_note(make_transcript((text, "patient", "ar")))) == [(expected, [17])]


@pytest.mark.parametrize("text,speaker", [
    (TEAM_CORRECTION, "unknown"),
    (TEAM_CORRECTION, None),
    ("ما عندي وجع بالركبة اليسرى", "patient"),
    ("مش متأكد إذا عندي وجع بالركبة اليمنى", "patient"),
    ("يمكن عندي وجع بالركبة اليسرى", "patient"),
    ("عندي وجع بالركبة اليسرى؟", "patient"),
    ("أمي عندها وجع بالركبة اليسرى", "patient"),
    ("عندي وجع بالركبتين", "patient"),
    ("عندي وجع بركبتيّ الاثنتين", "patient"),
    ("عندي وجع بالركبة اليمنى واليسرى", "patient"),
    ("عندي وجع بالركبة اليسرى اليمنى", "patient"),
    ("عندي وجع بالركبة اليسرى أو اليمنى", "patient"),
    ("عندي وجع بالركبة اليسرى ومش اليمنى", "patient"),
])
def test_unclear_laterality_is_held_not_guessed(text, speaker):
    with pytest.raises(UnverifiedSymptom) as raised:
        draft_note(make_transcript((text, speaker, "ar")))
    assert text not in str(raised.value)


def test_doctor_sided_question_is_not_a_patient_report():
    with pytest.raises(NoSupportedStatements):
        draft_note(make_transcript(("عندك وجع بالركبة اليسرى من أسبوعين؟", "doctor", "ar")))


def test_conflicting_explicit_sides_across_segments_are_held():
    with pytest.raises(UnverifiedSymptom):
        draft_note(make_transcript(("عندي وجع بالركبة اليسرى", "patient", "ar"),
                                   ("عندي وجع بالركبة اليمنى", "patient", "ar")))


def test_mixed_unsided_and_sided_keep_individual_attribution(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    note = draft_note(make_transcript(("عندي وجع بالركبة من أسبوعين", "patient", "ar"),
                                      ("عندي وجع بالركبة اليسرى", "patient", "ar")))
    assert _statements(note) == [("Patient reports knee pain for two weeks", [17]),
                                 ("Patient reports left knee pain", [20])]


def test_same_side_repeated_is_kept_per_segment(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "he")
    note = draft_note(make_transcript((E2E_CORRECTION, "patient", "ar"), (TEAM_CORRECTION, "patient", "ar")))
    assert _statements(note) == [("דיווח המטופל: כאב בברך השמאלית", [17]),
                                 ("דיווח המטופל: כאב בברך השמאלית מזה שבועיים", [20])]


@pytest.mark.parametrize("text,forged", [
    (TEAM_CORRECTION, "right"),
    (TEAM_CORRECTION, None),
    ("عندي وجع بالركبة من أسبوعين", "left"),
    ("عندي وجع بالركبة اليمنى", "left"),
    (TEAM_CORRECTION, "both"),
])
def test_forged_side_fails_whole_source_verification(text, forged):
    transcript = make_transcript((text, "patient", "ar"))

    def forging(t):
        return [replace(claim, side=forged) for claim in _propose(t)]

    with pytest.raises(UnverifiedProposal):
        _draft(transcript, forging)


def test_forged_span_with_correct_side_still_fails():
    transcript = make_transcript((TEAM_CORRECTION, "patient", "ar"))

    def narrowed(t):
        return [replace(claim, end=claim.end - 10) for claim in _propose(t)]

    with pytest.raises(UnverifiedProposal):
        _draft(transcript, narrowed)


class ScriptedCorrectionFlowTest(OrchestratorTestCase):
    """The shared synthetic demo transcript, the real P2 drafter, the team's correction."""

    def test_corrected_left_knee_redraft_reaches_approval(self):
        from documentation_agent.draft_note import draft_note as real_drafter

        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("RAFIQ_NOTE_LANGUAGE", "en")
            orch = self.build(transcriber=demo_transcribe, drafter=real_drafter,
                              referrals=lambda n, t: mock_referral_service(n, t, 1))
            enc = self.started(orch)
            self.assertTrue(orch.draft_note(enc).ok)
            self.assertTrue(orch.correct_segment(enc, 1, TEAM_CORRECTION, self.dr).ok)
            result = orch.draft_note(enc)
            self.assertTrue(result.ok, result.reasons)
            self.assertEqual(_statements(enc.note), [("Patient reports left knee pain for two weeks", [1])])
            self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
