"""In-memory encounter store. The orchestrator keeps no state, so the API layer holds the ``Encounter`` objects.

A restart forgets them; the audit log (SQLite) is the durable record. Each encounter has its own lock because the
orchestrator changes an ``Encounter`` in place.
"""
from __future__ import annotations

import copy
import secrets
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from core.orchestrator import Encounter
from services_guide.referral import referral_extras

MAX_ENCOUNTERS = 500


class UnknownEncounter(KeyError):
    pass


class StoreFull(RuntimeError):
    pass


class EncounterStore:
    def __init__(self, max_encounters: int = MAX_ENCOUNTERS) -> None:
        self._max = max_encounters
        self._items: dict[str, tuple[Encounter, threading.Lock]] = {}
        self._guard = threading.Lock()

    @staticmethod
    def new_id() -> str:
        """Server-made id, so a client can never choose or guess-collide an encounter id."""
        return "enc_" + secrets.token_hex(8)

    def ensure_room(self) -> None:
        with self._guard:
            if len(self._items) >= self._max:
                raise StoreFull()

    def put(self, enc: Encounter) -> None:
        with self._guard:
            if len(self._items) >= self._max:
                raise StoreFull()
            self._items[enc.encounter_id] = (enc, threading.Lock())

    @contextmanager
    def locked(self, encounter_id: str) -> Iterator[Encounter]:
        with self._guard:
            entry = self._items.get(encounter_id)
        if entry is None:
            raise UnknownEncounter(encounter_id)
        enc, lock = entry
        with lock:
            yield enc


def view(enc: Encounter) -> dict[str, Any]:
    """A copy of an encounter for a response. The caller can never reach the stored objects."""
    return {
        "encounter_id": enc.encounter_id,
        "state": enc.state.value,
        "transcript": copy.deepcopy(enc.transcript),
        "note": copy.deepcopy(enc.note),
        "referral": copy.deepcopy(enc.referral),
        # Optional, derived, API-only: not part of referral.schema.json.
        "referral_extras": referral_extras(enc.referral) if enc.referral else None,
    }
