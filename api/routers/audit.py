"""Read-only view of the audit log. The hash chain is built and checked on the server, never in the browser."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Query

from api.deps import Services, get_services
from api.routers.common import check_id

router = APIRouter()


@router.get("/visits/{encounter_id}/audit")
def visit_audit(encounter_id: str, limit: int = Query(500, ge=1, le=1000),
                services: Services = Depends(get_services)) -> dict[str, Any]:
    check_id(encounter_id)
    events = services.audit.events(encounter_id, limit=limit)  # ids, codes and hashes only; never patient text
    return {"events": [{**asdict(e), "source_ids": list(e.source_ids)} for e in events]}


@router.get("/audit/verify")
def verify_chain(services: Services = Depends(get_services)) -> dict[str, Any]:
    return asdict(services.audit.verify_chain())
