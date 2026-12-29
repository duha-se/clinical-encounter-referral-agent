"""Shared helper: run one orchestrator step on a stored encounter, under its lock."""
from __future__ import annotations

from typing import Any, Callable

from api.deps import Services
from api.errors import ApiError, step_rejected
from api.store import UnknownEncounter, view
from core.audit_log import ENCOUNTER_ID_RE
from core.orchestrator import Encounter, StepResult


def check_id(encounter_id: str) -> str:
    if not ENCOUNTER_ID_RE.fullmatch(encounter_id):
        raise ApiError(404, "unknown_encounter")
    return encounter_id


def run_step(services: Services, encounter_id: str, step: Callable[[Encounter], StepResult]) -> dict[str, Any]:
    """The orchestrator decides. A refused step becomes an error; the stored encounter is left as the orchestrator left it."""
    check_id(encounter_id)
    try:
        with services.store.locked(encounter_id) as enc:
            had_note = enc.note is not None
            result = step(enc)
            if not result.ok:
                raise step_rejected(result.reasons)
            return {"ok": True, "note_invalidated": had_note and enc.note is None, "encounter": view(enc)}
    except UnknownEncounter:
        raise ApiError(404, "unknown_encounter") from None


def read_encounter(services: Services, encounter_id: str) -> dict[str, Any]:
    check_id(encounter_id)
    try:
        with services.store.locked(encounter_id) as enc:
            return view(enc)
    except UnknownEncounter:
        raise ApiError(404, "unknown_encounter") from None


