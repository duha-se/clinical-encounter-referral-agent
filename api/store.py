"""Application database (SQLite): doctors, sign-in sessions, patients, visits and approved documents.

Accounts (since the email/Google sign-in): `doctors` gained email, email_verified_at, google_sub,
clinician_approved and password_changed_at. The migration only adds columns and tables; it never deletes or rewrites
an account, patient, visit or document. Accounts that existed before it keep the clinical access they already had
(clinician_approved = 1); every account created after it starts without clinical access until an administrator
grants it (api/admin.py). password_hash is '' for an account that has no Rafiq password (Google only).

The clinical audit trail stays in core.audit_log (append-only, hash-chained); this database holds what the app needs
to find things again. Every statement uses bound parameters. The file lives under data/encounters/ (ignored by git)
unless RAFIQ_APP_DB says otherwise. Patient names are stored here and nowhere else in the app's own records; the audit
log only ever receives ids, counts and hashes.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "encounters" / "rafiq_app.db"

_DDL = """
CREATE TABLE IF NOT EXISTS doctors (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at    REAL NOT NULL,
    failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until  REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    token_sha   TEXT PRIMARY KEY,
    doctor_id   INTEGER NOT NULL REFERENCES doctors(id),
    csrf        TEXT NOT NULL,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS patients (
    id          TEXT PRIMARY KEY,
    doctor_id   INTEGER NOT NULL REFERENCES doctors(id),
    full_name   TEXT NOT NULL,
    file_number TEXT NOT NULL,
    birth_year  INTEGER,
    sex         TEXT,
    language    TEXT NOT NULL,
    created_at  REAL NOT NULL,
    UNIQUE (doctor_id, file_number)
);
CREATE TABLE IF NOT EXISTS visits (
    id            TEXT PRIMARY KEY,
    doctor_id     INTEGER NOT NULL REFERENCES doctors(id),
    patient_id    TEXT NOT NULL REFERENCES patients(id),
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    phase         TEXT NOT NULL,
    encounter_id  TEXT,
    session_key   TEXT NOT NULL,
    settings      TEXT NOT NULL,
    source_kind   TEXT,
    error         TEXT,
    review        TEXT,
    orchestrator  TEXT,
    timing        TEXT
);
CREATE INDEX IF NOT EXISTS idx_visits_patient ON visits (patient_id, created_at);
CREATE INDEX IF NOT EXISTS idx_visits_doctor ON visits (doctor_id, updated_at);
CREATE TABLE IF NOT EXISTS visit_encounters (  -- every attempt of a visit (a new consent starts a new encounter)
    visit_id     TEXT NOT NULL REFERENCES visits(id),
    encounter_id TEXT NOT NULL,
    PRIMARY KEY (visit_id, encounter_id)
);
CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id    TEXT NOT NULL REFERENCES visits(id),
    kind        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    body        TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    created_at  REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS documents_no_update BEFORE UPDATE ON documents
BEGIN SELECT RAISE(ABORT, 'documents are append-only'); END;
INSERT OR IGNORE INTO visit_encounters (visit_id, encounter_id)
    SELECT id, encounter_id FROM visits WHERE encounter_id IS NOT NULL;  -- databases from before visit_encounters
CREATE TRIGGER IF NOT EXISTS documents_no_delete BEFORE DELETE ON documents
BEGIN SELECT RAISE(ABORT, 'documents are append-only'); END;
CREATE TABLE IF NOT EXISTS auth_tokens (    -- one-time links sent by email; only the SHA-256 is stored
    token_sha   TEXT PRIMARY KEY,
    doctor_id   INTEGER NOT NULL REFERENCES doctors(id),
    purpose     TEXT NOT NULL,              -- verify_email | reset_password
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL,
    used_at     REAL
);
CREATE TABLE IF NOT EXISTS oauth_states (   -- Google sign-in in progress (10 minutes)
    state_sha   TEXT PRIMARY KEY,
    binding_sha TEXT NOT NULL,              -- ties the answer to the browser that started it
    nonce       TEXT NOT NULL,
    verifier    TEXT NOT NULL,              -- PKCE
    intent      TEXT NOT NULL,              -- login | link
    doctor_id   INTEGER REFERENCES doctors(id),
    lang        TEXT NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_events (    -- security events of accounts: no email, password, token or address
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    doctor_id   INTEGER,
    event       TEXT NOT NULL,
    method      TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS auth_events_no_update BEFORE UPDATE ON auth_events
BEGIN SELECT RAISE(ABORT, 'auth events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS auth_events_no_delete BEFORE DELETE ON auth_events
BEGIN SELECT RAISE(ABORT, 'auth events are append-only'); END;
"""

# Columns added to `doctors` by the email/Google sign-in. ALTER TABLE ... ADD COLUMN only: existing rows are kept.
_DOCTOR_COLUMNS = (
    ("email", "TEXT"),
    ("email_verified_at", "REAL"),
    ("google_sub", "TEXT"),
    ("clinician_approved", "INTEGER NOT NULL DEFAULT 0"),
    ("password_changed_at", "REAL"),
)


def _migrate(db: sqlite3.Connection) -> None:
    have = {r[1] for r in db.execute("PRAGMA table_info(doctors)")}
    missing = [(n, t) for n, t in _DOCTOR_COLUMNS if n not in have]
    if missing:
        for name, kind in missing:
            db.execute(f"ALTER TABLE doctors ADD COLUMN {name} {kind}")  # names come from the fixed list above
        if "clinician_approved" in dict(missing):
            # every row here existed before this migration: it keeps the access it had. New accounts start at 0.
            db.execute("UPDATE doctors SET clinician_approved = 1")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_doctors_email ON doctors (email) WHERE email IS NOT NULL")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_doctors_google ON doctors (google_sub) WHERE google_sub IS NOT NULL")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tokens_doctor ON auth_tokens (doctor_id, purpose)")


class Store:
    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path or os.environ.get("RAFIQ_APP_DB") or DEFAULT_DB)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as db:
            db.executescript(_DDL)
            _migrate(db)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = sqlite3.connect(self.path, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            try:
                with db:
                    yield db
            finally:
                db.close()

    def one(self, sql: str, *args: Any) -> dict | None:
        with self._connect() as db:
            row = db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def all(self, sql: str, *args: Any) -> list[dict]:
        with self._connect() as db:
            return [dict(r) for r in db.execute(sql, args).fetchall()]

    def run(self, sql: str, *args: Any) -> int:
        with self._connect() as db:
            cur = db.execute(sql, args)
            return cur.lastrowid or cur.rowcount

    # ---------------------------------------------------------------- visits
    def save_visit(self, visit_id: str, **fields: Any) -> None:
        """Update columns of one visit. JSON columns are given as Python values."""
        allowed = {"phase", "encounter_id", "settings", "source_kind", "error", "review", "orchestrator", "timing"}
        clean = {k: (json.dumps(v, ensure_ascii=False) if k in ("settings", "error", "review", "orchestrator", "timing")
                     and v is not None else v) for k, v in fields.items() if k in allowed}
        if not clean:
            return
        cols = ", ".join(f"{k} = ?" for k in clean)  # column names come from the fixed list above
        self.run(f"UPDATE visits SET {cols}, updated_at = ? WHERE id = ?", *clean.values(), time.time(), visit_id)

    @staticmethod
    def decode(row: dict | None) -> dict | None:
        if row is None:
            return None
        for k in ("settings", "error", "review", "orchestrator", "timing"):
            if row.get(k):
                row[k] = json.loads(row[k])
        return row
