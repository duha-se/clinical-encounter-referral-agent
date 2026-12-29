from __future__ import annotations

import copy
from typing import Any


from fastapi import APIRouter, Depends, Path, Query

from api.deps import Services, get_services
from api.errors import ApiError
from api.routers.common import check_id, run_step
from api.schemas import Complete, ReferralCreate
from api.store import UnknownEncounter
from core.orchestrator import State
from services_guide import rag_search
from services_guide.referral_agent import suggest_referrals
from services_guide.search_tool import select_service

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
def search_services(q: str = Query(min_length=2, max_length=80),
                    _: Services = Depends(get_services)) -> dict[str, Any]:
    """The 12 curated services and the MoH price list: words or meaning give candidates; a whole code matches."""
    try:
        return rag_search.search(q)
    except ValueError:
        raise ApiError(400, "invalid_query") from None


@router.get("/services/{service_id}")
def service_details(service_id: str = Path(pattern=r"^[A-Za-z0-9_-]{1,32}$"),
                    _: Services = Depends(get_services)) -> dict[str, Any]:
    """The catalog entry with its codes, for a service the doctor picked (``select_service``). Read-only."""
    try:
        entry = select_service(service_id)
        entry.setdefault("name_ar_source", rag_search.MANUAL_NAMES)
        return entry
    except LookupError:
        raise ApiError(404, "unknown_service") from None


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
