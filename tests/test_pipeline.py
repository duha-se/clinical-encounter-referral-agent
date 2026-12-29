"""Tests for the end-to-end pipeline (transcription/pipeline.py) with an injected fake Whisper.

The fake engine returns the stored Whisper Turbo output of synthetic visit_002
for the real visit_002 audio, so validation, preprocessing, transcript building,
guardrails, validation and review preparation all run for real; only the model
inference is replaced. (A real-Whisper end-to-end run is in tests/test_app.py.)

Run:  .venv/bin/python -m unittest tests.test_pipeline -v
"""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

from asr_engine import EngineConfig, WhisperEngine, clear_model_cache  # noqa: E402
from tests.consent_helper import consented_encounter  # noqa: E402
from tests.local_data import require  # noqa: E402
from pipeline import STAGES, PipelineError, PipelineSettings, run_pipeline  # noqa: E402
from review import ReviewSession  # noqa: E402
from transcript_validation import validate_transcript  # noqa: E402

V2_AUDIO = ROOT / "data" / "sample_audio" / "visit_002" / "full_visit.wav"
V2_RAW_PATH = ROOT / "data" / "sample_audio" / "visit_002" / "whisper_turbo.json"


def v2_raw() -> dict:
    """The stored Whisper Turbo output of visit_002 (local data: the calling test is skipped in a fresh clone)."""
    require("arabic_visits")
    return json.loads(V2_RAW_PATH.read_text(encoding="utf-8"))


def fake_engine_factory(raw: dict | None = None, delay: float = 0.0, calls: list | None = None):
    """Engine factory whose 'model' returns a stored Whisper result (no model is loaded); default: visit_002."""
    if raw is None:
        raw = v2_raw()
    def transcribe(model, audio, **opts):
        if calls is not None:
            calls.append(("start", time.perf_counter()))
        time.sleep(delay)
        if calls is not None:
            calls.append(("end", time.perf_counter()))
        return json.loads(json.dumps(raw))

    def factory(config: EngineConfig) -> WhisperEngine:
        return WhisperEngine(config, load_model_fn=lambda *a, **k: object(), transcribe_fn=transcribe,
                             detect_language_fn=lambda m, s: {"ar": 0.99, "he": 0.005, "en": 0.005})
    return factory


class PipelineTests(unittest.TestCase):
    def setUp(self):
        require("arabic_visits")  # the visit_002 audio and its stored Whisper output
        clear_model_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        clear_model_cache()
        self.tmp.cleanup()

    def test_full_pipeline_stages_and_outputs(self):
        enc = consented_encounter(self.base)
        stages = []
        result = run_pipeline(enc, V2_AUDIO, source_kind="upload", display_name="visit.wav",
                              settings=PipelineSettings(language="ar"), engine_factory=fake_engine_factory(),
                              progress=lambda st, info: stages.append(st))
        ordered = [s for i, s in enumerate(stages) if i == 0 or s != stages[i - 1]]
        self.assertEqual(ordered, [*STAGES, "done"])
        self.assertEqual((result.segments, result.warnings), (20, 34))  # 34: no warning is lost by joining
        for path in (enc.transcript, enc.transcript_with_warnings):
            validate_transcript(json.loads(path.read_text(encoding="utf-8")))
        t = json.loads(enc.transcript_with_warnings.read_text(encoding="utf-8"))
        self.assertEqual(t["review_status"], "pending_review")      # never approved by the pipeline
        self.assertEqual(t["encounter_id"], enc.id)
        meta = enc.read_metadata()
        self.assertEqual((meta["status"], meta["audio"]["source"]), ("ready_for_review", "upload"))
        self.assertEqual(len(ReviewSession.from_file(enc.transcript_with_warnings).segments), 20)
        self.assertEqual([s["text"] for s in t["segmentation"]["whisper_segments"]], [s["text"] for s in v2_raw()["segments"]])

    def test_invalid_audio_fails_cleanly_and_is_recorded(self):
        bad = self.base / "bad.wav"
        bad.write_text("not audio", encoding="utf-8")
        enc = consented_encounter(self.base)
        with self.assertRaises(PipelineError) as ctx:
            run_pipeline(enc, bad, source_kind="upload", engine_factory=fake_engine_factory())
        self.assertEqual((ctx.exception.stage, ctx.exception.code), ("validate", "unreadable"))
        meta = enc.read_metadata()
        self.assertEqual((meta["status"], meta["stage"], meta["error"]["code"]), ("failed", "validate", "unreadable"))
        self.assertTrue(enc.root.is_dir())                            # nothing deleted

    def test_no_speech_is_a_clear_error(self):
        enc = consented_encounter(self.base)
        empty = {"text": "", "segments": [], "language": "ar"}
        with self.assertRaises(PipelineError) as ctx:
            run_pipeline(enc, V2_AUDIO, source_kind="upload", engine_factory=fake_engine_factory(empty))
        self.assertEqual((ctx.exception.stage, ctx.exception.code), ("transcribe", "no_speech"))
        self.assertEqual(enc.read_metadata()["error"]["code"], "no_speech")

    def test_invalid_settings_rejected_before_work(self):
        enc = consented_encounter(self.base)
        with self.assertRaises(PipelineError):
            run_pipeline(enc, V2_AUDIO, source_kind="upload", settings=PipelineSettings(model="small"),
                         engine_factory=fake_engine_factory())
        self.assertIsNone(enc.original_audio())                       # no audio work was done

    def test_whisper_is_serialized_across_concurrent_runs(self):
        calls, waits, errors = [], [], []

        def run():
            try:
                enc = consented_encounter(self.base)
                run_pipeline(enc, V2_AUDIO, source_kind="upload", engine_factory=fake_engine_factory(delay=0.6, calls=calls),
                             progress=lambda st, info: waits.append(info.get("waiting")) if st == "transcribe" else None)
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)
        threads = [threading.Thread(target=run) for _ in range(2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        starts = sorted(t for k, t in calls if k == "start")
        ends = sorted(t for k, t in calls if k == "end")
        self.assertGreaterEqual(starts[1], ends[0] - 0.01)            # second inference began after the first ended
        self.assertIn(True, waits)                                    # the waiting run was told it is waiting


if __name__ == "__main__":
    unittest.main()
