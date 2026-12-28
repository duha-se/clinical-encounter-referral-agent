"""Doctor accounts and sign-in sessions.

* Passwords: scrypt (Python standard library), random 16-byte salt, constant-time comparison. Never logged.
* Sessions: a random 32-byte token in an HttpOnly, SameSite=Strict cookie; only its SHA-256 is stored, so a copy of
  the database does not sign anyone in. 12-hour lifetime.
* Cross-site requests: every request that changes something must carry the session's CSRF token in the
  X-Rafiq-CSRF header (a custom header also needs a CORS preflight, which this API never grants).
* Brute force: 5 wrong passwords lock the account for 5 minutes; failures are also limited per client address.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import defaultdict, deque

from api.store import Store

USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,31}")  # also a valid orchestrator `decided_by` label
SESSION_SECONDS = 12 * 3600
LOCK_AFTER, LOCK_SECONDS = 5, 300
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}
_DUMMY_HASH = None  # computed once: a login for an unknown name costs the same time as a real one


class AuthError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        params = {**_SCRYPT, "n": int(n)}
        test = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), **params)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(test.hex(), digest)


def password_problem(password: str, username: str) -> str | None:
    if not isinstance(password, str) or not 10 <= len(password) <= 128:
        return "password_length"
    if password.lower() == username.lower() or len(set(password)) < 5:
        return "password_weak"
    return None


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class Accounts:
    def __init__(self, store: Store) -> None:
        self.store = store
        self._failures: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    # ------------------------------------------------------------- registration
    def register(self, username: str, display_name: str, password: str) -> dict:
        username = (username or "").strip().lower()
        display_name = " ".join((display_name or "").split())
        if not USERNAME_RE.fullmatch(username):
            raise AuthError("username_invalid")
        if not 2 <= len(display_name) <= 80:
            raise AuthError("display_name_invalid")
        if (problem := password_problem(password, username)):
            raise AuthError(problem)
        if self.store.one("SELECT id FROM doctors WHERE username = ?", username):
            raise AuthError("username_taken")
        doctor_id = self.store.run("INSERT INTO doctors (username, display_name, password_hash, created_at) "
                                   "VALUES (?, ?, ?, ?)", username, display_name, hash_password(password), time.time())
        return self.doctor(doctor_id)

    def doctor(self, doctor_id: int) -> dict:
        row = self.store.one("SELECT id, username, display_name FROM doctors WHERE id = ?", doctor_id)
        if row is None:
            raise AuthError("not_signed_in")
        return row

    # ------------------------------------------------------------- sign-in
    def _throttled(self, client: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._failures[client]
            while q and now - q[0] > 600:
                q.popleft()
            return len(q) >= 20

    def _failed(self, client: str) -> None:
        with self._lock:
            self._failures[client].append(time.monotonic())

    def login(self, username: str, password: str, client: str) -> tuple[dict, str, str]:
        """(doctor, session token, csrf token). Every failure has the same answer and about the same duration."""
        global _DUMMY_HASH
        if self._throttled(client):
            raise AuthError("too_many_attempts")
        username = (username or "").strip().lower()
        row = self.store.one("SELECT * FROM doctors WHERE username = ?", username) if USERNAME_RE.fullmatch(username) else None
        if row and row["locked_until"] > time.time():
            self._failed(client)
            raise AuthError("account_locked")
        if row is None:
            _DUMMY_HASH = _DUMMY_HASH or hash_password(secrets.token_hex(8))
            verify_password(password or "", _DUMMY_HASH)
            self._failed(client)
            raise AuthError("login_failed")
        if not verify_password(password or "", row["password_hash"]):
            failures = row["failed_logins"] + 1
            locked = time.time() + LOCK_SECONDS if failures >= LOCK_AFTER else 0
            self.store.run("UPDATE doctors SET failed_logins = ?, locked_until = ? WHERE id = ?",
                           0 if locked else failures, locked, row["id"])
            self._failed(client)
            raise AuthError("login_failed")
        self.store.run("UPDATE doctors SET failed_logins = 0, locked_until = 0 WHERE id = ?", row["id"])
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        now = time.time()
        self.store.run("DELETE FROM sessions WHERE expires_at < ?", now)
        self.store.run("INSERT INTO sessions (token_sha, doctor_id, csrf, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                       _sha(token), row["id"], csrf, now, now + SESSION_SECONDS)
        return self.doctor(row["id"]), token, csrf

    def session(self, token: str | None) -> tuple[dict, str]:
        """(doctor, csrf token) of a valid session, else AuthError."""
        if not token or len(token) > 100:
            raise AuthError("not_signed_in")
        row = self.store.one("SELECT doctor_id, csrf, expires_at FROM sessions WHERE token_sha = ?", _sha(token))
        if row is None or row["expires_at"] < time.time():
            raise AuthError("not_signed_in")
        return self.doctor(row["doctor_id"]), row["csrf"]

    def logout(self, token: str | None) -> None:
        if token and len(token) <= 100:
            self.store.run("DELETE FROM sessions WHERE token_sha = ?", _sha(token))
