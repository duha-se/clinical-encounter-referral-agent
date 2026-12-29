"""Test setup only: the consent step that a clinician performs on the screen."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transcription"))

import consent  # noqa: E402
from encounter import Encounter  # noqa: E402


def consented_encounter(base, source: str = "upload") -> Encounter:
    enc = Encounter.create(base)
    consent.grant(enc, recorded_by="dr_test", source=source, language="ar", session_key="test-session")
    return enc
