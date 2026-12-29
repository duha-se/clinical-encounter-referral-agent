"""Referral Agent (Person 3): suggestions from an approved note, then doctor selection.

Independent module. It is deliberately NOT named ``referral.py``: as soon as
``services_guide/referral.py`` exists, ``core/wiring.py`` loads it and the
orchestrator calls ``build_referral(note, transcript)`` with no doctor
selection, and the output must follow ``referral.schema.json`` v1.0 (which
requires the postponed ``needs_form17``/``copay`` and cannot hold a code's
authority or verification status). The team integrates this module only after
the referral contract (v1.1) is agreed. See services_guide/README.md.

Workflow (the doctor decides; this module never approves anything):

1. ``load_note(path)``: read the doctor-approved note from a JSON file.
2. ``suggest_referrals(note)``: for every ``doctor_statement`` in the approved
   ``plan``, the services the doctor explicitly wrote, found with the existing
   ``match_plan()`` (no diagnosis, nothing inferred from symptoms).
3. ``select_referral(note, statement_id, service_id)``: the doctor picks one
   suggested service of one statement. The suggestions are recomputed from
   the note, so a service that was never suggested for that statement is
   refused, and the codes come from the catalog only.
4. ``manual_search(query)`` / ``select_manual(query, service_id)``: the same
   catalog and search engine, for services the doctor looks up by name.

A selection is ``confirmed: False``. Final confirmation needs a recorded doctor
identity and approval event, which belong to the orchestrator; this module does
not invent them.

Outputs carry ``statement_id`` but never the statement text (agreed for v1.1):
the note already holds it, and patient text should not be copied around.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.validate_schemas import validate
from services_guide import moh_index, plan_search
from services_guide.search_tool import (
    Catalog,
    NoteNotApprovedError,
    default_catalog,
    match_plan,
    search_services,
    select_service,
)

OUTPUT_VERSION = "p3-independent-0.1"   # independent output, not referral.schema.json
MAX_NOTE_BYTES = 1_000_000

ALLOWED_AUTHORITIES = frozenset({"MOH", "CLALIT", "HOSPITAL"})
ALLOWED_STATUSES = frozenset({"verified", "illustrative", "unverified"})
_CODE_FIELDS = ("authority", "code", "verification_status", "source_name", "source_url", "verified_on")

__all__ = [
    "InvalidNoteError", "NoteNotApprovedError", "SelectionError",
    "load_note", "suggest_referrals", "select_referral", "manual_search", "select_manual",
]


class InvalidNoteError(ValueError):
    """The note is missing, malformed, or not a valid note.

    ``issues`` holds JSON pointers and messages only, never note text (it may
    contain patient data).
    """

    def __init__(self, message: str, issues: tuple[str, ...] = ()):
        super().__init__(message)
        self.issues = issues


class SelectionError(ValueError):
    """The doctor's selection does not match a suggestion that can be selected."""


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------
def load_note(path: str | Path) -> dict[str, Any]:
    """Read a note from a UTF-8 JSON file. Approval is checked by suggest_referrals().

    Errors are raised *outside* the ``except`` blocks on purpose: a decoding
    error keeps the whole file content (``JSONDecodeError.doc``,
    ``UnicodeDecodeError.object``), and raising inside ``except`` would attach
    it to our exception as ``__context__``. Only positions are reported.
    """
    problem = None
    try:
        data = Path(path).read_bytes()
    except OSError:
        problem = "the note file cannot be read"
    if problem:
        raise InvalidNoteError(problem)
    if len(data) > MAX_NOTE_BYTES:
        raise InvalidNoteError("the note file is too large")
    try:
        note = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError as exc:
        problem = f"the note file is not valid UTF-8 (byte {exc.start})"
    except json.JSONDecodeError as exc:
        problem = f"the note file is not valid JSON (line {exc.lineno}, column {exc.colno})"
    if problem:
        raise InvalidNoteError(problem)
    if not isinstance(note, dict):
        raise InvalidNoteError("the note must be a JSON object")
    return note


def _check_note(note: Any) -> list[dict[str, Any]]:
    """Validate an approved note; return its plan sections (possibly none).

    A note without a plan section is valid (P2 omits empty sections). It gives
    ``no_explicit_services``, like a plan without doctor statements.
    """
    if not isinstance(note, dict):
        raise InvalidNoteError("the note must be a JSON object")
    issues = validate("note", note)  # the shared note schema + semantic rules (unique statement ids)
    if issues:
        raise InvalidNoteError("the note does not follow note.schema.json",
                               tuple(str(issue) for issue in issues))
    # Stricter than the shared validator: JSON Schema's "integer" accepts 11.0.
    if any(type(statement["id"]) is not int for section in note["sections"] for statement in section["statements"]):
        raise InvalidNoteError("statement ids must be integers", ("/sections: statement id is not an integer",))
    if note["status"] != "approved":
        raise NoteNotApprovedError("referral suggestions need a note approved by the doctor")
    return [section for section in note["sections"] if section["name"] == "plan"]


# --------------------------------------------------------------------------
# Suggestions
# --------------------------------------------------------------------------
def _item_status(suggestions: list, review: list) -> str:
    if review:
        return "needs_review"
    return "found" if suggestions else "not_found"


def _plan_index() -> Any:
    """The price-list index, waiting for its vectors when they are cached, so two calls give the same answer."""
    index = moh_index.default_index()
    if index is not None and index.cached():
        index.warm(wait=True)
    return index


def _terms_of(catalog: Catalog, suggestions: list[dict[str, Any]]) -> tuple[str, ...]:
    """Every name and keyword of the curated services already matched for a statement."""
    matched = {s["service_id"] for s in suggestions}
    return tuple(t.phrase.text for s in catalog.services if s.service_id in matched for t in s.terms)


def suggest_referrals(note: dict[str, Any], catalog: Catalog | None = None) -> dict[str, Any]:
    """Suggestions for every doctor statement in the approved plan (nothing is selected).

    Exact matches of the curated services come first; then up to five candidates
    from the MoH price list (``plan_search``), when the list is on this machine.
    """
    plans = _check_note(note)
    catalog = catalog or default_catalog()
    result = match_plan(note, catalog)
    index = _plan_index()

    items = []
    for section in plans:
        for statement in section["statements"]:
            if statement["kind"] != "doctor_statement":
                continue  # AI suggestions and patient statements are never a basis for a referral
            sid = statement["id"]
            suggestions = [
                {
                    "service_id": m["service_id"],
                    "name": dict(m["name"]),
                    "category": m["category"],
                    # Shown to help the doctor choose; a code becomes part of a selection only
                    # through select_referral(), which reads it again from the catalog.
                    "suggested_codes": [{k: c[k] for k in _CODE_FIELDS} for c in m["codes"]],
                    "score": m["score"],
                    "matched_term": m["matched_term"],
                    "matched_lang": m["matched_lang"],
                    "reason": m["reason"],
                    "candidate": False,
                    **_flat_fields(m),
                }
                for m in result["matches"] if sid in m["statement_ids"]
            ]
            review = [{k: v for k, v in e.items() if k != "statement_id"}
                      for e in result["excluded"] if e["statement_id"] == sid]
            if index is not None:
                skip = frozenset(s["service_id"] for s in suggestions) | frozenset(r["service_id"] for r in review)
                found, conflicts = plan_search.candidates_for(
                    statement["text"], catalog, index, skip, _terms_of(catalog, suggestions))
                # The curated reading of a statement under review stands; do not pile price-list reviews on it.
                review += [] if review else conflicts
                suggestions += found[:max(0, plan_search.load_config()["max_candidates"] - len(suggestions))]
            items.append({
                "statement_id": sid,   # the note holds the text; it is not duplicated (agreed v1.1)
                "status": _item_status(suggestions, review),
                "suggestions": suggestions,
                "needs_review": review,
            })

    if not items:
        status = "no_explicit_services"
    else:
        statuses = {item["status"] for item in items}
        status = next(s for s in ("needs_review", "found", "not_found") if s in statuses)
    return {
        "output_type": "referral_suggestions",
        "output_version": OUTPUT_VERSION,
        "encounter_id": note["encounter_id"],
        "status": status,
        "items": items,
    }


def _flat_fields(match: dict[str, Any]) -> dict[str, Any]:
    code = next((c["code"] for c in match["codes"] if c["authority"] == "MOH"), "")
    return {"code": code, "name_ar": match["name"]["ar"], "name_en": match["name"]["en"],
            "name_he": match["name"]["he"], "name_ar_source": "team_manual"}


# --------------------------------------------------------------------------
# Doctor selection
# --------------------------------------------------------------------------
def _checked_codes(codes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Defense in depth: codes must be well-formed and honestly labelled."""
    if not codes:
        raise SelectionError("the selected service has no code in the catalog")
    checked = []
    for code in codes:
        if code.get("authority") not in ALLOWED_AUTHORITIES:
            raise SelectionError("a catalog code has an unknown authority")
        status = code.get("verification_status")
        if status not in ALLOWED_STATUSES:
            raise SelectionError("a catalog code has an unknown verification status")
        if status == "verified" and not (code.get("source_url") and code.get("verified_on")):
            raise SelectionError("a 'verified' code lacks its source URL or verification date")
        if status != "verified" and code.get("verified_on") is not None:
            raise SelectionError("an unverified code carries a verification date")
        checked.append({k: code.get(k) for k in _CODE_FIELDS})
    return checked


def _selection(origin: str, service_id: str, catalog: Catalog, **link: Any) -> dict[str, Any]:
    chosen = select_service(service_id, catalog)  # the catalog is the only source of codes
    return {
        "output_type": "doctor_selection",
        "output_version": OUTPUT_VERSION,
        "origin": origin,
        **link,
        "service": {"service_id": chosen["service_id"], "name": dict(chosen["name"]),
                    "category": chosen["category"]},
        "codes": _checked_codes(chosen["codes"]),
        "selection_status": "selected_pending_confirmation",
        "confirmed": False,
    }


def _require_service_id(service_id: Any) -> None:
    if not isinstance(service_id, str) or not service_id:
        raise SelectionError("an explicit service_id is required")


def select_referral(note: dict[str, Any], statement_id: int, service_id: str,
                    catalog: Catalog | None = None) -> dict[str, Any]:
    """The doctor picks ``service_id`` among the suggestions of plan statement ``statement_id``."""
    _require_service_id(service_id)
    if type(statement_id) is not int:  # bool and float (even 11.0) are refused
        raise SelectionError("an explicit integer statement_id is required")
    catalog = catalog or default_catalog()
    suggestions = suggest_referrals(note, catalog)  # recomputed from the note, not taken from the caller

    item = next((i for i in suggestions["items"] if i["statement_id"] == statement_id), None)
    if item is None:
        raise SelectionError("the statement is not a doctor statement of the approved plan")
    if any(r["service_id"] == service_id for r in item["needs_review"]):
        raise SelectionError("this service needs the doctor's review and cannot be selected from the plan")
    if not any(s["service_id"] == service_id for s in item["suggestions"]):
        raise SelectionError("the service was not suggested for this statement")
    return _selection("plan", service_id, catalog, encounter_id=suggestions["encounter_id"],
                      statement_id=statement_id)


# --------------------------------------------------------------------------
# Manual search (same catalog, same engine)
# --------------------------------------------------------------------------
def manual_search(query: str, catalog: Catalog | None = None) -> dict[str, Any]:
    """Search by Arabic, Hebrew or English name/keyword (see search_tool.search_services)."""
    return search_services(query, catalog or default_catalog())


def select_manual(query: str, service_id: str, catalog: Catalog | None = None) -> dict[str, Any]:
    """The doctor picks ``service_id`` from the results of manual search ``query``.

    Exact matches and partial-typing candidates can be selected; services
    under ``excluded`` (conflicting details) cannot.
    """
    _require_service_id(service_id)
    catalog = catalog or default_catalog()
    result = search_services(query, catalog)
    if any(e["service_id"] == service_id for e in result["excluded"]):
        raise SelectionError("this service needs the doctor's review and cannot be selected for this query")
    offered = {entry["service_id"] for entry in result["matches"] + result["candidates"]}
    if service_id not in offered:
        raise SelectionError("the service is not among the results of this search")
    return _selection("manual_search", service_id, catalog, encounter_id=None, statement_id=None)
