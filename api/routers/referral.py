from __future__ import annotations

import copy
from typing import Any

import re

from fastapi import APIRouter, Depends, Path, Query

from api.deps import Services, get_services
from api.errors import ApiError
from api.routers.common import check_id, run_step
from api.schemas import Complete, ReferralCreate
from api.store import UnknownEncounter
from core.orchestrator import State
from services_guide.referral_agent import manual_search, suggest_referrals
from services_guide.search_tool import default_catalog, select_service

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


_CODE_RE = re.compile(r"[A-Za-z0-9._-]{2,32}")


def _by_code(query: str) -> list[dict[str, Any]]:
    """Services whose catalog code equals the query exactly (case-insensitive).

    ``manual_search`` matches names and keywords only, so a doctor who types a code ("73721") would find nothing.
    This is a read-only lookup in the same catalog; it never creates a service.
    """
    q = query.strip().casefold()
    if not _CODE_RE.fullmatch(query.strip()):
        return []
    found = []
    for service in default_catalog().services:
        if any(str(code["code"]).casefold() == q for code in service.codes):
            found.append({**service.public(), "score": 1.0, "match_type": "code", "matched_field": "code",
                          "matched_term": query.strip()})
    return found


@router.get("/services/search")
def search_services(q: str = Query(min_length=2, max_length=80),
                    _: Services = Depends(get_services)) -> dict[str, Any]:
    """Names and keywords in Arabic, Hebrew or English (partial typing gives candidates), or an exact code."""
    try:
        result = manual_search(q)
    except ValueError:
        raise ApiError(400, "invalid_query") from None
    known = {m["service_id"] for m in result["matches"]}
    extra = [m for m in _by_code(q) if m["service_id"] not in known]
    if extra:
        result = {**result, "status": "found" if result["status"] == "not_found" else result["status"],
                  "matches": result["matches"] + extra}
    return result


@router.get("/services/{service_id}")
def service_details(service_id: str = Path(pattern=r"^[A-Za-z0-9_-]{1,32}$"),
                    _: Services = Depends(get_services)) -> dict[str, Any]:
    """The catalog entry with its codes, for a service the doctor picked (``select_service``). Read-only."""
    try:
        return select_service(service_id)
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
