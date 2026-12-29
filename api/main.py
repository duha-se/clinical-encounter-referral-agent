"""FastAPI app factory.

Run (local only):  ``python -m api``   or   ``uvicorn api.main:create_app --factory --host 127.0.0.1 --port 8000``
Set ``RAFIQ_DEMO=1`` for the synthetic modules, ``RAFIQ_API_TOKEN`` for the optional shared secret,
``RAFIQ_API_ORIGINS`` (comma separated) to change the allowed browser origins.
"""
from __future__ import annotations

import os
from typing import Sequence

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.deps import Services, allowed_origins, build_services, get_services
from api.errors import ApiError
from api.routers import audit, note, referral, transcript, visits
from api.security import require_token
from api.store import UnknownEncounter
from core.audit_log import AuditInputError, AuditLogError


def create_app(services: Services | None = None, origins: Sequence[str] | None = None) -> FastAPI:
    expose_docs = os.environ.get("RAFIQ_API_DOCS") == "1"
    app = FastAPI(title="Rafiq API", version="0.1.0", docs_url="/docs" if expose_docs else None,
                  redoc_url=None, openapi_url="/openapi.json" if expose_docs else None)
    app.state.services = services or build_services()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(origins) if origins is not None else allowed_origins(),
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Rafiq-Token"],
        allow_credentials=False,
        max_age=600,
    )

    def error(status: int, code: str, reasons: Sequence[str] = ()) -> JSONResponse:
        return JSONResponse({"error": code, "reasons": list(reasons)}, status_code=status)

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return error(exc.status, exc.error, exc.reasons)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Field names and rule types only. FastAPI's default echoes the submitted value, which may be patient text.
        fields = [".".join(str(p) for p in e["loc"] if p != "body") + ":" + str(e["type"]) for e in exc.errors()]
        return error(422, "invalid_request", fields)

    @app.exception_handler(UnknownEncounter)
    async def _unknown(_: Request, __: UnknownEncounter) -> JSONResponse:
        return error(404, "unknown_encounter")

    @app.exception_handler(AuditLogError)
    async def _audit_down(_: Request, __: AuditLogError) -> JSONResponse:
        return error(503, "audit_unavailable")  # the orchestrator fails closed: nothing changed

    @app.exception_handler(AuditInputError)
    async def _audit_input(_: Request, __: AuditInputError) -> JSONResponse:
        return error(400, "invalid_request")

    @app.get("/api/health")
    def health(svc: Services = Depends(get_services)) -> dict[str, bool]:
        return {"ok": True, "demo": svc.demo, "token_required": bool(svc.token)}

    api = APIRouter(prefix="/api", dependencies=[Depends(require_token)])
    for module in (visits, transcript, note, referral, audit):
        api.include_router(module.router)
    app.include_router(api)
    return app
