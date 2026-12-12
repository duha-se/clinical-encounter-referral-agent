"""Doctor authentication: scrypt password hashes, signed short-lived principals, login throttling.

* Passwords are stored only as salted scrypt hashes (stdlib, no dependencies).
* ``authenticate`` returns a :class:`Principal`: doctor id + expiry + HMAC token. The
  orchestrator accepts only principals that ``DoctorRegistry.verify`` approves, so a bare
  string can no longer approve a note.
* Failed logins are throttled per existing doctor, plus one shared bucket for unknown ids
  (so random ids cannot grow memory). Unknown ids still cost a hash computation.
* Manage accounts with ``python3 -m core.auth add|remove|list``.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

DOCTOR_ID_RE = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
MIN_PASSWORD_LEN, MAX_PASSWORD_LEN = 10, 256
MIN_SECRET_BYTES = 32
_DEFAULT_PARAMS = (2**14, 8, 1)
_MAX_MEM = 64 * 1024 * 1024
_MAX_FILE_BYTES = 100_000
_UNKNOWN_BUCKET = "\x00unknown"  # cannot collide with a valid doctor id


class AuthError(Exception):
    """Generic login failure. Deliberately identical for unknown id and wrong password."""


class LockedOut(AuthError):
    def __init__(self, retry_after: int) -> None:
        super().__init__("too many failed attempts")
        self.retry_after = retry_after


class AuthConfigError(ValueError):
    """Invalid accounts file, secret or option (an operator problem, not a login failure)."""


# --------------------------------------------------------------------------
# Password hashing
# --------------------------------------------------------------------------
def _check_params(n: int, r: int, p: int) -> None:
    if not (2**10 <= n <= 2**15 and n & (n - 1) == 0 and 1 <= r <= 16 and 1 <= p <= 4):
        raise ValueError("unsupported scrypt parameters")


def hash_password(password: str, *, n: int = _DEFAULT_PARAMS[0], r: int = _DEFAULT_PARAMS[1], p: int = _DEFAULT_PARAMS[2]) -> str:
    """Return ``scrypt$n$r$p$salt$hash``. Raises ValueError for weak or oversized passwords."""
    if not isinstance(password, str) or not MIN_PASSWORD_LEN <= len(password) <= MAX_PASSWORD_LEN:
        raise ValueError(f"password must be {MIN_PASSWORD_LEN}-{MAX_PASSWORD_LEN} characters")
    _check_params(n, r, p)
    salt = secrets.token_bytes(16)
    try:
        digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=_MAX_MEM, dklen=32)
    except UnicodeEncodeError as exc:
        raise ValueError("password contains invalid characters") from exc
    return "$".join(("scrypt", str(n), str(r), str(p), base64.b64encode(salt).decode(), base64.b64encode(digest).decode()))


def _parse_hash(stored: Any) -> tuple[int, int, int, bytes, bytes]:
    if not isinstance(stored, str) or len(stored) > 300:
        raise ValueError("malformed hash")
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt" or not all(x.isdigit() for x in parts[1:4]):
        raise ValueError("malformed hash")
    n, r, p = (int(x) for x in parts[1:4])
    _check_params(n, r, p)
    salt, digest = base64.b64decode(parts[4], validate=True), base64.b64decode(parts[5], validate=True)
    if len(salt) != 16 or len(digest) != 32:
        raise ValueError("malformed hash")
    return n, r, p, salt, digest


def verify_password(password: Any, stored: Any) -> bool:
    """Constant-time check. Never raises: bad input or a bad hash simply fails."""
    try:
        n, r, p, salt, expected = _parse_hash(stored)
        if not isinstance(password, str) or len(password) > MAX_PASSWORD_LEN:
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=_MAX_MEM, dklen=32)
        return hmac.compare_digest(actual, expected)
    except (ValueError, UnicodeEncodeError):
        return False


# --------------------------------------------------------------------------
# Principal and registry
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Principal:
    """An authenticated doctor. Only ``DoctorRegistry.authenticate`` should create one."""

    doctor_id: str
    expires_at: int
    token: str = field(repr=False)


def _resolve_secret(secret: bytes | None) -> bytes:
    if secret is None:
        env = os.environ.get("RAFIQ_AUTH_SECRET")
        secret = env.encode("utf-8") if env else secrets.token_bytes(32)  # random per process by default
    if not isinstance(secret, bytes) or len(secret) < MIN_SECRET_BYTES:
        raise AuthConfigError(f"auth secret must be at least {MIN_SECRET_BYTES} bytes")
    return secret


class DoctorRegistry:
    """Accounts, login throttling and principal verification. Thread-safe."""

    def __init__(
        self,
        doctors: Mapping[str, str],
        *,
        secret: bytes | None = None,
        clock: Callable[[], float] = time.time,
        session_ttl: int = 8 * 3600,
        max_failures: int = 5,
        lockout_seconds: int = 300,
    ) -> None:
        for label, value in (("session_ttl", session_ttl), ("max_failures", max_failures), ("lockout_seconds", lockout_seconds)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise AuthConfigError(f"{label} must be a positive integer")
        if not isinstance(doctors, Mapping):
            raise AuthConfigError("doctors must be a mapping of id to password hash")
        for doctor_id, stored in doctors.items():
            if not isinstance(doctor_id, str) or not DOCTOR_ID_RE.fullmatch(doctor_id):
                raise AuthConfigError("invalid doctor id")
            try:
                _parse_hash(stored)
            except ValueError as exc:
                raise AuthConfigError(f"invalid password hash for '{doctor_id}'") from exc
        self._doctors = dict(doctors)
        self._secret = _resolve_secret(secret)
        self._clock, self._ttl, self._max_failures, self._lockout = clock, session_ttl, max_failures, lockout_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._revoked: set[str] = set()
        self._dummy: str | None = None

    @classmethod
    def from_file(cls, path: str | os.PathLike[str], *, allow_missing: bool = False, **options: Any) -> "DoctorRegistry":
        return cls(_read_doctors(Path(path), allow_missing=allow_missing), **options)

    @property
    def has_doctors(self) -> bool:
        return bool(self._doctors)

    def _dummy_hash(self) -> str:
        """Hash with the same cost as real ones, so unknown ids take about as long as wrong passwords."""
        if self._dummy is None:
            n, r, p = _DEFAULT_PARAMS
            if self._doctors:
                n, r, p = _parse_hash(next(iter(self._doctors.values())))[:3]
            self._dummy = hash_password("not-a-real-password", n=n, r=r, p=p)
        return self._dummy

    def _sign(self, doctor_id: str, expires_at: int) -> str:
        return hmac.new(self._secret, f"{doctor_id}|{expires_at}".encode("utf-8"), hashlib.sha256).hexdigest()

    def _record_failure(self, key: str, now: float) -> None:
        recent = [t for t in self._failures.get(key, []) if now - t < self._lockout] + [now]
        if len(recent) >= self._max_failures:
            self._locked_until[key] = now + self._lockout
            self._failures.pop(key, None)
        else:
            self._failures[key] = recent

    def authenticate(self, doctor_id: Any, password: Any) -> Principal:
        """Return a Principal or raise AuthError / LockedOut."""
        known = isinstance(doctor_id, str) and doctor_id in self._doctors and doctor_id not in self._revoked
        key = doctor_id if known else _UNKNOWN_BUCKET
        now = self._clock()
        with self._lock:
            until = self._locked_until.get(key)
            if until is not None:
                if until > now:
                    raise LockedOut(max(1, math.ceil(until - now)))
                del self._locked_until[key]
        stored = self._doctors[key] if known else self._dummy_hash()
        matches = verify_password(password, stored)
        if not (known and matches):
            with self._lock:
                self._record_failure(key, now)
            raise AuthError("invalid credentials")
        with self._lock:
            self._failures.pop(key, None)
        expires_at = int(now) + self._ttl
        return Principal(doctor_id, expires_at, self._sign(doctor_id, expires_at))

    def verify(self, principal: Any) -> bool:
        """True only for an unexpired, untampered principal of a known, non-revoked doctor."""
        try:
            if not isinstance(principal, Principal):
                return False
            doctor_id, expires_at, token = principal.doctor_id, principal.expires_at, principal.token
            if not (isinstance(doctor_id, str) and DOCTOR_ID_RE.fullmatch(doctor_id) and isinstance(token, str)):
                return False
            if isinstance(expires_at, bool) or not isinstance(expires_at, int) or expires_at <= self._clock():
                return False
            if doctor_id not in self._doctors or doctor_id in self._revoked:
                return False
            return hmac.compare_digest(self._sign(doctor_id, expires_at), token)
        except Exception:
            return False

    def revoke(self, doctor_id: str) -> None:
        """Invalidate every principal of this doctor and block new logins (until restart)."""
        with self._lock:
            self._revoked.add(doctor_id)


# --------------------------------------------------------------------------
# Accounts file and CLI
# --------------------------------------------------------------------------
def default_doctors_path() -> Path:
    raw = os.environ.get("RAFIQ_DOCTORS_FILE") or str(Path(__file__).resolve().parents[1] / "data" / "doctors.json")
    if "\x00" in raw or not raw.endswith(".json"):
        raise AuthConfigError("RAFIQ_DOCTORS_FILE must be a .json path")
    return Path(raw).expanduser().resolve()


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("duplicate key")
    return dict(pairs)


def _read_doctors(path: Path, *, allow_missing: bool) -> dict[str, str]:
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            raise AuthConfigError("accounts file too large")
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
    except FileNotFoundError:
        if allow_missing:
            return {}
        raise AuthConfigError("accounts file not found") from None
    except AuthConfigError:
        raise
    except (OSError, ValueError) as exc:
        raise AuthConfigError(f"accounts file cannot be read ({type(exc).__name__})") from exc
    doctors = raw.get("doctors") if isinstance(raw, dict) else None
    if not isinstance(doctors, dict):
        raise AuthConfigError('accounts file must look like {"doctors": {"id": "hash"}}')
    return doctors


def _write_doctors(path: Path, doctors: Mapping[str, str]) -> None:
    """Atomic write, owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".doctors-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"doctors": dict(sorted(doctors.items()))}, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_doctor(path: Path, doctor_id: str, password: str, **hash_options: int) -> None:
    if not isinstance(doctor_id, str) or not DOCTOR_ID_RE.fullmatch(doctor_id):
        raise ValueError("doctor id must be 1-64 characters from A-Z a-z 0-9 _ . @ -")
    doctors = _read_doctors(path, allow_missing=True)
    doctors[doctor_id] = hash_password(password, **hash_options)
    _write_doctors(path, doctors)


def remove_doctor(path: Path, doctor_id: str) -> bool:
    doctors = _read_doctors(path, allow_missing=True)
    if doctor_id not in doctors:
        return False
    del doctors[doctor_id]
    _write_doctors(path, doctors)
    return True


def main(argv: Sequence[str] | None = None, *, getpass_fn: Callable[[str], str] = getpass.getpass,
         out: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m core.auth", description="Manage doctor accounts.")
    parser.add_argument("--file", type=Path, default=None, help="accounts file (default: RAFIQ_DOCTORS_FILE or data/doctors.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("add", help="add a doctor or reset their password").add_argument("doctor_id")
    sub.add_parser("remove", help="remove a doctor").add_argument("doctor_id")
    sub.add_parser("list", help="list doctor ids")
    args = parser.parse_args(argv)
    try:
        path = args.file or default_doctors_path()
        if args.command == "list":
            for doctor_id in sorted(_read_doctors(path, allow_missing=True)):
                out(doctor_id)
        elif args.command == "remove":
            out("removed" if remove_doctor(path, args.doctor_id) else "no such doctor")
        else:
            password = getpass_fn("Password: ")
            if password != getpass_fn("Repeat password: "):
                out("passwords do not match")
                return 1
            add_doctor(path, args.doctor_id, password)
            out(f"saved {args.doctor_id}")
    except (ValueError, OSError) as exc:  # AuthConfigError is a ValueError
        out(f"error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
