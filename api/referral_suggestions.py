"""Suggestions for the referral screen, read from the plan of the visit's approved note.

    GET /api/visits/{visit_id}/referral/suggestions

For every doctor statement of the plan: the statement, the words of the transcript it cites, up to 5 candidates (services_guide.referral_agent), and the
services that say the opposite of it (negation, contrast), which carry no code and can not be chosen. Nothing is
selected, stored or logged here (no read route writes to the audit log): a referral is only made by
POST /referral with the doctor's code and Form 17 answer.

Without the price-list file the candidates come from the 12 curated services only.
"""
from __future__ import annotations

import copy
from typing import Any, Callable

from fastapi import APIRouter, Depends

from api.visits import VisitError
from services_guide import referral_agent

MAX_CANDIDATES = 5
CURATED_NAMES = "team_manual"


def _names(entry: dict[str, Any]) -> dict[str, str]:
    name = entry["name"]
    return {"name_ar": name["ar"], "name_en": name["en"], "name_he": name["he"],
            "name_ar_source": entry.get("name_ar_source", CURATED_NAMES)}


def _candidate(entry: dict[str, Any]) -> dict[str, Any]:
    return {"id": entry["service_id"], "code": entry["code"], **_names(entry), "score": entry["score"],
            "matched_term": entry["matched_term"]}  # the word that matched; empty: similar meaning only


def plan_suggestions(note: dict[str, Any], transcript: dict[str, Any] | None = None) -> dict[str, Any]:
    statements = {s["id"]: s for section in note["sections"] if section["name"] == "plan"
                  for s in section["statements"]}
    spoken = {s["id"]: s["text"] for s in (transcript or {}).get("segments", [])}
    found = referral_agent.suggest_referrals(note)
    return {"items": [{
        "statement_id": item["statement_id"],
        "text": statements[item["statement_id"]]["text"],  # as approved, in the note's language
        "said": [spoken[i] for i in statements[item["statement_id"]].get("source_ids", []) if i in spoken],
        "candidates": [_candidate(e) for e in item["suggestions"] if e["code"]][:MAX_CANDIDATES],
        "needs_review": [{"id": e["service_id"], **_names(e), "reason_code": e["reason_code"]}
                         for e in item["needs_review"]],
    } for item in found["items"]]}


def create_router(doctor: Callable[..., dict], services: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/visits/{visit_id}/referral/suggestions")
    def suggestions(visit_id: str, doc: dict = Depends(doctor)) -> dict[str, Any]:
        rt = services().visits.get(doc, visit_id)  # another doctor's visit: 404, as on every visit route
        with rt.lock:
            note, transcript = copy.deepcopy((rt.enc.note, rt.enc.transcript)) if rt.enc is not None else (None, None)
        if not note or note.get("status") != "approved":
            raise VisitError("note_not_approved", 409)
        return plan_suggestions(note, transcript)

    return router
