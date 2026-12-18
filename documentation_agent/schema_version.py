"""The note-contract version this checkout enforces, read from the active schema file.

The version is the ``const`` the note schema declares for ``schema_version``. Only
an exact, known value is accepted; anything else fails closed with a fixed message.
"""
from __future__ import annotations

import json
from functools import lru_cache

from core.validate_schemas import SCHEMA_DIR

SUPPORTED_NOTE_VERSIONS = frozenset({"1.0", "1.1"})
EDITABLE_NOTE_VERSIONS = frozenset({"1.1"})  # contract v1.1 introduced audited statement edits


@lru_cache(maxsize=1)
def note_schema_version() -> str:
    """Return the declared note version, or raise ``ValueError`` if it is missing or unsupported."""
    try:
        schema = json.loads((SCHEMA_DIR / "note.schema.json").read_text(encoding="utf-8"))
        declared = schema["properties"]["schema_version"]["const"]
    except Exception:
        raise ValueError("note schema version unavailable") from None
    if type(declared) is not str or declared not in SUPPORTED_NOTE_VERSIONS:
        raise ValueError("unsupported note schema version")
    return declared
