from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path

from api.deps import Services, get_services
from api.routers.common import run_step
from api.schemas import NoteDecision, StatementEdit, SuggestionReview

router = APIRouter()
StatementId = Path(ge=0, le=100_000)


@router.post("/visits/{encounter_id}/note/draft")
def draft_note(encounter_id: str, services: Services = Depends(get_services)) -> dict[str, Any]:
    return run_step(services, encounter_id, services.orchestrator.draft_note)


@router.patch("/visits/{encounter_id}/note/statements/{statement_id}")
def edit_statement(encounter_id: str, body: StatementEdit, statement_id: int = StatementId,
                   services: Services = Depends(get_services)) -> dict[str, Any]:
    return run_step(services, encounter_id,
                    lambda enc: services.orchestrator.edit_statement(enc, statement_id, body.text, body.decided_by))


@router.post("/visits/{encounter_id}/note/statements/{statement_id}/review")
def review_suggestion(encounter_id: str, body: SuggestionReview, statement_id: int = StatementId,
                      services: Services = Depends(get_services)) -> dict[str, Any]:
    return run_step(services, encounter_id,
                    lambda enc: services.orchestrator.review_suggestion(enc, statement_id, body.decision, body.decided_by))


@router.post("/visits/{encounter_id}/note/decision")
def decide_note(encounter_id: str, body: NoteDecision, services: Services = Depends(get_services)) -> dict[str, Any]:
    """Approval is written by the orchestrator after the guardrails pass; the client only asks."""
    return run_step(services, encounter_id,
                    lambda enc: services.orchestrator.decide_note(enc, body.decision, body.decided_by))
