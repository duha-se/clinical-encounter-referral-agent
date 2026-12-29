"""P2 -> referral handoff regression: a real P2 note reaches the referral callback only after doctor approval.

Scope, stated plainly:
* Real ``documentation_agent.draft_note.draft_note`` and real ``core.orchestrator.Orchestrator`` with its
  default guardrails. No production code is patched; the only setup seam is ``RAFIQ_NOTE_LANGUAGE``.
* Person 1 and Person 3 modules are stand-ins: a synthetic transcriber that returns a hand-written transcript
  for a synthetic audio file, and a call-counting referral callback that returns
  ``tests.fixtures.mock_referral_service`` (the checkout's own schema-valid referral fixture).
* Not coupled to ``DemoRun``, ``core.demo_modules`` or the demo's canned suggestion.
* Works on the local contract v1.0 and on team contract v1.1 through public contracts only: ``start`` takes
  ``consent``/``recorded_by`` where the checkout's signature declares them; schema versions are read from the
  checkout's own schema files, never from the drafter.
* Audit database and audio live in pytest's ``tmp_path``. No network, no model, no API key. All data is synthetic.
"""
from __future__ import annotations

import copy
import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

from core.audit_log import AuditLog
from core.orchestrator import Encounter, Orchestrator, OrchestratorConfig, State
from core.validate_schemas import check_consistency, validate
from documentation_agent.draft_note import draft_note
from tests.fixtures import mock_referral_service

REPO = Path(__file__).resolve().parents[1]
EID = "enc_p2_handoff_001"
DOCTOR = "dr_synthetic"
FIXED = datetime(2026, 12, 16, 9, 30, tzinfo=timezone.utc)
DECIDED_AT = "2026-12-16T09:30:00Z"
AUDIO_NAME = "synthetic_visit.wav"

GREETING = "صباح الخير، شو بوجعك؟"
KNEE_HEARD = "عندي وجع بالركبة من أسبوعين"            # as transcribed: no side, low confidence
KNEE_CORRECTED = "عندي وجع بالركبة اليسرى من أسبوعين"  # the doctor's correction: explicit left knee
MRI_REQUEST = "بطلب تصوير رنين مغناطيسي للركبة."      # explicit clinician request the P2 recognizer supports

# Literal expected wording (RAFIQ_NOTE_LANGUAGE=en); nothing calls the renderer to compute it.
KNEE_TEXT = "Patient reports knee pain for two weeks"
LEFT_KNEE_TEXT = "Patient reports left knee pain for two weeks"
MRI_TEXT = "Clinician requests an MRI of the knee"
STATEMENT_KEYS = {"id", "text", "kind", "source_ids"}  # no references, review_status or edited from P2


def schema_const(name: str) -> str:
    """The version the checkout's own schema declares, read independently of every module."""
    schema = json.loads((REPO / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))
    version = schema["properties"]["schema_version"]
    return version["const"] if "const" in version else version["enum"][-1]  # referral: ["1.1", "1.2"], newest last


def synthetic_transcript() -> dict:
    return {
        "schema_version": schema_const("transcript"),
        "encounter_id": EID,
        "segments": [
            {"id": 0, "start": 0.0, "end": 2.5, "text": GREETING, "lang": "ar",
             "corrected": False, "speaker": "doctor", "confidence": 0.97},
            {"id": 1, "start": 2.7, "end": 6.0, "text": KNEE_HEARD, "lang": "ar",
             "corrected": False, "speaker": "patient", "confidence": 0.41},  # below the 0.6 threshold
            {"id": 2, "start": 6.2, "end": 9.4, "text": MRI_REQUEST, "lang": "ar",
             "corrected": False, "speaker": "doctor", "confidence": 0.93},
        ],
    }


def expected_sections(knee_text: str) -> list[dict]:
    return [
        {"name": "chief_complaint", "statements": [
            {"id": 1, "text": knee_text, "kind": "patient_statement", "source_ids": [1]}]},
        {"name": "plan", "statements": [
            {"id": 2, "text": MRI_TEXT, "kind": "doctor_statement", "source_ids": [2]}]},
    ]


def statements(note: dict) -> list[dict]:
    return [st for section in note["sections"] for st in section["statements"]]


def takes_consent(orch: Orchestrator) -> bool:
    """Contract v1.1 ``start(..., *, consent, recorded_by)``; contract v1.0 ``start(encounter_id, audio_ref)``."""
    params = inspect.signature(orch.start).parameters
    return "consent" in params and "recorded_by" in params


def test_real_p2_note_reaches_referral_only_after_doctor_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("RAFIQ_NOTE_LANGUAGE", "en")
    audio_root = tmp_path / "audio"
    audio_root.mkdir()
    audio_file = audio_root / AUDIO_NAME
    audio_file.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")  # synthetic header only; never decoded
    audit = AuditLog(tmp_path / "audit.db", clock=lambda: FIXED)
    transcript = synthetic_transcript()

    calls = {"transcriber": 0, "drafter": 0, "referral": 0}
    received: list[tuple[dict, dict]] = []

    def transcriber(encounter_id, audio_path):
        calls["transcriber"] += 1
        assert encounter_id == EID and Path(audio_path) == audio_file.resolve()
        return copy.deepcopy(transcript)

    def drafter(doc):
        calls["drafter"] += 1
        return draft_note(doc)  # the real P2 function, unwrapped

    def referral_callback(note, doc):
        calls["referral"] += 1
        received.append((copy.deepcopy(note), copy.deepcopy(doc)))
        return mock_referral_service(note, doc)

    orch = Orchestrator(
        transcriber=transcriber, note_drafter=drafter, referral_service=referral_callback,
        audit=audit, config=OrchestratorConfig(audio_root), clock=lambda: FIXED,
    )
    consent_contract = takes_consent(orch)

    # 1. No consent: nothing is transcribed, nothing is drafted, nothing is referred.
    if consent_contract:
        refused = orch.start(EID, AUDIO_NAME, consent=False, recorded_by=DOCTOR)
        assert not refused.ok and refused.reasons == ("consent_required",)
        assert refused.encounter == Encounter(EID)  # CREATED, no transcript, no note, no referral
    else:  # contract v1.0 has no consent gate in start(); assert that shape rather than skipping
        assert list(inspect.signature(orch.start).parameters) == ["encounter_id", "audio_ref"]
    assert calls == {"transcriber": 0, "drafter": 0, "referral": 0}

    started = (orch.start(EID, AUDIO_NAME, consent=True, recorded_by=DOCTOR) if consent_contract
               else orch.start(EID, AUDIO_NAME))
    assert started.ok, started.reasons
    enc = started.encounter
    assert enc.state == State.TRANSCRIBED and enc.transcript == transcript
    assert calls["transcriber"] == 1

    # 2. Referral before any note is refused by state; the callback is untouched.
    early = orch.refer(enc)
    assert not early.ok and early.reasons == ("invalid_state:transcribed",)
    assert calls["referral"] == 0

    # 3. Local, deterministic draft: every statement cites its own source; no suggestion is invented.
    drafted = orch.draft_note(enc)
    assert drafted.ok, drafted.reasons
    assert enc.state == State.NOTE_DRAFTED
    assert enc.note == {"schema_version": schema_const("note"), "encounter_id": EID, "language": "en",
                        "status": "draft", "sections": expected_sections(KNEE_TEXT)}
    assert all(set(st) == STATEMENT_KEYS and st["kind"] != "suggestion" for st in statements(enc.note))
    first_draft = copy.deepcopy(enc)

    # 4. Referral of an unapproved draft is blocked by the guardrail; the callback is untouched.
    unapproved = orch.refer(enc)
    assert not unapproved.ok and unapproved.reasons == ("referral_requires_approved_note",)
    assert enc == first_draft and calls["referral"] == 0

    # 5. Approval is blocked while the cited knee segment is low-confidence and uncorrected.
    blocked = orch.decide_note(enc, "approved", DOCTOR)
    assert not blocked.ok and blocked.reasons == ("low_confidence_uncorrected",)
    assert enc == first_draft  # still an unapproved draft
    assert not orch.refer(enc).ok and calls["referral"] == 0

    # 6. The doctor corrects the transcript: the stale draft is discarded, then redrafted citing the left knee.
    corrected = orch.correct_segment(enc, 1, KNEE_CORRECTED, DOCTOR)
    assert corrected.ok, corrected.reasons
    assert enc.state == State.TRANSCRIBED and enc.note is None
    assert enc.transcript["segments"][1] == {**transcript["segments"][1], "text": KNEE_CORRECTED, "corrected": True}
    redrafted = orch.draft_note(enc)
    assert redrafted.ok, redrafted.reasons
    assert enc.note["status"] == "draft" and "approval" not in enc.note
    assert enc.note["sections"] == expected_sections(LEFT_KNEE_TEXT)
    assert all(set(st) == STATEMENT_KEYS and st["kind"] != "suggestion" for st in statements(enc.note))
    assert calls == {"transcriber": 1, "drafter": 2, "referral": 0}

    # 7. Explicit doctor approval, recorded by the orchestrator under the doctor's label.
    approved = orch.decide_note(enc, "approved", DOCTOR)
    assert approved.ok, approved.reasons
    assert enc.state == State.NOTE_APPROVED
    assert enc.note["status"] == "approved"
    assert enc.note["approval"] == {"decided_by": DOCTOR, "decided_at": DECIDED_AT}
    assert enc.note["sections"] == expected_sections(LEFT_KNEE_TEXT)
    assert calls["referral"] == 0  # approval alone never hands off

    # 8. Exactly one referral callback, with the approved real note and its source-linked doctor request.
    referred = orch.refer(enc)
    assert referred.ok, referred.reasons
    assert calls["referral"] == 1 and len(received) == 1
    sent_note, sent_transcript = received[0]
    assert sent_note == enc.note and sent_transcript == enc.transcript
    assert sent_note["status"] == "approved" and sent_note["approval"]["decided_by"] == DOCTOR
    plan = next(s for s in sent_note["sections"] if s["name"] == "plan")["statements"]
    assert plan == [{"id": 2, "text": MRI_TEXT, "kind": "doctor_statement", "source_ids": [2]}]
    source = {seg["id"]: seg for seg in sent_transcript["segments"]}[2]
    assert (source["speaker"], source["lang"], source["text"]) == ("doctor", "ar", MRI_REQUEST)
    knee = next(s for s in sent_note["sections"] if s["name"] == "chief_complaint")["statements"]
    assert knee[0]["source_ids"] == [1]
    assert {seg["id"]: seg for seg in sent_transcript["segments"]}[1]["text"] == KNEE_CORRECTED

    # 9. Schema-consistent handoff: approval flag set by code, every document valid against this checkout.
    assert enc.state == State.REFERRAL_READY
    referral = enc.referral
    assert referral["doctor_approved"] is True  # the fixture returned False; the orchestrator decides
    assert referral["encounter_id"] == EID
    assert referral["schema_version"] == schema_const("referral")
    assert validate("note", enc.note) == [] and validate("referral", referral) == []
    assert check_consistency(enc.transcript, enc.note, referral) == []

    # A second referral is refused by state: the callback still ran exactly once.
    again = orch.refer(enc)
    assert not again.ok and again.reasons == ("invalid_state:referral_ready",)
    assert calls == {"transcriber": 1, "drafter": 2, "referral": 1}

    # Audit trail: exact order, decisions under the doctor label, no patient text, intact chain.
    log = audit.events(EID)
    expected = ([("step_rejected", "system"), ("consent_recorded", DOCTOR)] if consent_contract else []) + [
        ("transcript_created", "system"),
        ("step_rejected", "system"),        # early referral: wrong state
        ("note_drafted", "system"),
        ("guardrail_blocked", "system"),    # referral of an unapproved draft
        ("guardrail_blocked", "system"),    # approval with an uncorrected low-confidence source
        ("guardrail_blocked", "system"),    # referral retried while still unapproved
        ("segment_corrected", DOCTOR),
        ("note_invalidated", "system"),
        ("note_drafted", "system"),
        ("note_approved", DOCTOR),
        ("referral_created", "system"),
        ("step_rejected", "system"),        # second referral: wrong state
    ]
    assert [(e.event_type, e.actor) for e in log] == expected
    blocked_at = [e.details["checkpoint"] for e in log if e.event_type == "guardrail_blocked"]
    assert blocked_at == ["before_referral", "before_approval", "before_referral"]
    assert [e.source_ids for e in log if e.event_type == "note_approved"] == [(1, 2)]
    created = next(e for e in log if e.event_type == "referral_created")
    assert created.details == {"service_id": referral["service"]["service_id"],
                               "handoff_type": referral["handoff_type"], "needs_form17": referral["needs_form17"]}
    dumped = json.dumps([[e.details, e.actor] for e in log], ensure_ascii=False)
    for text in (GREETING, KNEE_HEARD, KNEE_CORRECTED, MRI_REQUEST, LEFT_KNEE_TEXT, MRI_TEXT):
        assert text not in dumped
    assert audit.verify_chain().ok
