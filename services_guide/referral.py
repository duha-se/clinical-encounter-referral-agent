"""Team entry point of the Services Guide: ``build_referral(note, transcript, ...)``.

This is the adapter that ``core/wiring.py`` loads. It turns the doctor's choice
of one catalog service into a ``referral.schema.json`` (v1.2) document.

What it decides, and what it never invents
------------------------------------------
* **The service** comes from the catalog only (``suggest_referrals``, or the
  catalog itself for a manual pick). A name, a code, a verification status are
  copied from ``services.db``; nothing is written by hand here.
* **Form 17** is the doctor's answer (``needs_form17``). There is no default:
  without a real ``bool`` the function refuses.
* **Everything this module cannot know** is stated as unknown, never guessed:
  the location is ``"عند السكرتيرة"`` (ask the secretary) with no languages, the
  co-payment amount and exemption are ``null``, support is empty, and the
  patient card sends the patient to the secretary for booking, price and
  confirmation. There is no phone number, URL, amount or address anywhere.
* **doctor_approved** is always ``False`` here. The orchestrator sets the real
  value (``refer()`` runs only for a doctor-approved note).

Choosing the service
--------------------
* ``service_id`` given: it must be a service suggested for the plan, or any
  catalog service (a manual pick the doctor made). A service that the plan
  flags as ``needs_review`` (negated, or a conflicting detail) is refused even
  when picked by id, so a conflict cannot be bypassed by an identifier.
* ``service_id`` not given: proceeds only when exactly one service was matched
  exactly (never a price-list candidate) and nothing in the plan needs review. Otherwise ``ServiceNotResolved`` says
  why, with a static reason code, and the doctor must choose.

Failures that the doctor should see in plain words are ``ReferralRefusal``
subclasses with a static ``reason`` (never text from the note or the caller).
Any other exception is a real fault.
"""
from __future__ import annotations

from typing import Any

from core.orchestrator import ModuleRefusal
from core.validate_schemas import validate
from services_guide import moh_catalog, referral_agent
from services_guide.referral_agent import select_referral, suggest_referrals
from services_guide.search_tool import default_catalog, select_service

__all__ = ["build_referral", "service_id_for_code", "ReferralRefusal", "ServiceNotResolved", "ReferralInputError",
           "ReferralBuildError", "SCHEMA_VERSION"]

SCHEMA_VERSION = "1.2"

# Fixed Arabic wording. The code decides every value; no model writes anything.
ASK_SECRETARY_AR = "عند السكرتيرة"
BRING_REFERRAL_AR = "التحويلة"
FORM17_ACTION_AR = "توجّه إلى السكرتيرة لإصدار טופס 17"
TARIFF_LABEL_AR = "تعرفات بين المؤسسات، مش دفع المريض"
MAX_NAME_LENGTH = 200  # referral.schema.json; a few price-list names are longer


class ReferralRefusal(ModuleRefusal):
    """The referral cannot be built, and the doctor should be told why.

    A ``core.orchestrator.ModuleRefusal``: the orchestrator reports ``reason`` (a static
    code) to the doctor instead of a generic module failure. The message is the code
    itself: no note text, query text or identifier ever appears in it.
    """


class ServiceNotResolved(ReferralRefusal):
    """No single service could be chosen from the approved plan."""

    CODES = ("not_found", "needs_review", "multiple", "no_explicit_services")

    def __init__(self, code: str):
        if code not in self.CODES:
            raise ValueError("unknown reason code")
        super().__init__("service_" + code)
        self.code = code


class ReferralInputError(ReferralRefusal):
    """The doctor's input is missing or invalid (not a note problem)."""

    CODES = ("form17_answer_required", "unknown_service")

    def __init__(self, code: str):
        if code not in self.CODES:
            raise ValueError("unknown reason code")
        super().__init__(code)
        self.code = code


class ReferralBuildError(ValueError):
    """The built document did not pass ``referral.schema.json`` (a fault, never returned)."""


# --------------------------------------------------------------------------
# Choosing the service
# --------------------------------------------------------------------------
def _suggested_ids(suggestions: dict[str, Any]) -> list[str]:
    """Distinct suggested service ids, in the order of the plan."""
    seen: list[str] = []
    for item in suggestions["items"]:
        for suggestion in item["suggestions"]:
            if suggestion["service_id"] not in seen:
                seen.append(suggestion["service_id"])
    return seen


def _review_ids(suggestions: dict[str, Any]) -> set[str]:
    return {entry["service_id"] for item in suggestions["items"] for entry in item["needs_review"]}


def _first_statement_for(suggestions: dict[str, Any], service_id: str) -> int:
    for item in suggestions["items"]:
        if any(s["service_id"] == service_id for s in item["suggestions"]):
            return item["statement_id"]
    raise LookupError("not suggested")  # unreachable: the caller checked first


def _choose(note: dict[str, Any], suggestions: dict[str, Any], service_id: Any) -> dict[str, Any]:
    """The pending selection (catalog-checked service and codes) for the doctor's choice."""
    suggested, review = _suggested_ids(suggestions), _review_ids(suggestions)

    if service_id is None:
        if suggestions["status"] == "no_explicit_services":
            raise ServiceNotResolved("no_explicit_services")
        if review:
            raise ServiceNotResolved("needs_review")  # a conflict is never skipped silently
        if not suggested:
            raise ServiceNotResolved("not_found")
        if len(suggested) > 1:
            raise ServiceNotResolved("multiple")
        if any(s["candidate"] for item in suggestions["items"] for s in item["suggestions"]):
            raise ServiceNotResolved("not_found")  # a price-list candidate is never chosen for the doctor
        service_id = suggested[0]

    if not isinstance(service_id, str) or not service_id:
        raise ReferralInputError("unknown_service")
    if service_id in suggested:
        # A plan selection: re-derived from the note, so it must really be suggested.
        return select_referral(note, _first_statement_for(suggestions, service_id), service_id)
    if service_id in review:
        raise ServiceNotResolved("needs_review")  # cannot be forced through by id
    try:
        select_service(service_id)  # a manual pick must exist in the catalog
        known = True
    except LookupError:
        known = False
    if not known:  # raised outside the except block, so no exception chain is attached
        raise ReferralInputError("unknown_service")
    return referral_agent._selection("manual_search", service_id, default_catalog(),
                                     encounter_id=None, statement_id=None)


# --------------------------------------------------------------------------
# Price-list checks and extras
# --------------------------------------------------------------------------
def _short(name: str) -> str:
    return name if len(name) <= MAX_NAME_LENGTH else name[:MAX_NAME_LENGTH - 1].rstrip() + "…"


def _known_code(code: str) -> bool:
    """The code is in the curated catalog or in the loaded price list."""
    table = moh_catalog.available_table()
    if table is not None and table.get(code) is not None:
        return True
    return any(c["code"] == code for s in default_catalog().services for c in s.codes)


def _listed(codes: list[dict[str, Any]]) -> "moh_catalog.MohService | None":
    """The price-list entry of the referral's MoH code, when the list is loaded and holds it."""
    code = next((c["code"] for c in codes if c["authority"] == "moh"), None)
    table = moh_catalog.available_table()
    return table.get(code) if table and code else None


def service_id_for_code(code: str) -> str | None:
    """The service a doctor means by a MoH code: a curated one under its own id and rules, otherwise the price list's.
    ``None`` for a code that is in neither."""
    for service in default_catalog().services:
        if any(c["authority"] == "MOH" and c["code"] == code for c in service.codes):
            return service.service_id
    table = moh_catalog.available_table()
    listed = table.get(code) if table else None
    return listed.service_id if listed else None


def referral_extras(referral: dict[str, Any]) -> dict[str, Any]:
    """What a screen shows next to a referral and ``referral.schema.json`` v1.2 cannot hold.

    API-only, derived each time from the price list; never stored in the referral
    (see docs/SCHEMA_PROPOSAL_RAG.md). The three tariffs are given only when the
    doctor answered that Form 17 is needed. No tariff is chosen and nothing is
    computed from them.
    """
    service = referral["service"]
    code = next((c["code"] for c in service["codes"] if c["authority"] == "moh"), None)
    table = moh_catalog.available_table()
    listed = table.get(code) if table and code else None
    from_list = service["service_id"].startswith(moh_catalog.SERVICE_ID_PREFIX)
    extras: dict[str, Any] = {
        "name_ar_source": (listed.name_ar_source if listed else moh_catalog.MACHINE_TRANSLATED)
        if from_list else "team_manual",
        "full_name": dict(listed.name) if from_list and listed else dict(service["name"]),
        "tariffs": None,
    }
    if referral.get("needs_form17") is True and listed is not None:
        extras["tariffs"] = {
            "label": TARIFF_LABEL_AR,
            "currency": "ILS",
            "effective_date": listed.effective_date,
            **{field: listed.prices[field] for field in moh_catalog.TARIFF_FIELDS},
        }
    return extras


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def build_referral(note: dict[str, Any], transcript: dict[str, Any] | None = None, *,
                   service_id: str | None = None, needs_form17: bool | None = None) -> dict[str, Any]:
    """Build a valid ``referral.schema.json`` v1.2 document for the doctor's choice.

    ``note`` must be the doctor-approved note (the orchestrator passes its own
    copy). ``transcript`` is part of the team contract and is not needed here.
    Raises ``ServiceNotResolved`` / ``ReferralInputError`` (see the module
    docstring); ``InvalidNoteError`` / ``NoteNotApprovedError`` for a bad note.
    """
    suggestions = suggest_referrals(note)
    selection = _choose(note, suggestions, service_id)
    if type(needs_form17) is not bool:  # None, 0/1 and "yes" are not the doctor's answer
        raise ReferralInputError("form17_answer_required")

    service = selection["service"]
    if not all(_known_code(code["code"]) for code in selection["codes"]):
        raise ReferralInputError("unknown_service")  # a code outside the loaded tables is never written
    codes = [{"authority": code["authority"].lower(), "code": code["code"],
              "verification_status": code["verification_status"]} for code in selection["codes"]]
    referral: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "encounter_id": note["encounter_id"],
        "doctor_approved": False,   # the orchestrator sets the real value
        "service": {
            "service_id": service["service_id"],
            "name": {lang: _short(service["name"][lang]) for lang in ("ar", "en", "he")},
            "codes": codes,
            "locations": [{"name": ASK_SECRETARY_AR, "languages": []}],
        },
        "needs_form17": needs_form17,
        "copay": {"amount": None, "currency": "ILS", "exempt": None},
        "support": [],
        "handoff_type": 3 if needs_form17 else 1,
        "next_step": "secretary" if needs_form17 else "referral_ready",
        "patient_card": {
            "where_to_book": ASK_SECRETARY_AR,
            "what_to_bring": [BRING_REFERRAL_AR],
            "how_much": ASK_SECRETARY_AR,
            "coverage_confirmed_by": ASK_SECRETARY_AR,
            "appointment_confirmed_by": ASK_SECRETARY_AR,
        },
    }
    if needs_form17:
        referral["required_actions"] = [FORM17_ACTION_AR]
    listed = _listed(codes)
    if service["service_id"].startswith(moh_catalog.SERVICE_ID_PREFIX):
        referral["service"]["name_ar_source"] = listed.name_ar_source if listed else moh_catalog.MACHINE_TRANSLATED
    else:
        referral["service"]["name_ar_source"] = "team_manual"
    if needs_form17 and listed is not None:  # rates between institutions, copied from the file; nothing is computed
        referral["tariffs"] = {field: listed.prices[field] for field in moh_catalog.TARIFF_FIELDS}

    issues = validate("referral", referral)
    if issues:  # never hand an invalid document to the orchestrator; paths only, no values
        raise ReferralBuildError("the referral does not follow referral.schema.json: "
                                 + ", ".join(sorted({str(issue.path) for issue in issues})))
    return referral
