"""Start a visit (with consent) and read it back. Demo audio is chosen by id; uploads are not part of this API yet."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from api.deps import Services, get_services
from api.errors import ApiError, step_rejected
from api.routers.common import read_encounter
from api.schemas import StartVisit
from api.store import StoreFull, view
from core.orchestrator import AUDIO_SUFFIXES

router = APIRouter()


def _demo_audio(services: Services) -> dict[str, str]:
    """id -> file name, for files directly inside the audio root. The client never sends a path."""
    root = services.audio_root
    if not root.is_dir():
        return {}
    found: dict[str, str] = {}
    for p in sorted(root.iterdir()):
        if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES:
            found.setdefault(p.stem, p.name)
    return found


@router.get("/demo-audio")
def list_demo_audio(services: Services = Depends(get_services)) -> list[dict[str, str]]:
    return [{"id": stem, "name": name} for stem, name in _demo_audio(services).items()]


@router.post("/visits", status_code=201)
def start_visit(body: StartVisit, services: Services = Depends(get_services)) -> dict[str, Any]:
    try:
        services.store.ensure_room()
    except StoreFull:
        raise ApiError(503, "too_many_encounters") from None
    audio_ref = _demo_audio(services).get(body.audio_id)
    if audio_ref is None:
        raise ApiError(400, "step_rejected", ("invalid_audio_ref",))
    result = services.orchestrator.start(services.store.new_id(), audio_ref,
                                         consent=body.consent, recorded_by=body.recorded_by)
    if not result.ok:
        raise step_rejected(result.reasons)
    try:
        services.store.put(result.encounter)
    except StoreFull:
        raise ApiError(503, "too_many_encounters") from None
    return {"ok": True, "encounter": view(result.encounter)}


@router.get("/visits/{encounter_id}")
def get_visit(encounter_id: str, services: Services = Depends(get_services)) -> dict[str, Any]:
    return read_encounter(services, encounter_id)
