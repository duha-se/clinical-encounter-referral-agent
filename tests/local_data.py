"""Local datasets that are not in git, and the one rule tests use for them.

Audio recordings and generated medical data are never committed (see transcription/CHECKPOINT_NOTES.md,
"Local datasets"), so a fresh clone does not have them. A test that reads one calls `require(<dataset>)`:

* the dataset is ABSENT (none of its folders exist): the test is SKIPPED, with the way to obtain it;
* the dataset is PARTLY present (some folders exist, others do not): the test FAILS; that is a broken copy, not a
  missing one;
* the dataset is present: nothing is skipped; a missing or wrong file inside it fails the test as usual.

On a machine that holds the data, set RAFIQ_REQUIRE_LOCAL_DATA=1: then an absent dataset FAILS instead of skipping,
so a skip can never hide a real failure there.
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_AUDIO = ROOT / "data" / "sample_audio"
TRANSCRIPTS = ROOT / "data" / "transcripts"
HOW_TO = "see transcription/CHECKPOINT_NOTES.md, 'Local datasets'"

DATASETS: dict[str, tuple[list[Path], str]] = {
    "arabic_visits": (
        [SAMPLE_AUDIO / f"visit_00{i}" for i in (1, 2, 3)],
        "Arabic synthetic visits visit_001-003 (audio, references, stored Whisper outputs); kept locally, "
        "shared by Person 1 on request"),
    "arabic_transcripts": (
        [TRANSCRIPTS / "visit_002"],
        "stored visit_002 transcripts (data/transcripts/visit_002); kept locally, shared by Person 1 on request"),
    "english_visits": (
        [SAMPLE_AUDIO / f"visit_{i:03d}" for i in range(4, 12)],
        "PriMock57 visits visit_004-011 (CC BY 4.0); rebuild with transcription/prepare_primock.py"),
    "e2e_knee": (
        [SAMPLE_AUDIO / "arabic_synthetic" / "e2e_knee_01"],
        "synthetic Arabic end-to-end visit; rebuild with transcription/prepare_knee_e2e_scenario.py, "
        "transcription/synthesize_arabic_tts.py --scenario e2e_knee_01 and transcription/benchmark_models.py "
        "--model turbo --device mps --visit-dir data/sample_audio/arabic_synthetic/e2e_knee_01"),
    "hebrew_scenarios": (
        [SAMPLE_AUDIO / "hebrew_synthetic" / f"scenario_0{i}" for i in range(1, 6)],
        "synthetic Hebrew scenarios (text); rebuild with transcription/prepare_hebrew_scenarios.py"),
}


def require(name: str) -> None:
    folders, how = DATASETS[name]
    present = [p for p in folders if p.is_dir()]
    if len(present) == len(folders):
        return
    if present:
        missing = [str(p.relative_to(ROOT)) for p in folders if not p.is_dir()]
        raise AssertionError(f"local dataset '{name}' is incomplete, missing {missing}")
    message = f"local dataset '{name}' not available: {how} ({HOW_TO})"
    if os.environ.get("RAFIQ_REQUIRE_LOCAL_DATA") == "1":
        raise AssertionError(message + "; RAFIQ_REQUIRE_LOCAL_DATA=1 forbids skipping")
    raise unittest.SkipTest(message)
