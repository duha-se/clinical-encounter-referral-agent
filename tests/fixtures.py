"""Deterministic synthetic documents shared by unit, integration and E2E tests.

All content is invented; no real patient data may ever be added here.
"""
from __future__ import annotations

from typing import Any

ENCOUNTER_ID = "enc_001"


def valid_transcript() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "encounter_id": ENCOUNTER_ID,
        "segments": [
            {"id": 0, "start": 0.0, "end": 3.2, "text": "صباح الخير، شو الشكوى اليوم؟", "lang": "ar", "corrected": False, "speaker": "doctor"},
            {"id": 1, "start": 3.4, "end": 9.0, "text": "عندي وجع بالركبة من أسبوعين", "lang": "ar", "corrected": True, "speaker": "patient", "confidence": 0.62},
            {"id": 2, "start": 9.2, "end": 14.5, "text": "بنحتاج صورة MRI وتحويلة لأخصائي عظام", "lang": "ar", "corrected": False, "speaker": "doctor"},
        ],
    }


def valid_note(status: str = "draft") -> dict[str, Any]:
    note: dict[str, Any] = {
        "schema_version": "1.1",
        "encounter_id": ENCOUNTER_ID,
        "language": "he",
        "status": status,
        "sections": [
            {"name": "chief_complaint", "statements": [
                {"id": 1, "text": "כאב בברך כשבועיים", "kind": "patient_statement", "source_ids": [1]}]},
            {"name": "assessment", "statements": [
                {"id": 2, "text": "Possible meniscal injury", "kind": "suggestion", "source_ids": [],
                 "references": ["[synthetic] clinical guideline placeholder"], "review_status": "pending"}]},
            {"name": "plan", "statements": [
                {"id": 3, "text": "MRI של הברך והפניה לאורתופד", "kind": "doctor_statement", "source_ids": [2]}]},
        ],
    }
    if status != "draft":
        note["approval"] = {"decided_by": "dr_levi", "decided_at": "2026-12-07T10:15:00Z"}
    return note


def valid_referral(handoff_type: int = 1, doctor_approved: bool = True) -> dict[str, Any]:
    referral: dict[str, Any] = {
        "schema_version": "1.1",
        "encounter_id": ENCOUNTER_ID,
        "doctor_approved": doctor_approved,
        "service": {
            "service_id": "svc_mri_knee",
            "name": {"ar": "تصوير رنين مغناطيسي للركبة", "en": "Knee MRI", "he": "MRI ברך"},
            "codes": [{"authority": "clalit", "code": "MRI-0042"}, {"authority": "hospital", "code": "H-77-301"}],
            "locations": [{"name": "مركز التصوير الطبي، القدس", "languages": ["ar", "he"]}],
        },
        "needs_form17": False,
        "copay": {"amount": 25.0, "currency": "ILS", "exempt": False},
        "support": [{"kind": "accessible_transport", "description": "النقل المهيأ متاح عبر التأمين الوطني",
                     "documents": ["بطاقة الهوية", "تقرير طبي"]}],
        "handoff_type": handoff_type,
        "patient_card": {
            "where_to_book": "اتصل بمركز التصوير الطبي واحجز الموعد بنفسك",
            "what_to_bring": ["التحويلة", "بطاقة الصندوق"],
            "how_much": "25 شيكل مشاركة ذاتية",
            "coverage_confirmed_by": "الصندوق يؤكد التغطية",
            "appointment_confirmed_by": "المركز يؤكد الموعد",
        },
    }
    if handoff_type == 2:
        referral["booking_contact"] = {"phone": "+972 2 555 0100", "url": "https://example.org/book"}
    if handoff_type == 3:
        referral["required_actions"] = ["Request prior approval from the health fund"]
    return referral


# --- Mock modules (stand-ins for Persons 1-3 until their code is wired in) -----------
def mock_transcriber(encounter_id: str, audio_path: Any) -> dict[str, Any]:
    doc = valid_transcript()
    doc["encounter_id"] = encounter_id
    return doc


def mock_note_drafter(transcript: dict[str, Any]) -> dict[str, Any]:
    note = valid_note()
    note["encounter_id"] = transcript["encounter_id"]
    return note


def mock_referral_service(note: dict[str, Any], transcript: dict[str, Any], handoff_type: int = 1) -> dict[str, Any]:
    referral = valid_referral(handoff_type, doctor_approved=False)  # the orchestrator must overwrite this
    referral["encounter_id"] = note["encounter_id"]
    return referral
