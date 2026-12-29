"""Service search for the referral screen: the curated services and the MoH price list (services_guide).

    GET /api/services/search?q=...          at least 2 characters; candidates only, nothing is chosen
    GET /api/services/{service_id}          one service

Both need the same signed-in doctor with clinical access as every other clinical route: api/main.py passes its own
`doctor` dependency to `create_router`. Tariffs (price_A/B/C) are sent only with `tariffs=true`, after the doctor
answered that Form 17 is needed; they are rates between institutions, not what a patient pays, and nothing is
computed from them.

Without the price-list CSV (or with a damaged one) only the 12 curated services are searched. The search text is
never logged.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from fastapi import APIRouter, Depends, Query

from api.visits import VisitError
from services_guide import moh_catalog, moh_index, rag_search, search_tool

log = logging.getLogger("rafiq.api")
CURATED_NAMES = "team_manual"
TARIFFS = ("price_A", "price_B", "price_C")
MIN_QUERY, MAX_QUERY = 2, 200


def load_index() -> None:
    """Read the price list and, if its vectors are already on disk, the model. Never stops the server."""
    try:
        if moh_catalog.default_table() is None:
            log.warning("price list not found (services_guide/data/): only the curated services are searched")
            return
        index = moh_index.default_index()
        if index.cached():
            index.warm()
        else:
            log.warning("no semantic index yet; build it with: python -m services_guide.moh_index")
    except moh_catalog.MohTableError as exc:  # its message names a line and a column, never a value of a patient
        log.warning("price list refused (%s): only the curated services are searched", exc)
    except Exception as exc:
        log.warning("price list could not be loaded (%s): only the curated services are searched", type(exc).__name__)


def _tariffs(code: str) -> dict[str, int | None]:
    """A tariff the file does not give stays null. No file, or a code it lacks: all three are null."""
    table = moh_catalog.available_table()
    listed = table.get(code) if table else None
    return {field: listed.prices[field] if listed else None for field in TARIFFS}


def _item(service_id: str, code: str, name: dict[str, str], source: str, tariffs: bool) -> dict[str, Any]:
    return {"id": service_id, "code": code, "name_ar": name["ar"], "name_en": name["en"], "name_he": name["he"],
            "name_ar_source": source, "curated": source == CURATED_NAMES,
            **(_tariffs(code) if tariffs else {})}


def create_router(doctor: Callable[..., dict]) -> APIRouter:
    router = APIRouter(prefix="/api/services", dependencies=[Depends(doctor)])

    def warm_in_background() -> None:
        threading.Thread(target=load_index, name="services-index", daemon=True).start()

    router.add_event_handler("startup", warm_in_background)

    @router.get("/search")
    def search(q: str = Query(min_length=MIN_QUERY, max_length=MAX_QUERY), tariffs: bool = False) -> dict[str, Any]:
        if len(q.strip()) < MIN_QUERY:
            raise VisitError("invalid_input", 422)
        found = rag_search.search(q.strip())
        results = [{**_item(e["service_id"], e["code"], e["name"], e["name_ar_source"], tariffs), "score": e["score"]}
                   for e in found["matches"] + found["candidates"]]
        results.sort(key=lambda r: not r["curated"])  # stable: the curated services first, each group by relevance
        return {"status": found["status"], "results": results,
                # said the opposite of what was typed (negation, contrast): shown without a code, not selectable
                "excluded": [{"id": e["service_id"], "name_ar": e["name"]["ar"], "name_en": e["name"]["en"],
                              "name_he": e["name"]["he"], "name_ar_source": e["name_ar_source"],
                              "reason_code": e["reason_code"]} for e in found["excluded"]]}

    @router.get("/{service_id}")
    def service(service_id: str, tariffs: bool = False) -> dict[str, Any]:
        try:
            entry = search_tool.select_service(service_id)  # only the catalog and the loaded file: no other code
        except LookupError:
            raise VisitError("not_found", 404) from None
        codes = entry["codes"]
        code = next((c["code"] for c in codes if c["authority"] == "MOH"), codes[0]["code"])
        return _item(entry["service_id"], code, entry["name"], entry.get("name_ar_source", CURATED_NAMES), tariffs)

    return router
