"""Shared test base: temp audio root + audit DB, call-counting mock modules."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from core.audit_log import AuditLog
from core.auth import DoctorRegistry, Principal, hash_password
from core.orchestrator import Encounter, Orchestrator, OrchestratorConfig
from tests.fixtures import mock_note_drafter, mock_referral_service, mock_transcriber

FIXED = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
EID = "enc_001"
PASSWORD = "correct horse battery"
DOCTOR_IDS = ("dr_levi", "dr_fuzz", "dr_a", *(f"dr_{n}" for n in range(8)))
_HASHES = {doctor_id: hash_password(PASSWORD, n=2**10) for doctor_id in DOCTOR_IDS}  # computed once, cheap cost


class OrchestratorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.audio_root = self.root / "audio"
        self.audio_root.mkdir()
        (self.audio_root / "visit.wav").write_bytes(b"RIFF")
        self.audit = AuditLog(self.root / "audit.db", clock=lambda: FIXED)
        self.calls = {"transcriber": 0, "drafter": 0, "referrals": 0}
        self.registry = DoctorRegistry(_HASHES, secret=b"t" * 32, max_failures=10_000)
        self.dr = self.doctor("dr_levi")
        self.forged = Principal("dr_levi", int(time.time()) + 3600, "0" * 64)

    def doctor(self, doctor_id: str) -> Principal:
        return self.registry.authenticate(doctor_id, PASSWORD)

    def _counted(self, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any) -> Any:
            self.calls[name] += 1
            return fn(*args)
        return wrapper

    def build(self, *, transcriber=mock_transcriber, drafter=mock_note_drafter, referrals=mock_referral_service,
              extra=(), audit=None, max_retries=1, threshold=0.6, verifier=None,
              timeout=30.0, max_inflight=16) -> Orchestrator:
        return Orchestrator(
            transcriber=self._counted("transcriber", transcriber),
            note_drafter=self._counted("drafter", drafter),
            referral_service=self._counted("referrals", referrals),
            audit=audit or self.audit,
            config=OrchestratorConfig(self.audio_root, max_retries=max_retries, low_confidence_threshold=threshold,
                                      module_timeout_seconds=timeout, max_inflight_calls=max_inflight),
            verifier=verifier or self.registry,
            extra_guardrails=extra,
            clock=lambda: FIXED,
        )

    def started(self, orch: Orchestrator, eid: str = EID) -> Encounter:
        result = orch.start(eid, "visit.wav")
        self.assertTrue(result.ok, result.reasons)
        return result.encounter

    def drafted(self, orch: Orchestrator) -> Encounter:
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        return enc

    def approved(self, orch: Orchestrator) -> Encounter:
        enc = self.drafted(orch)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
        return enc

    def event_types(self, eid: str = EID) -> list[str]:
        return [e.event_type for e in self.audit.events(eid)]

    def audit_text(self) -> str:
        return json.dumps([e.details for e in self.audit.events()], ensure_ascii=False)
