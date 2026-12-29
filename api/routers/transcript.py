from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path

from api.deps import Services, get_services
from api.routers.common import read_encounter, run_step
from api.schemas import SegmentCorrection

router = APIRouter()
SegmentId = Path(ge=0, le=100_000)


@router.get("/visits/{encounter_id}/transcript")
def get_transcript(encounter_id: str, services: Services = Depends(get_services)) -> dict[str, Any]:
    return {"transcript": read_encounter(services, encounter_id)["transcript"]}


@router.patch("/visits/{encounter_id}/segments/{segment_id}")
def correct_segment(encounter_id: str, body: SegmentCorrection, segment_id: int = SegmentId,
                    services: Services = Depends(get_services)) -> dict[str, Any]:
    """Orchestrator.correct_segment. A draft note that exists becomes stale and is discarded (note_invalidated)."""
    return run_step(services, encounter_id,
                    lambda enc: services.orchestrator.correct_segment(enc, segment_id, body.text, body.decided_by))
