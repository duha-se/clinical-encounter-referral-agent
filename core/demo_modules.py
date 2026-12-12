"""Synthetic stand-ins for the Person 1-3 modules, for local demos only.

All data is invented. Enable with ``RAFIQ_DEMO=1``; never use with real patients.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def demo_transcribe(encounter_id: str, audio_path: Path) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "encounter_id": encounter_id,
        "segments": [
            {"id": 0, "start": 0.0, "end": 3.2, "text": "صباح الخير، شو الشكوى اليوم؟", "lang": "ar", "corrected": False, "speaker": "doctor"},
            {"id": 1, "start": 3.4, "end": 9.0, "text": "عندي وجع بالركبة من أسبوعين", "lang": "ar", "corrected": False, "speaker": "patient", "confidence": 0.42},
            {"id": 2, "start": 9.2, "end": 14.5, "text": "بنحتاج صورة MRI وتحويلة لأخصائي عظام", "lang": "ar", "corrected": False, "speaker": "doctor"},
        ],
    }


def demo_draft_note(transcript: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "encounter_id": transcript["encounter_id"],
        "language": "he",
        "status": "draft",
        "sections": [
            {"name": "chief_complaint", "statements": [
                {"id": 1, "text": "כאב בברך כשבועיים", "kind": "patient_statement", "source_ids": [1]}]},
            {"name": "assessment", "statements": [
                {"id": 2, "text": "Possible meniscal injury", "kind": "suggestion", "source_ids": []}]},
            {"name": "plan", "statements": [
                {"id": 3, "text": "MRI של הברך והפניה לאורתופד", "kind": "doctor_statement", "source_ids": [2]}]},
        ],
    }


def demo_build_referral(note: dict[str, Any], transcript: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "encounter_id": note["encounter_id"],
        "doctor_approved": False,  # the orchestrator sets the real value
        "service": {
            "service_id": "svc_mri_knee",
            "code": "MRI-0042",
            "name": {"ar": "تصوير رنين مغناطيسي للركبة", "en": "Knee MRI", "he": "MRI ברך"},
        },
        "needs_form17": False,
        "copay": {"amount": 25.0, "currency": "ILS", "exempt": False},
        "handoff_type": 1,
        "patient_instructions_ar": "احجز الموعد بنفسك وأحضر التحويلة.",
    }
