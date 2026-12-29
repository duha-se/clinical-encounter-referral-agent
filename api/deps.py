"""Builds the services once, the same way ``app.py`` does, and gives routers access to them."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from fastapi import Request

from api.store import EncounterStore
from core.audit_log import AuditLog
from core.orchestrator import Orchestrator, OrchestratorConfig
from core.wiring import load_modules

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")


@dataclass
class Services:
    orchestrator: Orchestrator
    audit: AuditLog
    store: EncounterStore
    audio_root: Path
    token: str | None = None  # optional shared secret (RAFIQ_API_TOKEN); it is not a login
    demo: bool = False


def build_services(env: Mapping[str, str] | None = None) -> Services:
    """Paths and the token come from environment variables; there are no secrets in code."""
    env = os.environ if env is None else env
    audit = AuditLog()  # honours RAFIQ_AUDIT_DB, defaults to data/audit.db
    modules = load_modules()  # honours RAFIQ_DEMO=1
    audio_root = Path(env.get("RAFIQ_AUDIO_ROOT") or ROOT / "data" / "sample_audio")
    orchestrator = Orchestrator(
        transcriber=modules.transcriber,
        note_drafter=modules.note_drafter,
        referral_service=modules.referral_service,
        audit=audit,
        config=OrchestratorConfig(audio_root=audio_root),
    )
    return Services(orchestrator, audit, EncounterStore(), audio_root,
                    token=(env.get("RAFIQ_API_TOKEN") or None), demo=env.get("RAFIQ_DEMO") == "1")


def allowed_origins(env: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    raw = env.get("RAFIQ_API_ORIGINS")
    return [o.strip() for o in raw.split(",") if o.strip()] if raw else list(DEFAULT_ORIGINS)


def get_services(request: Request) -> Services:
    return request.app.state.services
