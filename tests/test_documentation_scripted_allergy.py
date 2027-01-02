"""The tracked synthetic script ``ar_long_01``, run in full, and its safety variants.

Turns come from ``transcription/prepare_arabic_long_scenarios.py`` (project-written,
not recordings, not real patients). Nothing here is clinical validation.
"""
from __future__ import annotations

import copy
import re

import pytest

from core.validate_schemas import check_consistency
from documentation_agent.draft_note import (
    ConflictingSafetyFacts, UnverifiedCriticalFact, UnverifiedProposal, _draft, _propose, draft_note,
)
from tests.fixtures import mock_referral_service
from tests.test_documentation_evaluation import build_transcript
from tests.test_documentation_positive_allergy import _orchestrator
from transcription.prepare_arabic_long_scenarios import SCENARIOS

TURNS = SCENARIOS["ar_long_01"]["turns"]
REPORT = "آه، عندي حساسية من السلفا."
REACTION = "مرة أخدت دوا فيه سلفا وطلع معي طفح بكل جسمي."
ASK = "منيح. عندك حساسية من أي دوا؟"
OTHERS = "وغير السلفا؟ بنسلين مثلا؟"
TOLERATED = "لا، البنسلين أخدته قبل وما صار معي إشي."
ACK = "تمام، بسجلها بالملف: حساسية من أدوية السلفا. وبالعيلة، في حدا عنده سكري أو أمراض قلب؟"
PREFIX = "Patient-reported medication allergy (not clinically verified): "
WORDS = "; reaction in the patient's own words: "
EXPECTED = PREFIX + "السلفا" + WORDS + REACTION.rstrip(".")


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")


def full(split=False):
    """Every scripted turn with its speaker; ids are 1..n in order."""
    segments = []
    for speaker, text in TURNS:
        parts = re.findall(r"[^.!?؟]+[.!?؟]*", text) if split else [text]
        segments += [(speaker, part.strip()) for part in parts]
    return build_transcript([(i, speaker, "ar", text) for i, (speaker, text) in enumerate(segments, 1)])


def ids(transcript, *texts):
    return [next(s["id"] for s in transcript["segments"] if s["text"] == text) for text in texts]


def allergy(note):
    (section,) = note["sections"]
    assert section["name"] == "history"
    (statement,) = section["statements"]
    return statement


def test_the_script_still_has_the_turns_under_test():
    texts = [text for _, text in TURNS]
    for turn in (ASK, f"{REPORT} {REACTION}", OTHERS, TOLERATED, ACK):
        assert turn in texts


def test_full_script_drafts_the_allergy_with_its_source():
    transcript = full()
    original = copy.deepcopy(transcript)
    note = draft_note(transcript)
    assert transcript == original and len(transcript["segments"]) == len(TURNS)
    assert check_consistency(transcript, note=note) == []
    assert note["status"] == "draft" and "approval" not in note
    assert allergy(note) == {"id": 1, "text": EXPECTED, "kind": "patient_statement",
                             "source_ids": ids(transcript, f"{REPORT} {REACTION}")}


def test_full_script_split_into_sentences_cites_both_patient_segments():
    transcript = full(split=True)
    note = draft_note(transcript)
    assert allergy(note)["text"] == EXPECTED
    assert allergy(note)["source_ids"] == ids(transcript, REPORT, REACTION)


def test_hebrew_note_keeps_the_original_words(monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "he")
    text = allergy(draft_note(full()))["text"]
    assert "السلفا" in text and REACTION.rstrip(".") in text and "התגובה במילות המטופל" in text


@pytest.mark.parametrize("report", [None, "عندي حساسية من البنسلين."])
def test_acknowledgment_without_a_matching_report_holds(report):
    """Never evidence, and never silently dropped from a symptom-only note."""
    segments = [(1, "patient", "ar", "عندي وجع بالركبة"), (2, "doctor", "ar", ACK)]
    if report:
        segments.insert(1, (3, "patient", "ar", report))
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(build_transcript(segments))


def test_acknowledgment_against_a_denial_conflicts():
    with pytest.raises(ConflictingSafetyFacts):
        draft_note(build_transcript([(1, "patient", "ar", "ما عندي حساسية."), (2, "doctor", "ar", ACK)]))


def test_doctor_first_person_remark_is_still_ignored():
    note = draft_note(build_transcript([
        (1, "patient", "ar", "عندي وجع بالركبة"), (2, "doctor", "ar", "عندي حساسية من البنسلين."),
    ]))
    assert [s["name"] for s in note["sections"]] == ["chief_complaint"]


def _replaced(old, new, split=False):
    transcript = full(split)
    next(s for s in transcript["segments"] if s["text"] == old)["text"] = new
    return transcript


@pytest.mark.parametrize("old,new", [
    # acknowledgment that is not exactly the verified drug, or says more
    (ACK, "تمام، بسجلها بالملف: حساسية من البنسلين."),
    (ACK, "تمام، بسجلها بالملف: حساسية من أدوية السلفا والبنسلين."),
    (ACK, "تمام، ما بسجلها بالملف: حساسية من أدوية السلفا."),
    (ACK, "تمام، يمكن حساسية من أدوية السلفا."),
    (ACK, "تمام، بسجلها بالملف: حساسية من أدوية السلفا. مع إني مش مقتنع."),
    # questions that carry an assertion
    (ASK, "منيح. ما عندك حساسية من أي دوا، صح؟"),
    (OTHERS, "السلفا مش حساسية، صح؟"),
    (OTHERS, "وغير السلفا؟ أنا شايف إنها مش حساسية."),
    # the same drug contradicted, doubted or attributed to family
    (TOLERATED, "لا، السلفا أخدتها قبل وما صار معي إشي."),
    (TOLERATED, "بس مش متأكدة."),
    (TOLERATED, "يمكن السلفا لأ."),
    (TOLERATED, "أمي عندها حساسية من السلفا."),
    (TOLERATED, "ما عندي حساسية من أي دوا."),
    # reaction to a different drug that was never reported
    (TOLERATED, "مرة أخدت بنسلين وطلع معي طفح."),
    # report turn with unsupported reaction text
    (f"{REPORT} {REACTION}", f"{REPORT} مرة أخدت دوا فيه بنسلين وطلع معي طفح بكل جسمي."),
    (f"{REPORT} {REACTION}", f"{REPORT} مرة أخدت دوا فيه سلفا وما طلع معي طفح."),
    (f"{REPORT} {REACTION}", f"{REPORT} أمي أخدت دوا فيه سلفا وطلع معها طفح."),
    (f"{REPORT} {REACTION}", f"{REPORT} {REACTION} بس مش متأكدة."),
    (f"{REPORT} {REACTION}", f"{REPORT} مرة أخدت دوا فيه سلفا وطلع معي طفح خطير كتير."),
])
def test_altered_script_is_held(old, new):
    with pytest.raises((UnverifiedCriticalFact, ConflictingSafetyFacts)):
        draft_note(_replaced(old, new))


@pytest.mark.parametrize("speaker", ["unknown", "doctor"])
def test_reaction_from_anyone_else_is_not_attached(speaker):
    transcript = full(split=True)
    next(s for s in transcript["segments"] if s["text"] == REACTION)["speaker"] = speaker
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(transcript)


def test_acknowledgment_before_the_report_is_held():
    transcript = build_transcript([(1, "doctor", "ar", ACK), (2, "patient", "ar", REPORT)])
    with pytest.raises(UnverifiedCriticalFact):
        draft_note(transcript)


@pytest.mark.parametrize("change", [{"reaction": None}, {"reaction": "طفح خفيف"},
                                    {"reaction_segment_id": None}, {"allergens": ("البنسلين",)}])
def test_forged_or_dropped_reaction_is_rejected(change):
    from dataclasses import replace

    def propose(doc):
        return [replace(claim, **change) for claim in _propose(doc)]

    with pytest.raises(UnverifiedProposal):
        _draft(full(split=True), propose)


def test_full_script_through_the_approval_gate(tmp_path):
    transcript = full(split=True)
    cited = ids(transcript, REPORT, REACTION)
    transcript["segments"][cited[1] - 1].update(confidence=0.3, corrected=False)
    orch, enc, audit = _orchestrator(tmp_path, transcript, mock_referral_service)

    assert orch.draft_note(enc).ok and "approval" not in enc.note
    assert orch.refer(enc).reasons == ("referral_requires_approved_note",)
    assert orch.decide_note(enc, "approved", "dr_synthetic").reasons == ("low_confidence_uncorrected",)
    assert orch.correct_segment(enc, cited[1], REACTION, "dr_synthetic").ok
    assert orch.draft_note(enc).ok
    assert orch.decide_note(enc, "approved", "dr_synthetic").ok
    assert orch.refer(enc).ok
    assert allergy(enc.note)["source_ids"] == cited
    assert audit.verify_chain().ok
