"""Doctor accounts: email + password and Continue with Google, one account system, one session system.

* Passwords: scrypt (Python standard library), random 16-byte salt, constant-time comparison. Never logged. The
  password is a Rafiq password: it is never sent anywhere and has nothing to do with the email account's password.
* An account signs in only after its email address is verified: by the one-time link Rafiq emails (24 hours), or
  because Google states `email_verified` for that address.
* Password reset: a one-time link (30 minutes, single use, earlier links void); a reset ends every session of the
  account. The request answers the same whether or not the address has an account.
* Google: an account is found by Google's stable subject id (`sub`), never by email alone. If a VERIFIED Rafiq
  account already has that email, Google is NOT linked automatically (that would let anyone who controls a Google
  identity with the address take the account over): the doctor signs in with the Rafiq password and links Google
  from the account page, re-entering the password. An UNVERIFIED account with that email (nobody ever proved they
  own the address, perhaps someone else registered it first) is claimed by the Google-verified owner: its password
  is removed and its sessions and links end, so the earlier registrant can not get in.
* Clinical access (who may see encounters and their recordings) follows the server's access policy, `approval_required`:
  - required (any real deployment): signing in never grants it; `clinician_approved` is set only by an administrator
    (api/admin.py). This is mandatory for every address that is not this computer (api/main.py enforces it).
  - not required (the academic / testing version on localhost): a VERIFIED account has it - after the emailed link
    is opened, or because Google verified the address. Unverified accounts can not sign in at all, so they never do.
  It is computed when an account is read, so no stored approval is changed when the policy changes.
* Sessions: a random 32-byte token in an HttpOnly, SameSite=Strict cookie; only its SHA-256 is stored, so a copy of
  the database does not sign anyone in. 12-hour lifetime.
* Cross-site requests: every request that changes something must carry the session's CSRF token in the
  X-Rafiq-CSRF header (a custom header also needs a CORS preflight, which this API never grants).
* Brute force: 5 wrong passwords lock the account for 5 minutes; failures are also limited per client address;
  emails are limited per address and per client.
* auth_events (append-only) records what happened to an account: never an email, a password, a token or an address.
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

USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,31}")  # the clinician id: also an orchestrator `decided_by` label
EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
SESSION_SECONDS = 12 * 3600
LOCK_AFTER, LOCK_SECONDS = 5, 300
TOKEN_SECONDS = {"verify_email": 24 * 3600, "reset_password": 30 * 60}
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}
_DUMMY_HASH = None  # computed once: a login for an unknown address costs the same time as a real one
NO_PASSWORD = ""   # password_hash of an account without a Rafiq password (Google only)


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
    except (ValueError, TypeError, AttributeError):
        return False
    return hmac.compare_digest(test.hex(), digest)


def normalize_email(email: str | None) -> str:
    email = (email or "").strip()
    if len(email) > 254 or not EMAIL_RE.fullmatch(email):
        raise AuthError("email_invalid")
    return email.lower()


def clean_name(name: str | None) -> str:
    return " ".join((name or "").split())


def password_problem(password: str, *personal: str) -> str | None:
    if not isinstance(password, str) or not 10 <= len(password) <= 128:
        return "password_length"
    low = password.lower()
    words = {p.lower() for p in personal if p} | {p.split("@")[0].lower() for p in personal if p and "@" in p}
    if low in words or len(set(password)) < 5:
        return "password_weak"
    return None


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class Limiter:
    """At most `limit` events per key in `window` seconds (in memory; resets when the server restarts)."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _queue(self, key: str) -> deque:
        now, q = time.monotonic(), self._events[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def full(self, key: str) -> bool:
        with self._lock:
            return len(self._queue(key)) >= self.limit

    def hit(self, key: str) -> bool:
        """Count one event; False if the key was already at its limit (the event is then not counted)."""
        with self._lock:
            q = self._queue(key)
            if len(q) >= self.limit:
                return False
            q.append(time.monotonic())
            return True


class Accounts:
    def __init__(self, store: Store, approval_required: bool = True) -> None:
        self.store = store
        self.approval_required = approval_required
        self._failures = Limiter(20, 600)        # wrong passwords per client
        self.mail_per_address = Limiter(3, 900)  # verification / reset emails per address
        self.mail_per_client = Limiter(10, 900)  # and per client

    # ------------------------------------------------------------- reading
    def doctor(self, doctor_id: int) -> dict:
        row = self.store.one("SELECT * FROM doctors WHERE id = ?", doctor_id)
        if row is None:
            raise AuthError("not_signed_in")
        return self.public(row)

    def clinical_access(self, row: dict) -> bool:
        if self.approval_required:
            return bool(row.get("clinician_approved"))
        return bool(row.get("email_verified_at"))

    def public(self, row: dict) -> dict:
        return {"id": row["id"], "username": row["username"], "display_name": row["display_name"],
                "email": row.get("email"), "email_verified": bool(row.get("email_verified_at")),
                "clinician_approved": self.clinical_access(row), "google_linked": bool(row.get("google_sub")),
                "has_password": bool(row.get("password_hash"))}

    def by_email(self, email: str) -> dict | None:
        try:
            return self.store.one("SELECT * FROM doctors WHERE email = ?", normalize_email(email))
        except AuthError:
            return None

    def event(self, doctor_id: int | None, event: str, method: str) -> None:
        self.store.run("INSERT INTO auth_events (ts, doctor_id, event, method) VALUES (?, ?, ?, ?)",
                       time.time(), doctor_id, event, method)

    def _new_username(self) -> str:
        while True:
            name = "dr-" + secrets.token_hex(5)
            if not self.store.one("SELECT id FROM doctors WHERE username = ?", name):
                return name

    # ------------------------------------------------------------- registration (email + password)
    def register(self, full_name: str, email: str, password: str, confirm: str) -> tuple[dict, bool]:
        """(account row, created). An address that already has an account creates nothing: the caller answers
        exactly as for a new one and emails the owner instead, so the form does not reveal who has an account."""
        name = clean_name(full_name)
        email = normalize_email(email)
        if not 2 <= len(name) <= 80:
            raise AuthError("display_name_invalid")
        if not hmac.compare_digest(password.encode("utf-8"), (confirm or "").encode("utf-8")):
            raise AuthError("password_mismatch")
        if (problem := password_problem(password, email, name)):
            raise AuthError(problem)
        existing = self.store.one("SELECT * FROM doctors WHERE email = ?", email)
        if existing:
            hash_password(password)  # the same work as a new account: the answer time reveals nothing
            return existing, False
        now = time.time()
        doctor_id = self.store.run(
            "INSERT INTO doctors (username, display_name, password_hash, created_at, email, clinician_approved, "
            "password_changed_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
            self._new_username(), name, hash_password(password), now, email, now)
        self.event(doctor_id, "account_created", "password")
        return self.store.one("SELECT * FROM doctors WHERE id = ?", doctor_id), True

    # ------------------------------------------------------------- one-time email links
    def issue(self, doctor_id: int, purpose: str) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        self.store.run("UPDATE auth_tokens SET used_at = ? WHERE doctor_id = ? AND purpose = ? AND used_at IS NULL",
                       now, doctor_id, purpose)  # a new link voids the earlier ones
        self.store.run("DELETE FROM auth_tokens WHERE expires_at < ?", now - 86400)
        self.store.run("INSERT INTO auth_tokens (token_sha, doctor_id, purpose, created_at, expires_at) "
                       "VALUES (?, ?, ?, ?, ?)", _sha(token), doctor_id, purpose, now, now + TOKEN_SECONDS[purpose])
        return token

    def _consume(self, token: str, purpose: str) -> int:
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", token):
            raise AuthError("link_invalid")
        now = time.time()
        row = self.store.one("SELECT * FROM auth_tokens WHERE token_sha = ? AND purpose = ?", _sha(token), purpose)
        if row is None or row["used_at"] is not None:
            raise AuthError("link_invalid")
        if row["expires_at"] < now:
            raise AuthError("link_expired")
        # single use, also under concurrent requests: only the request that flips used_at wins
        if self.store.run("UPDATE auth_tokens SET used_at = ? WHERE token_sha = ? AND used_at IS NULL",
                          now, row["token_sha"]) != 1:
            raise AuthError("link_invalid")
        return row["doctor_id"]

    def verify_email(self, token: str) -> dict:
        doctor_id = self._consume(token, "verify_email")
        self.store.run("UPDATE doctors SET email_verified_at = COALESCE(email_verified_at, ?) WHERE id = ?",
                       time.time(), doctor_id)
        self.event(doctor_id, "email_verified", "email_link")
        return self.doctor(doctor_id)

    def reset_password(self, token: str, password: str, confirm: str) -> dict:
        if not hmac.compare_digest(password.encode("utf-8"), (confirm or "").encode("utf-8")):
            raise AuthError("password_mismatch")
        row = None
        if isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{32,64}", token):
            t = self.store.one("SELECT doctor_id FROM auth_tokens WHERE token_sha = ?", _sha(token))
            row = self.store.one("SELECT * FROM doctors WHERE id = ?", t["doctor_id"]) if t else None
        if row and (problem := password_problem(password, row["email"] or "", row["display_name"])):
            raise AuthError(problem)  # checked before the link is used up, so a weak choice can be corrected
        doctor_id = self._consume(token, "reset_password")
        now = time.time()
        self.store.run("UPDATE doctors SET password_hash = ?, password_changed_at = ?, failed_logins = 0, "
                       "locked_until = 0, email_verified_at = COALESCE(email_verified_at, ?) WHERE id = ?",
                       hash_password(password), now, now, doctor_id)  # the link proved the mailbox
        self.store.run("DELETE FROM sessions WHERE doctor_id = ?", doctor_id)
        self.event(doctor_id, "password_reset", "email_link")
        return self.doctor(doctor_id)

    # ------------------------------------------------------------- sign-in (email + password)
    def login(self, email: str, password: str, client: str) -> tuple[dict, str, str]:
        """(doctor, session token, csrf token). Unknown address, wrong password and an account without a Rafiq
        password all give the same answer, in about the same time."""
        global _DUMMY_HASH
        if self._failures.full(client):
            raise AuthError("too_many_attempts")
        try:
            row = self.store.one("SELECT * FROM doctors WHERE email = ?", normalize_email(email))
        except AuthError:
            row = None
        if row and row["locked_until"] > time.time():
            self._failures.hit(client)
            raise AuthError("account_locked")
        if row is None or not row["password_hash"]:
            _DUMMY_HASH = _DUMMY_HASH or hash_password(secrets.token_hex(8))
            verify_password(password or "", _DUMMY_HASH)
            self._failures.hit(client)
            raise AuthError("login_failed")
        if not verify_password(password or "", row["password_hash"]):
            self._wrong_password(row, client)
            raise AuthError("login_failed")
        self.store.run("UPDATE doctors SET failed_logins = 0, locked_until = 0 WHERE id = ?", row["id"])
        if not row["email_verified_at"]:
            raise AuthError("email_not_verified")  # only said to someone who knows the password
        self.event(row["id"], "signed_in", "password")
        return self.start_session(row["id"])

    def _wrong_password(self, row: dict, client: str) -> None:
        failures = row["failed_logins"] + 1
        locked = time.time() + LOCK_SECONDS if failures >= LOCK_AFTER else 0
        self.store.run("UPDATE doctors SET failed_logins = ?, locked_until = ? WHERE id = ?",
                       0 if locked else failures, locked, row["id"])
        self._failures.hit(client)
        if locked:
            self.event(row["id"], "account_locked", "password")

    def confirm_password(self, doctor_id: int, password: str, client: str) -> None:
        """Re-authentication before a sensitive change (linking Google). Counts toward the lockout."""
        row = self.store.one("SELECT * FROM doctors WHERE id = ?", doctor_id)
        if row is None:
            raise AuthError("not_signed_in")
        if self._failures.full(client):
            raise AuthError("too_many_attempts")
        if row["locked_until"] > time.time():
            raise AuthError("account_locked")
        if not row["password_hash"] or not verify_password(password or "", row["password_hash"]):
            self._wrong_password(row, client)
            raise AuthError("password_wrong")
        self.store.run("UPDATE doctors SET failed_logins = 0 WHERE id = ?", doctor_id)

    def start_session(self, doctor_id: int) -> tuple[dict, str, str]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        now = time.time()
        self.store.run("DELETE FROM sessions WHERE expires_at < ?", now)
        self.store.run("INSERT INTO sessions (token_sha, doctor_id, csrf, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                       _sha(token), doctor_id, csrf, now, now + SESSION_SECONDS)
        return self.doctor(doctor_id), token, csrf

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
            row = self.store.one("SELECT doctor_id FROM sessions WHERE token_sha = ?", _sha(token))
            self.store.run("DELETE FROM sessions WHERE token_sha = ?", _sha(token))
            if row:
                self.event(row["doctor_id"], "signed_out", "session")

    # ------------------------------------------------------------- Google (claims already verified by api/google.py)
    def google_login(self, claims: dict) -> tuple[dict, str, str, bool]:
        """(doctor, session token, csrf, created)."""
        sub = claims["sub"]
        try:
            email = normalize_email(claims["email"])
        except AuthError:
            raise AuthError("google_email_invalid") from None
        row = self.store.one("SELECT * FROM doctors WHERE google_sub = ?", sub)
        if row:
            self.event(row["id"], "signed_in", "google")
            return (*self.start_session(row["id"]), False)
        row = self.store.one("SELECT * FROM doctors WHERE email = ?", email)
        now = time.time()
        if row is None:
            name = clean_name(claims.get("name"))[:80]
            if len(name) < 2:
                name = email.split("@")[0][:80]
            doctor_id = self.store.run(
                "INSERT INTO doctors (username, display_name, password_hash, created_at, email, email_verified_at, "
                "google_sub, clinician_approved) VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                self._new_username(), name, NO_PASSWORD, now, email, now, sub)
            self.event(doctor_id, "account_created", "google")
            self.event(doctor_id, "signed_in", "google")
            return (*self.start_session(doctor_id), True)
        if row["google_sub"]:
            raise AuthError("google_account_mismatch")  # this address is linked to a different Google account
        if row["email_verified_at"]:
            raise AuthError("google_link_required")  # never link to a verified account without its password
        # unverified account: nobody proved this address before; the Google-verified owner takes it over cleanly
        self.store.run("UPDATE doctors SET google_sub = ?, email_verified_at = ?, password_hash = ?, failed_logins = 0, "
                       "locked_until = 0 WHERE id = ? AND google_sub IS NULL", sub, now, NO_PASSWORD, row["id"])
        self.store.run("DELETE FROM sessions WHERE doctor_id = ?", row["id"])
        self.store.run("UPDATE auth_tokens SET used_at = ? WHERE doctor_id = ? AND used_at IS NULL", now, row["id"])
        self.event(row["id"], "unverified_account_claimed", "google")
        self.event(row["id"], "signed_in", "google")
        return (*self.start_session(row["id"]), False)

    def google_link(self, doctor_id: int, claims: dict) -> dict:
        row = self.store.one("SELECT * FROM doctors WHERE id = ?", doctor_id)
        if row is None:
            raise AuthError("not_signed_in")
        try:
            email = normalize_email(claims["email"])
        except AuthError:
            raise AuthError("google_email_invalid") from None
        if row["google_sub"]:
            raise AuthError("google_already_linked")
        if email != row["email"]:
            raise AuthError("google_email_differs")
        if self.store.one("SELECT id FROM doctors WHERE google_sub = ?", claims["sub"]):
            raise AuthError("google_account_in_use")
        self.store.run("UPDATE doctors SET google_sub = ?, email_verified_at = COALESCE(email_verified_at, ?) "
                       "WHERE id = ? AND google_sub IS NULL", claims["sub"], time.time(), doctor_id)
        self.event(doctor_id, "google_linked", "google")
        return self.doctor(doctor_id)

    # ------------------------------------------------------------- administration (api/admin.py only)
    def set_approval(self, email: str, approved: bool) -> dict:
        row = self.by_email(email)
        if row is None:
            raise AuthError("not_found")
        if approved and not row["email_verified_at"]:
            raise AuthError("email_not_verified")
        self.store.run("UPDATE doctors SET clinician_approved = ? WHERE id = ?", int(approved), row["id"])
        if not approved:
            self.store.run("DELETE FROM sessions WHERE doctor_id = ?", row["id"])
        self.event(row["id"], "clinician_approved" if approved else "clinician_access_revoked", "admin")
        return self.doctor(row["id"])

    def set_email(self, username: str, email: str) -> dict:
        """Give an account from before email sign-in its address. It must then be verified by the emailed link."""
        email = normalize_email(email)
        row = self.store.one("SELECT * FROM doctors WHERE username = ?", (username or "").strip().lower())
        if row is None:
            raise AuthError("not_found")
        if self.store.one("SELECT id FROM doctors WHERE email = ? AND id != ?", email, row["id"]):
            raise AuthError("email_taken")
        self.store.run("UPDATE doctors SET email = ?, email_verified_at = NULL WHERE id = ?", email, row["id"])
        self.store.run("DELETE FROM sessions WHERE doctor_id = ?", row["id"])
        self.event(row["id"], "email_set", "admin")
        return self.doctor(row["id"])
