"""Tests for core.auth: hashing, throttling, principals, accounts file and CLI."""
from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from core import auth
from core.auth import AuthConfigError, AuthError, DoctorRegistry, LockedOut, Principal, hash_password, verify_password

PW = "correct horse battery"
FAST = {"n": 2**10}  # cheap scrypt for tests


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def registry(clock=None, **options):
    options.setdefault("secret", b"s" * 32)
    return DoctorRegistry({"dr_levi": hash_password(PW, **FAST), "dr_khoury": hash_password("another long passphrase", **FAST)},
                          clock=clock or Clock(), **options)


class PasswordHashingTests(unittest.TestCase):
    def test_roundtrip_unicode_and_salting(self):
        for pw in (PW, "كلمة سر طويلة جداً", "סיסמה ארוכה מאוד!!", "p" * 256):
            with self.subTest(pw[:6]):
                stored = hash_password(pw, **FAST)
                self.assertTrue(verify_password(pw, stored))
                self.assertFalse(verify_password(pw + "x", stored))
        self.assertNotEqual(hash_password(PW, **FAST), hash_password(PW, **FAST))  # random salt

    def test_weak_or_invalid_passwords_rejected_at_creation(self):
        for bad in ("short", "", "x" * 257, None, 12345678901, "\ud800" * 12):
            with self.subTest(repr(bad)[:15]), self.assertRaises(ValueError):
                hash_password(bad, **FAST)  # type: ignore[arg-type]

    def test_unsupported_cost_parameters_rejected(self):
        for kwargs in ({"n": 2**9}, {"n": 2**16}, {"n": 1000}, {"r": 0}, {"r": 17}, {"p": 0}, {"p": 5}):
            with self.subTest(kwargs), self.assertRaises(ValueError):
                hash_password(PW, **{**FAST, **kwargs})

    def test_verify_never_raises_and_fails_closed(self):
        stored = hash_password(PW, **FAST)
        for pw in (None, 5, b"bytes", ["x"], "x" * 100_000, "\ud800"):
            with self.subTest(repr(pw)[:15]):
                self.assertFalse(verify_password(pw, stored))
        for bad in (None, "", "plain", "scrypt$1$2$3$4", stored.replace("scrypt", "md5"), stored + "$x",
                    stored.replace("$1024$", "$99999999$"), "scrypt$1024$8$1$!!!$!!!", "x" * 1000):
            with self.subTest(repr(bad)[:15]):
                self.assertFalse(verify_password(PW, bad))


class AuthenticateTests(unittest.TestCase):
    def test_success_returns_verifiable_principal(self):
        reg = registry()
        principal = reg.authenticate("dr_levi", PW)
        self.assertEqual(principal.doctor_id, "dr_levi")
        self.assertTrue(reg.verify(principal))
        self.assertNotIn(principal.token, repr(principal))

    def test_failures_are_indistinguishable(self):
        reg = registry()
        errors = []
        for doctor_id, pw in (("dr_levi", "wrong password!!"), ("nobody", PW), (None, PW), ("dr_levi", None), ("", ""), ("dr_levi\n", PW)):
            with self.subTest((doctor_id, pw)), self.assertRaises(AuthError) as ctx:
                reg.authenticate(doctor_id, pw)
            errors.append((type(ctx.exception), str(ctx.exception)))
        self.assertEqual(len(set(errors)), 1)

    def test_lockout_after_repeated_failures_and_expiry(self):
        clock = Clock()
        reg = registry(clock, max_failures=3, lockout_seconds=60)
        for _ in range(3):
            with self.assertRaises(AuthError):
                reg.authenticate("dr_levi", "wrong password!!")
        with self.assertRaises(LockedOut) as ctx:  # even the right password is refused while locked
            reg.authenticate("dr_levi", PW)
        self.assertEqual(ctx.exception.retry_after, 60)
        reg.authenticate("dr_khoury", "another long passphrase")  # other doctors unaffected
        clock.now += 61
        self.assertTrue(reg.verify(reg.authenticate("dr_levi", PW)))

    def test_success_resets_failure_count(self):
        reg = registry(max_failures=3)
        for _ in range(2):
            with self.assertRaises(AuthError):
                reg.authenticate("dr_levi", "wrong password!!")
        reg.authenticate("dr_levi", PW)
        for _ in range(2):
            with self.assertRaises(AuthError):
                reg.authenticate("dr_levi", "wrong password!!")
        reg.authenticate("dr_levi", PW)  # would be locked if the counter had not reset

    def test_old_failures_age_out_of_the_window(self):
        clock = Clock()
        reg = registry(clock, max_failures=3, lockout_seconds=60)
        for _ in range(2):
            with self.assertRaises(AuthError):
                reg.authenticate("dr_levi", "wrong password!!")
        clock.now += 61
        with self.assertRaises(AuthError):
            reg.authenticate("dr_levi", "wrong password!!")
        reg.authenticate("dr_levi", PW)

    def test_unknown_ids_share_one_bucket_and_do_not_lock_real_doctors(self):
        reg = registry(max_failures=3)
        for i in range(3):
            with self.assertRaises(AuthError):
                reg.authenticate(f"ghost{i}", PW)
        with self.assertRaises(LockedOut):
            reg.authenticate("another_ghost", PW)
        self.assertEqual(len(reg._failures) + len(reg._locked_until), 1)  # bounded memory
        reg.authenticate("dr_levi", PW)

    def test_revoked_doctor_cannot_log_in_or_use_old_principals(self):
        reg = registry()
        principal = reg.authenticate("dr_levi", PW)
        reg.revoke("dr_levi")
        self.assertFalse(reg.verify(principal))
        with self.assertRaises(AuthError):
            reg.authenticate("dr_levi", PW)

    def test_parallel_logins_are_safe(self):
        reg = registry(max_failures=1000)
        errors: list[Exception] = []

        def work():
            try:
                for _ in range(5):
                    self.assertTrue(reg.verify(reg.authenticate("dr_levi", PW)))
                    with self.assertRaises(AuthError):
                        reg.authenticate("dr_levi", "wrong password!!")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=work) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])


class PrincipalVerificationTests(unittest.TestCase):
    def test_tampering_expiry_and_foreign_registries(self):
        clock = Clock()
        reg = registry(clock, session_ttl=100)
        good = reg.authenticate("dr_levi", PW)
        other = registry(secret=b"x" * 32).authenticate("dr_levi", PW)
        cases = {
            "other doctor id": replace(good, doctor_id="dr_khoury"),
            "extended expiry": replace(good, expires_at=good.expires_at + 10_000),
            "wrong token": replace(good, token="0" * 64),
            "empty token": replace(good, token=""),
            "bad id chars": Principal("dr|levi", good.expires_at, good.token),
            "bool expiry": Principal("dr_levi", True, good.token),  # type: ignore[arg-type]
            "float expiry": Principal("dr_levi", float(good.expires_at), good.token),  # type: ignore[arg-type]
            "token not str": Principal("dr_levi", good.expires_at, None),  # type: ignore[arg-type]
            "other registry": other,
            "plain string": "dr_levi",
            "dict": {"doctor_id": "dr_levi"},
            "none": None,
        }
        for label, candidate in cases.items():
            with self.subTest(label):
                self.assertFalse(reg.verify(candidate))
        self.assertTrue(reg.verify(good))
        clock.now += 101
        self.assertFalse(reg.verify(good))  # expired

    def test_principal_is_immutable(self):
        principal = registry().authenticate("dr_levi", PW)
        with self.assertRaises(Exception):
            principal.doctor_id = "dr_khoury"  # type: ignore[misc]


class RegistryConfigTests(unittest.TestCase):
    def test_invalid_configuration_rejected(self):
        good = hash_password(PW, **FAST)
        bad_cases = [
            lambda: DoctorRegistry({"bad id": good}, secret=b"s" * 32),
            lambda: DoctorRegistry({"dr": "not-a-hash"}, secret=b"s" * 32),
            lambda: DoctorRegistry({"dr": good}, secret=b"short"),
            lambda: DoctorRegistry({"dr": good}, secret="x" * 40),  # type: ignore[arg-type]
            lambda: DoctorRegistry([("dr", good)], secret=b"s" * 32),  # type: ignore[arg-type]
            lambda: DoctorRegistry({"dr": good}, secret=b"s" * 32, max_failures=0),
            lambda: DoctorRegistry({"dr": good}, secret=b"s" * 32, session_ttl=True),
            lambda: DoctorRegistry({"dr": good}, secret=b"s" * 32, lockout_seconds=1.5),  # type: ignore[arg-type]
        ]
        for i, make in enumerate(bad_cases):
            with self.subTest(i), self.assertRaises(AuthConfigError):
                make()

    def test_secret_from_environment(self):
        with mock.patch.dict(os.environ, {"RAFIQ_AUTH_SECRET": "e" * 40}):
            reg = DoctorRegistry({"dr_levi": hash_password(PW, **FAST)})
            clone = DoctorRegistry({"dr_levi": hash_password(PW, **FAST)})
            self.assertTrue(clone.verify(reg.authenticate("dr_levi", PW)))  # same secret, same signatures
        with mock.patch.dict(os.environ, {"RAFIQ_AUTH_SECRET": "short"}), self.assertRaises(AuthConfigError):
            DoctorRegistry({})

    def test_random_secret_per_process_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RAFIQ_AUTH_SECRET", None)
            a, b = DoctorRegistry({"dr_levi": hash_password(PW, **FAST)}), DoctorRegistry({"dr_levi": hash_password(PW, **FAST)})
            self.assertFalse(b.verify(a.authenticate("dr_levi", PW)))

    def test_empty_registry_rejects_everything(self):
        reg = DoctorRegistry({}, secret=b"s" * 32)
        self.assertFalse(reg.has_doctors)
        with self.assertRaises(AuthError):
            reg.authenticate("dr_levi", PW)


class AccountsFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "doctors.json"

    def test_add_list_remove_and_login_from_file(self):
        auth.add_doctor(self.path, "dr_levi", PW, **FAST)
        auth.add_doctor(self.path, "dr_khoury", "another long passphrase", **FAST)
        self.assertEqual(sorted(json.loads(self.path.read_text())["doctors"]), ["dr_khoury", "dr_levi"])
        reg = DoctorRegistry.from_file(self.path, secret=b"s" * 32)
        self.assertTrue(reg.verify(reg.authenticate("dr_levi", PW)))
        self.assertTrue(auth.remove_doctor(self.path, "dr_levi"))
        self.assertFalse(auth.remove_doctor(self.path, "dr_levi"))
        self.assertFalse(DoctorRegistry.from_file(self.path, secret=b"s" * 32)._doctors.get("dr_levi"))

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_file_is_owner_only_and_no_temp_files_left(self):
        auth.add_doctor(self.path, "dr_levi", PW, **FAST)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["doctors.json"])

    def test_password_reset_replaces_hash(self):
        auth.add_doctor(self.path, "dr_levi", PW, **FAST)
        auth.add_doctor(self.path, "dr_levi", "a brand new password", **FAST)
        reg = DoctorRegistry.from_file(self.path, secret=b"s" * 32)
        reg.authenticate("dr_levi", "a brand new password")
        with self.assertRaises(AuthError):
            reg.authenticate("dr_levi", PW)

    def test_invalid_add_requests(self):
        for doctor_id in ("bad id", "", "x" * 65, "dr\n", None):
            with self.subTest(repr(doctor_id)), self.assertRaises(ValueError):
                auth.add_doctor(self.path, doctor_id, PW, **FAST)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            auth.add_doctor(self.path, "dr_levi", "short", **FAST)
        self.assertFalse(self.path.exists())

    def test_bad_files_are_rejected(self):
        good = hash_password(PW, **FAST)
        contents = {
            "invalid json": "{nope",
            "duplicate ids": '{"doctors": {"a": "x", "a": "y"}}',
            "root list": "[]",
            "missing key": "{}",
            "doctors list": '{"doctors": []}',
            "bad id": json.dumps({"doctors": {"bad id": good}}),
            "bad hash": json.dumps({"doctors": {"dr": "plain-text-password"}}),
            "too large": " " * 200_000,
        }
        for label, text in contents.items():
            with self.subTest(label):
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaises(AuthConfigError):
                    DoctorRegistry.from_file(self.path, secret=b"s" * 32)

    def test_missing_file(self):
        with self.assertRaises(AuthConfigError):
            DoctorRegistry.from_file(self.path)
        self.assertFalse(DoctorRegistry.from_file(self.path, allow_missing=True, secret=b"s" * 32).has_doctors)

    def test_default_path_validation(self):
        with mock.patch.dict(os.environ, {"RAFIQ_DOCTORS_FILE": "relative/accounts.txt"}), self.assertRaises(AuthConfigError):
            auth.default_doctors_path()
        with mock.patch.dict(os.environ, {"RAFIQ_DOCTORS_FILE": "/tmp/x.json"}):
            self.assertEqual(auth.default_doctors_path(), Path("/tmp/x.json").resolve())


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "doctors.json"
        self.out: list[str] = []

    def run_cli(self, *argv, passwords=()):
        answers = iter(passwords)
        patcher = mock.patch.object(auth, "hash_password", lambda pw, **kw: hash_password(pw, **FAST))
        with patcher:
            return auth.main(["--file", str(self.path), *argv], getpass_fn=lambda prompt: next(answers), out=self.out.append)

    def test_add_list_remove(self):
        self.assertEqual(self.run_cli("add", "dr_levi", passwords=(PW, PW)), 0)
        self.assertEqual(self.run_cli("list"), 0)
        self.assertEqual(self.out[-1], "dr_levi")
        self.assertEqual(self.run_cli("remove", "dr_levi"), 0)
        self.assertEqual(self.run_cli("remove", "dr_levi"), 0)
        self.assertEqual(self.out[-2:], ["removed", "no such doctor"])

    def test_mismatch_weak_password_and_bad_id_fail_without_writing(self):
        self.assertEqual(self.run_cli("add", "dr_levi", passwords=(PW, PW + "x")), 1)
        self.assertEqual(self.run_cli("add", "dr_levi", passwords=("short", "short")), 1)
        self.assertEqual(self.run_cli("add", "bad id", passwords=(PW, PW)), 1)
        self.assertFalse(self.path.exists())
        self.assertTrue(all(line.startswith(("passwords", "error")) for line in self.out))
        self.assertNotIn(PW, " ".join(self.out))

    def test_missing_subcommand_exits(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            auth.main([], out=self.out.append)


if __name__ == "__main__":
    unittest.main()
