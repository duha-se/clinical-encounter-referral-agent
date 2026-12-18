"""Shared test base: temp audio root + audit DB, call-counting mock modules."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from core.audit_log import AuditLog
from core.orchestrator import Encounter, Orchestrator, OrchestratorConfig
from tests.fixtures import mock_note_drafter, mock_referral_service, mock_transcriber

FIXED = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
EID = "enc_001"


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
        self.dr = "dr_levi"  # the decided_by label used by most tests

    @staticmethod
    def doctor(doctor_id: str) -> str:
        return doctor_id

    def _counted(self, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any) -> Any:
            self.calls[name] += 1
            return fn(*args)
        return wrapper

    def build(self, *, transcriber=mock_transcriber, drafter=mock_note_drafter, referrals=mock_referral_service,
              extra=(), audit=None, max_retries=1, threshold=0.6,
              timeout=30.0, max_inflight=16) -> Orchestrator:
        return Orchestrator(
            transcriber=self._counted("transcriber", transcriber),
            note_drafter=self._counted("drafter", drafter),
            referral_service=self._counted("referrals", referrals),
            audit=audit or self.audit,
            config=OrchestratorConfig(self.audio_root, max_retries=max_retries, low_confidence_threshold=threshold,
                                      module_timeout_seconds=timeout, max_inflight_calls=max_inflight),
            extra_guardrails=extra,
            clock=lambda: FIXED,
        )

    def started(self, orch: Orchestrator, eid: str = EID) -> Encounter:
        result = orch.start(eid, "visit.wav", consent=True, recorded_by=self.dr)
        self.assertTrue(result.ok, result.reasons)
        return result.encounter

    def drafted(self, orch: Orchestrator) -> Encounter:
        enc = self.started(orch)
        self.assertTrue(orch.draft_note(enc).ok)
        return enc

    def reviewed(self, orch: Orchestrator) -> Encounter:
        """Drafted, with the doctor's decision on every suggestion (the demo note has one: statement 2)."""
        enc = self.drafted(orch)
        for section in enc.note["sections"]:
            for st in section["statements"]:
                if st["kind"] == "suggestion":
                    self.assertTrue(orch.review_suggestion(enc, st["id"], "accepted", self.dr).ok)
        return enc

    def approved(self, orch: Orchestrator) -> Encounter:
        enc = self.reviewed(orch)
        self.assertTrue(orch.decide_note(enc, "approved", self.dr).ok)
        return enc

    def event_types(self, eid: str = EID) -> list[str]:
        return [e.event_type for e in self.audit.events(eid)]

    def audit_text(self) -> str:
        return json.dumps([e.details for e in self.audit.events()], ensure_ascii=False)
