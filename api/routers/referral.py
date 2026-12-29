from __future__ import annotations

import copy
from typing import Any

from fastapi import APIRouter, Depends, Query

from api.deps import Services, get_services
from api.errors import ApiError
from api.routers.common import check_id, run_step
from api.schemas import Complete, ReferralCreate
from api.store import UnknownEncounter
from core.orchestrator import State
from services_guide.referral_agent import manual_search, suggest_referrals

router = APIRouter()


@router.get("/visits/{encounter_id}/referral/suggestions")
def referral_suggestions(encounter_id: str, services: Services = Depends(get_services)) -> dict[str, Any]:
    """Read-only suggestions from the doctor's approved plan. Nothing is selected and nothing is audited."""
    check_id(encounter_id)
    try:
        with services.store.locked(encounter_id) as enc:
            if enc.state is not State.NOTE_APPROVED:
                raise ApiError(409, "step_rejected", (f"invalid_state:{enc.state.value}",))
            note = copy.deepcopy(enc.note)
    except UnknownEncounter:
        raise ApiError(404, "unknown_encounter") from None
    try:
        return suggest_referrals(note)
    except ValueError:  # InvalidNoteError, NoteNotApprovedError: codes only, never the note
        raise ApiError(422, "suggestions_unavailable") from None


@router.get("/services/search")
def search_services(q: str = Query(min_length=1, max_length=80),
                    _: Services = Depends(get_services)) -> dict[str, Any]:
    try:
        return manual_search(q)
    except ValueError:
        raise ApiError(400, "invalid_query") from None


@router.post("/visits/{encounter_id}/referral")
def create_referral(encounter_id: str, body: ReferralCreate,
                    services: Services = Depends(get_services)) -> dict[str, Any]:
    """Orchestrator.refer: needs an approved note; the module re-checks service_id; ``doctor_approved`` is set there."""
    return run_step(services, encounter_id,
                    lambda enc: services.orchestrator.refer(enc, body.decided_by, service_id=body.service_id,
                                                            needs_form17=body.needs_form17))


@router.post("/visits/{encounter_id}/complete")
def complete_without_referral(encounter_id: str, body: Complete,
                              services: Services = Depends(get_services)) -> dict[str, Any]:
    return run_step(services, encounter_id,
                    lambda enc: services.orchestrator.complete_without_referral(enc, body.decided_by))
