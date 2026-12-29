"""Services Guide checks for the three agreed referral guardrail checkpoints.

Agreed with P4 (Option A): suggestions -> doctor selection (pending) ->
orchestrator confirmation. The checkpoints are:

1. ``check_suggestions(note, suggestions)``: before suggestions are displayed.
2. ``check_selection(selection, note)``: when the doctor selects a service.
3. ``check_before_confirmation(selection, note)``: before the orchestrator confirms.

Each function returns a sorted list of static reason codes; an empty list means
"no objection". They never raise: any unexpected input or error returns a
reason (fail closed). Reasons never contain note text, query text or ids.

What the checks do
------------------
Each check recomputes, from the supplied note and the trusted catalog, what
this module would output, and compares it with the object received (canonical
JSON, so ``11.0`` is not ``11`` and ``True`` is not ``1``). They **detect
alterations that make the output inconsistent with the supplied note and
catalog**: an invented, changed or relabelled code (e.g. MOH shown as CLALIT),
a code where none is allowed, a ``needs_review`` or unsuggested service, a
selection marked as confirmed, a non-integer ``statement_id``, or any other
field that differs from the recomputed result.

The catalog is always the trusted, read-only catalog loaded from
``services.db``; callers cannot supply their own (the ``_check_*`` functions
taking a catalog exist for tests only).

What the checks do NOT guarantee
--------------------------------
* **Authenticity / doctor identity:** a different but valid object passes, e.g.
  another service suggested for the same statement, the same service under
  another statement that also suggests it, or any catalog service presented
  as a manual-search selection. Nothing binds an object to the doctor's action.
* **The note is the approved one:** the note is supplied by the caller; an
  edited note with a matching selection passes.
* **Integrity after validation:** an object changed after a check returned
  ``[]`` is not seen by the check.

These belong to the orchestrator (see INTEGRATION_PROPOSAL.md, D1-D5): pass
its own stored, fingerprinted note; build selections itself from the doctor's
action; fingerprint the pending selection; and use a deep copy made after the
check.

These are plain functions on purpose. The checkpoint names and the
``Guardrail``/``Violation`` wrapping live in ``core/`` and are registered by P4
(``extra_guardrails=`` in ``app.py``), e.g.::

    [Violation("services_guide", reason) for reason in check_selection(selection, note)]
"""
from __future__ import annotations

import json
from typing import Any

from services_guide import referral_agent
from services_guide.referral_agent import (
    InvalidNoteError,
    NoteNotApprovedError,
    SelectionError,
    select_referral,
    suggest_referrals,
)
from services_guide.search_tool import Catalog, default_catalog, select_service

__all__ = ["check_suggestions", "check_selection", "check_before_confirmation"]

_CODE_FIELDS = ("authority", "code", "verification_status", "source_name", "source_url", "verified_on")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _trusted_catalog() -> Catalog:
    """The committed, read-only catalog (never one supplied by a caller)."""
    return default_catalog()


def _is_statement_id(value: Any) -> bool:
    """A real ``int``: ``bool`` (an int subclass) and ``float`` such as 11.0 are refused."""
    return type(value) is int and value >= 0


def _canonical(value: Any) -> str | None:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None


def _same(received: Any, expected: Any) -> bool:
    """Equal as JSON documents: types matter (11.0 != 11, True != 1)."""
    left = _canonical(received)
    return left is not None and left == _canonical(expected)


def _note_reason(exc: Exception) -> str:
    if isinstance(exc, NoteNotApprovedError):
        return "note_not_approved"
    if isinstance(exc, InvalidNoteError):
        return "note_invalid"
    return "check_failed"


def _catalog_codes(catalog: Catalog, service_id: Any) -> list[dict[str, Any]] | None:
    try:
        return [{k: c[k] for k in _CODE_FIELDS} for c in select_service(service_id, catalog)["codes"]]
    except (LookupError, TypeError):
        return None


# --------------------------------------------------------------------------
# Checkpoint 1: before displaying suggestions
# --------------------------------------------------------------------------
def check_suggestions(note: Any, suggestions: Any) -> list[str]:
    """Suggestions must equal what the supplied approved note and the trusted catalog give."""
    return _check_suggestions(note, suggestions, _trusted_catalog())


def _check_suggestions(note: Any, suggestions: Any, catalog: Catalog) -> list[str]:
    """Test-only entry point (catalog injection). Production code uses check_suggestions()."""
    if not isinstance(suggestions, dict) or suggestions.get("output_type") != "referral_suggestions":
        return ["not_referral_suggestions"]
    try:
        expected = suggest_referrals(note, catalog)
    except Exception as exc:  # fail closed, without echoing anything
        return [_note_reason(exc)]

    reasons: set[str] = set()
    try:
        if suggestions.get("encounter_id") != expected["encounter_id"]:
            reasons.add("encounter_mismatch")
        known_ids = {item["statement_id"] for item in expected["items"]}
        for item in suggestions.get("items") or []:
            statement_id = item.get("statement_id")
            if not _is_statement_id(statement_id):
                reasons.add("invalid_statement_id")
            elif statement_id not in known_ids:
                reasons.add("unknown_statement")
            if item.get("status") == "not_found" and item.get("suggestions"):
                reasons.add("code_in_not_found")
            for entry in item.get("needs_review") or []:
                if "codes" in entry or "suggested_codes" in entry or "code" in entry:
                    reasons.add("code_in_needs_review")
            for suggestion in item.get("suggestions") or []:
                if not _same(suggestion.get("suggested_codes"),
                             _catalog_codes(catalog, suggestion.get("service_id"))):
                    reasons.add("code_not_in_catalog")
        if not _same(suggestions, expected):
            reasons.add("suggestions_differ_from_catalog")
    except Exception:  # malformed structure
        reasons.add("malformed_suggestions")
    return sorted(reasons)


# --------------------------------------------------------------------------
# Checkpoints 2 and 3: doctor selection and final confirmation
# --------------------------------------------------------------------------
def check_selection(selection: Any, note: Any = None) -> list[str]:
    """A pending selection must equal what the agent would produce now.

    ``note`` is required for selections from the plan (``origin: "plan"``).
    Manual-search selections are checked against the trusted catalog only:
    the query is not stored, so any catalog service can appear as a manual
    selection (the orchestrator must record it as the doctor's action).
    """
    return _check_selection(selection, note, _trusted_catalog())


def check_before_confirmation(selection: Any, note: Any = None) -> list[str]:
    """Re-check the stored pending selection right before the orchestrator confirms it.

    The note and the trusted catalog are checked again at this moment, so a
    selection that is no longer consistent with them cannot pass. A
    ``needs_review`` service never passes from the plan. Changes made after
    this check returns are outside its reach.
    """
    return _check_selection(selection, note, _trusted_catalog())


def _check_selection(selection: Any, note: Any, catalog: Catalog) -> list[str]:
    """Test-only entry point (catalog injection). Production code uses check_selection()."""
    if not isinstance(selection, dict) or selection.get("output_type") != "doctor_selection":
        return ["not_a_selection"]
    reasons: set[str] = set()
    if (selection.get("confirmed") is not False
            or selection.get("selection_status") != "selected_pending_confirmation"
            or "confirmation" in selection):
        reasons.add("selection_not_pending")  # this module never confirms anything

    try:
        service_id = (selection.get("service") or {}).get("service_id")
        origin = selection.get("origin")
        if origin == "plan":
            if note is None:
                return sorted(reasons | {"note_required"})
            if not _is_statement_id(selection.get("statement_id")):
                return sorted(reasons | {"invalid_statement_id"})
            try:
                expected = select_referral(note, selection["statement_id"], service_id, catalog)
            except SelectionError:
                # not suggested for this statement, under needs_review, or missing ids
                return sorted(reasons | {"selection_not_allowed"})
        elif origin == "manual_search":
            if selection.get("statement_id") is not None or selection.get("encounter_id") is not None:
                reasons.add("manual_selection_linked_to_statement")
            if _catalog_codes(catalog, service_id) is None:
                return sorted(reasons | {"unknown_service"})
            expected = referral_agent._selection("manual_search", service_id, catalog,
                                                 encounter_id=None, statement_id=None)
        else:
            return sorted(reasons | {"unknown_origin"})
    except Exception as exc:
        return sorted(reasons | {_note_reason(exc)})

    if not _same(selection.get("codes"), expected["codes"]):
        reasons.add("code_not_in_catalog")
    if not _same(selection, expected):
        reasons.add("selection_differs_from_catalog")
    return sorted(reasons)
