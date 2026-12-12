"""Append-only, hash-chained audit log backed by SQLite.

* Every statement uses bound parameters; no SQL is built from input.
* Rows are chained (``prev_hash`` -> ``entry_hash``), and triggers reject
  UPDATE/DELETE, so edits or removals are blocked and, if a trigger is
  bypassed, detected by :meth:`AuditLog.verify_chain`.
* Do not store raw patient text in ``details``. Log ids, counts and
  :func:`fingerprint` hashes instead.
* The database path comes from the caller or ``RAFIQ_AUDIT_DB``; no secrets
  are involved.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

STAGES = frozenset({"transcription", "documentation", "review", "services", "orchestrator", "auth"})
GENESIS_HASH = "0" * 64
MAX_DETAILS_BYTES = 16_384
MAX_SOURCE_IDS = 200
MAX_QUERY_LIMIT = 10_000

_DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "audit.db"
ENCOUNTER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_EVENT_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
_ACTOR_RE = re.compile(r"[A-Za-z0-9_.:@-]{1,64}")

_DDL = """
CREATE TABLE IF NOT EXISTS audit_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,
    encounter_id TEXT NOT NULL,
    stage        TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    actor        TEXT NOT NULL,
    details      TEXT NOT NULL,
    source_ids   TEXT NOT NULL,
    prev_hash    TEXT NOT NULL,
    entry_hash   TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_audit_encounter ON audit_events (encounter_id, id);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
"""
_COLUMNS = "id, ts, encounter_id, stage, event_type, actor, details, source_ids, prev_hash, entry_hash"


class AuditInputError(ValueError):
    """The caller supplied an invalid value; nothing was written."""


class AuditLogError(RuntimeError):
    """The audit database could not be opened, read or written."""


@dataclass(frozen=True)
class AuditEvent:
    id: int
    ts: str
    encounter_id: str
    stage: str
    event_type: str
    actor: str
    details: dict[str, Any]
    source_ids: tuple[int, ...]
    entry_hash: str


@dataclass(frozen=True)
class ChainStatus:
    ok: bool
    checked: int
    broken_at: int | None = None
    reason: str | None = None


def _canonical(value: Any, label: str) -> str:
    """Serialise deterministically; reject NaN/Infinity, non-JSON types, bad unicode."""
    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        text.encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise AuditInputError(f"{label} is not valid JSON data") from exc
    return text


def fingerprint(payload: Any) -> str:
    """SHA-256 of canonical JSON; log this instead of raw patient content."""
    return hashlib.sha256(_canonical(payload, "payload").encode("utf-8")).hexdigest()


def _check(pattern: re.Pattern[str], value: Any, label: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise AuditInputError(f"invalid {label}")
    return value


def _clean_source_ids(source_ids: Sequence[int]) -> list[int]:
    if isinstance(source_ids, (str, bytes)) or not isinstance(source_ids, (list, tuple, set, frozenset)):
        raise AuditInputError("source_ids must be a sequence of integers")
    ids = list(source_ids)
    if len(ids) > MAX_SOURCE_IDS or any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in ids):
        raise AuditInputError("source_ids must be a short sequence of non-negative integers")
    return sorted(set(ids))


def _resolve_db_path(db_path: str | os.PathLike[str] | None) -> Path:
    raw = os.fspath(db_path) if db_path is not None else (os.environ.get("RAFIQ_AUDIT_DB") or str(_DEFAULT_DB))
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw or raw.startswith("file:"):
        raise AuditInputError("invalid audit database path")
    path = Path(raw).expanduser().resolve()
    if path.suffix not in (".db", ".sqlite3"):
        raise AuditInputError("audit database must end with .db or .sqlite3")
    return path


def _hash_entry(*parts: str) -> str:
    payload = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class AuditLog:
    """Tamper-evident event log. Safe to share across threads (one connection per call)."""

    def __init__(
        self,
        db_path: str | os.PathLike[str] | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._path = _resolve_db_path(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AuditLogError("cannot create audit database directory") from exc
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_DDL)

    @property
    def path(self) -> Path:
        return self._path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            conn = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        except sqlite3.Error as exc:
            raise AuditLogError("cannot open audit database") from exc
        try:
            yield conn
        except sqlite3.Error as exc:
            raise AuditLogError(f"audit database error ({type(exc).__name__})") from exc
        finally:
            conn.close()

    def _now(self) -> str:
        moment = self._clock()
        if not isinstance(moment, datetime) or moment.tzinfo is None:
            raise AuditInputError("clock must return a timezone-aware datetime")
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def record(
        self,
        encounter_id: str,
        stage: str,
        event_type: str,
        *,
        actor: str = "system",
        details: Mapping[str, Any] | None = None,
        source_ids: Sequence[int] = (),
    ) -> int:
        """Append one event and return its id. Invalid input raises AuditInputError."""
        _check(ENCOUNTER_ID_RE, encounter_id, "encounter_id")
        if stage not in STAGES:
            raise AuditInputError("unknown stage")
        _check(_EVENT_RE, event_type, "event_type")
        _check(_ACTOR_RE, actor, "actor")
        if details is not None and not isinstance(details, Mapping):
            raise AuditInputError("details must be a mapping")
        details_json = _canonical(dict(details or {}), "details")
        if len(details_json.encode("utf-8")) > MAX_DETAILS_BYTES:
            raise AuditInputError("details too large")
        ids_json = _canonical(_clean_source_ids(source_ids), "source_ids")
        ts = self._now()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")  # serialises writers so the chain stays linear
            try:
                row = conn.execute("SELECT entry_hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
                prev = row[0] if row else GENESIS_HASH
                entry = _hash_entry(prev, ts, encounter_id, stage, event_type, actor, details_json, ids_json)
                cursor = conn.execute(
                    "INSERT INTO audit_events (ts, encounter_id, stage, event_type, actor, details, "
                    "source_ids, prev_hash, entry_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (ts, encounter_id, stage, event_type, actor, details_json, ids_json, prev, entry),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return int(cursor.lastrowid)

    def events(self, encounter_id: str | None = None, *, limit: int = 1000) -> list[AuditEvent]:
        """Return events oldest-first, optionally for a single encounter."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_QUERY_LIMIT:
            raise AuditInputError("invalid limit")
        sql = f"SELECT {_COLUMNS} FROM audit_events"
        params: tuple[Any, ...] = ()
        if encounter_id is not None:
            _check(ENCOUNTER_ID_RE, encounter_id, "encounter_id")
            sql += " WHERE encounter_id = ?"
            params = (encounter_id,)
        with self._connect() as conn:
            rows = conn.execute(sql + " ORDER BY id LIMIT ?", params + (limit,)).fetchall()
        return [
            AuditEvent(r[0], r[1], r[2], r[3], r[4], r[5], json.loads(r[6]), tuple(json.loads(r[7])), r[9])
            for r in rows
        ]

    def verify_chain(self) -> ChainStatus:
        """Recompute every hash; report the first row whose link or content is wrong."""
        prev, checked = GENESIS_HASH, 0
        with self._connect() as conn:
            for r in conn.execute(f"SELECT {_COLUMNS} FROM audit_events ORDER BY id"):
                if r[8] != prev:
                    return ChainStatus(False, checked, r[0], "broken link to previous entry")
                if _hash_entry(r[8], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) != r[9]:
                    return ChainStatus(False, checked, r[0], "entry content does not match its hash")
                prev, checked = r[9], checked + 1
        return ChainStatus(True, checked)
