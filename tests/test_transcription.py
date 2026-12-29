"""Tests for the transcription engine (asr_engine.py) and transcript builder (transcribe.py).

Unit tests use mocked Whisper models and existing Whisper JSON outputs as
fixtures; they need no model. One integration test runs Whisper Turbo on
visit_002 (skipped if the checkpoint is not cached, or RAFIQ_SKIP_INTEGRATION=1).

Run:  .venv/bin/python -m unittest tests.test_transcription -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))
if str(ROOT) not in sys.path:  # for tests.local_data; appended so it shadows nothing
    sys.path.append(str(ROOT))
from tests.local_data import require  # noqa: E402

import asr_engine  # noqa: E402
from asr_engine import (  # noqa: E402
    ASRResult,
    AudioInputError,
    ConfigurationError,
    EngineConfig,
    LanguageDecision,
    ModelLoadError,
    TranscriptionError,
    WhisperEngine,
    checkpoint_path,
    clear_model_cache,
    load_audio,
    resolve_device,
)
from transcribe import (  # noqa: E402
    TranscriptValidationError,
    build_transcript,
    save_transcript,
    validate_transcript,
)

V1 = ROOT / "data" / "sample_audio" / "visit_001"
V2 = ROOT / "data" / "sample_audio" / "visit_002"


def load_fixture(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_wav(path: Path, seconds: float = 1.0, rate: int = 16000) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return path


def mock_whisper_result(text_segments=(("مرحبا دكتور", 0.0, 0.5), ("ما عندي حرارة", 0.5, 0.9))) -> dict:
    segs = []
    for i, (text, start, end) in enumerate(text_segments):
        words = text.split()
        step = (end - start) / len(words)
        segs.append({
            "id": i, "seek": 0, "start": start, "end": end, "text": " " + text, "tokens": [],
            "temperature": 0.0, "avg_logprob": -0.2, "compression_ratio": 1.1, "no_speech_prob": 0.01,
            "words": [{"word": " " + w, "start": start + k * step, "end": start + (k + 1) * step,
                       "probability": 0.9} for k, w in enumerate(words)]})
    return {"text": "".join(s["text"] for s in segs), "segments": segs, "language": "ar"}


def make_result(raw: dict, audio_path: Path, *, model="turbo", device="cpu",
                language=LanguageDecision("explicit", "ar")) -> ASRResult:
    return ASRResult(
        raw=raw, audio=load_audio(audio_path), language=language, model=model,
        device_requested="auto", device_used=device,
        decode_options=EngineConfig(model=model).decode_options(language.code),
        fallbacks=[], runtime_workarounds=[], model_cache_hit=False,
        load_seconds=1.0, transcribe_seconds=2.0)


class FakeModel:
    def __init__(self, device):
        self.device = device


# --------------------------------------------------------------------------- #
class ConfigTests(unittest.TestCase):
    def test_defaults_are_approved_decisions(self):
        c = EngineConfig()
        self.assertEqual((c.model, c.device, c.language, c.beam_size, c.best_of),
                         ("turbo", "auto", "auto", 5, 5))
        self.assertFalse(c.allow_download)

    def test_supported_models_and_languages(self):
        for model in ("turbo", "large-v3"):
            for lang in ("ar", "he", "en", "auto"):
                EngineConfig(model=model, language=lang)

    def test_rejects_unsupported_values(self):
        for kwargs in ({"model": "small"}, {"model": "large-v2"}, {"device": "cuda"},
                       {"language": "fr"}, {"language": "arabic"}, {"beam_size": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ConfigurationError):
                EngineConfig(**kwargs)

    def test_decode_options_match_benchmark(self):
        o = EngineConfig().decode_options("he")
        self.assertEqual(o["language"], "he")
        self.assertEqual((o["task"], o["fp16"], o["word_timestamps"], o["beam_size"], o["best_of"]),
                         ("transcribe", False, True, 5, 5))


class DeviceTests(unittest.TestCase):
    def test_auto_prefers_mps(self):
        with mock.patch.object(asr_engine, "mps_available", return_value=True):
            self.assertEqual(resolve_device("auto"), ("mps", None))

    def test_auto_without_mps_is_cpu_without_fallback(self):
        with mock.patch.object(asr_engine, "mps_available", return_value=False):
            self.assertEqual(resolve_device("auto"), ("cpu", None))

    def test_explicit_mps_unavailable_records_fallback(self):
        with mock.patch.object(asr_engine, "mps_available", return_value=False):
            device, fb = resolve_device("mps")
        self.assertEqual(device, "cpu")
        self.assertEqual((fb.stage, fb.from_device, fb.to_device), ("device_selection", "mps", "cpu"))

    def test_explicit_cpu(self):
        with mock.patch.object(asr_engine, "mps_available", return_value=True):
            self.assertEqual(resolve_device("cpu"), ("cpu", None))


class AudioInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file(self):
        with self.assertRaises(AudioInputError):
            load_audio(self.dir / "nope.wav")

    def test_directory(self):
        with self.assertRaises(AudioInputError):
            load_audio(self.dir)

    def test_zero_byte_file(self):
        p = self.dir / "empty.wav"
        p.touch()
        with self.assertRaises(AudioInputError):
            load_audio(p)

    def test_not_audio(self):
        p = self.dir / "fake.wav"
        p.write_text("this is not audio", encoding="utf-8")
        with self.assertRaises(AudioInputError):
            load_audio(p)

    def test_wav_without_samples(self):
        with self.assertRaises(AudioInputError):
            load_audio(write_wav(self.dir / "zero.wav", seconds=0))

    def test_valid_wav(self):
        a = load_audio(write_wav(self.dir / "ok.wav", seconds=1.5))
        self.assertAlmostEqual(a.duration_seconds, 1.5, places=2)
        self.assertEqual(len(a.sha256), 64)

    def test_engine_rejects_bad_audio_before_loading_model(self):
        load = mock.Mock()
        engine = WhisperEngine(EngineConfig(device="cpu", language="ar"), load_model_fn=load)
        with self.assertRaises(AudioInputError):
            engine.transcribe(self.dir / "missing.wav")
        load.assert_not_called()


class EngineTests(unittest.TestCase):
    """WhisperEngine with injected (mocked) model loading and transcription."""

    def setUp(self):
        clear_model_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.audio = write_wav(Path(self.tmp.name) / "a.wav", seconds=1.0)
        self.load = mock.Mock(side_effect=lambda name, device, download_root: FakeModel(device))
        self.trans = mock.Mock(side_effect=lambda model, audio, **opts: mock_whisper_result())

    def tearDown(self):
        clear_model_cache()
        self.tmp.cleanup()

    def engine(self, **cfg):
        return WhisperEngine(EngineConfig(**cfg), load_model_fn=self.load, transcribe_fn=self.trans,
                             detect_language_fn=lambda m, s: {"ar": 0.8, "he": 0.15, "en": 0.05})

    def test_explicit_language_and_settings_passed_to_whisper(self):
        r = self.engine(model="large-v3", device="cpu", language="he").transcribe(self.audio)
        _, kwargs = self.trans.call_args
        self.assertEqual(kwargs["language"], "he")
        self.assertFalse(kwargs["fp16"])
        self.assertTrue(kwargs["word_timestamps"])
        self.assertEqual((r.model, r.device_used, r.language.mode, r.language.code),
                         ("large-v3", "cpu", "explicit", "he"))
        self.assertEqual(r.runtime_workarounds, [])

    def test_auto_language_is_recording_level_and_restricted_to_supported(self):
        r = self.engine(device="cpu", language="auto").transcribe(self.audio)
        self.assertEqual((r.language.mode, r.language.code), ("auto", "ar"))
        self.assertEqual(set(r.language.detection_probabilities), {"ar", "he", "en"})
        eng = WhisperEngine(EngineConfig(device="cpu"), load_model_fn=self.load, transcribe_fn=self.trans,
                            detect_language_fn=lambda m, s: {"fa": 0.6, "ar": 0.3, "he": 0.1})
        r2 = eng.transcribe(self.audio)
        self.assertEqual((r2.language.code, r2.language.detected_outside_supported), ("ar", "fa"))

    def test_model_cache(self):
        e = self.engine(device="cpu", language="ar")
        first, second = e.transcribe(self.audio), e.transcribe(self.audio)
        self.assertEqual(self.load.call_count, 1)
        self.assertFalse(first.model_cache_hit)
        self.assertTrue(second.model_cache_hit)
        self.assertEqual(second.load_seconds, 0.0)

    def test_mps_used_with_workaround_when_available(self):
        with mock.patch.object(asr_engine, "mps_available", return_value=True), \
                mock.patch.object(asr_engine, "enable_mps_word_timestamps") as patch_fn, \
                mock.patch.object(asr_engine.torch.mps, "synchronize"):
            r = self.engine(device="auto", language="ar").transcribe(self.audio)
        self.assertEqual(r.device_used, "mps")
        patch_fn.assert_called_once()
        self.assertEqual(r.runtime_workarounds, [asr_engine.MPS_WORKAROUND])
        self.assertEqual(r.fallbacks, [])

    def test_mps_load_failure_falls_back_to_cpu(self):
        def load(name, device, download_root):
            if device == "mps":
                raise RuntimeError("MPS out of memory")
            return FakeModel(device)
        self.load.side_effect = load
        with mock.patch.object(asr_engine, "mps_available", return_value=True):
            r = self.engine(device="auto", language="ar").transcribe(self.audio)
        self.assertEqual(r.device_used, "cpu")
        self.assertEqual([(f.stage, f.from_device, f.to_device) for f in r.fallbacks],
                         [("model_load", "mps", "cpu")])
        self.assertIn("MPS out of memory", r.fallbacks[0].reason)

    def test_mps_transcription_failure_retries_on_cpu(self):
        def trans(model, audio, **opts):
            if model.device == "mps":
                raise TypeError("Cannot convert a MPS Tensor to float64")
            return mock_whisper_result()
        self.trans.side_effect = trans
        with mock.patch.object(asr_engine, "mps_available", return_value=True), \
                mock.patch.object(asr_engine.torch.mps, "synchronize"):
            r = self.engine(device="mps", language="ar").transcribe(self.audio)
        self.assertEqual(r.device_used, "cpu")
        self.assertEqual(r.fallbacks[0].stage, "transcription")

    def test_cpu_failure_raises(self):
        self.trans.side_effect = RuntimeError("boom")
        with self.assertRaises(TranscriptionError):
            self.engine(device="cpu", language="ar").transcribe(self.audio)

    def test_unexpected_whisper_output_raises(self):
        self.trans.side_effect = lambda model, audio, **o: {"text": "x"}
        with self.assertRaises(TranscriptionError):
            self.engine(device="cpu", language="ar").transcribe(self.audio)

    def test_missing_checkpoint_is_not_downloaded(self):
        with tempfile.TemporaryDirectory() as empty_cache:
            engine = WhisperEngine(EngineConfig(device="cpu", language="ar", download_root=empty_cache))
            with mock.patch.object(asr_engine.whisper, "load_model") as real_loader:
                engine._load_model_fn = real_loader  # same identity check as the default loader
                with self.assertRaises(ModelLoadError):
                    engine.transcribe(self.audio)
                real_loader.assert_not_called()


class BuildTranscriptTests(unittest.TestCase):
    """Builder on existing Whisper JSON outputs (fixtures) from the benchmark phase."""

    @classmethod
    def setUpClass(cls):
        require("arabic_visits")
        cls.raw = load_fixture(V2 / "whisper_turbo.json")
        cls.raw_before = copy.deepcopy(cls.raw)
        cls.t = build_transcript(make_result(cls.raw, V2 / "full_visit.wav", device="mps"),
                                 "visit_002", data_classification="synthetic")

    def test_fixture_transcript_is_valid(self):
        validate_transcript(self.t)

    def test_core_shared_fields_present(self):
        for s in self.t["segments"]:
            for key in ("id", "start", "end", "text", "lang", "corrected"):
                self.assertIn(key, s)

    def test_original_text_preserved(self):
        self.assertEqual(self.t["asr"]["raw_text"], self.raw["text"])
        for s, r in zip(self.t["segments"], self.raw["segments"]):
            self.assertEqual(s["original_text"], r["text"].strip())
            self.assertEqual(s["text"], s["original_text"])
            self.assertFalse(s["corrected"])
            self.assertNotIn("correction", s)
        self.assertEqual(self.raw, self.raw_before, "builder must not mutate Whisper output")

    def test_no_medical_correction(self):
        texts = " ".join(s["text"] for s in self.t["segments"])
        for misrecognized in ("البنسليم", "جثيان", "ميت فارمين"):
            self.assertIn(misrecognized, texts)

    def test_never_approved_automatically(self):
        self.assertEqual(self.t["review_status"], "pending_review")

    def test_stable_sequential_ids_and_timestamps(self):
        ids = [s["id"] for s in self.t["segments"]]
        self.assertEqual(ids, [f"seg_{i:04d}" for i in range(len(self.raw["segments"]))])
        rebuilt = build_transcript(make_result(self.raw, V2 / "full_visit.wav"), "visit_002")
        self.assertEqual(ids, [s["id"] for s in rebuilt["segments"]], "ids must be deterministic")
        for s, r in zip(self.t["segments"], self.raw["segments"]):
            self.assertAlmostEqual(s["start"], r["start"], places=3)
            self.assertAlmostEqual(s["end"], r["end"], places=3)
            self.assertEqual(len(s["words"]), len(r["words"]))

    def test_language_is_recording_level(self):
        self.assertEqual(self.t["language"]["scope"], "recording")
        self.assertTrue(all(s["lang"] == "ar" and s["lang_source"] == "explicit" for s in self.t["segments"]))

    def test_word_outside_segment_is_flagged_not_fixed(self):
        raw = load_fixture(V1 / "whisper_small.json")  # seg 21: word starts 0.15 s before segment
        t = build_transcript(make_result(raw, V1 / "full_visit.wav", model="turbo"), "visit_001")
        validate_transcript(t)
        seg = t["segments"][21]
        self.assertEqual([w["type"] for w in seg["warnings"]], ["word_timestamp_outside_segment"])
        self.assertEqual(seg["words"][0]["start"], round(raw["segments"][21]["words"][0]["start"], 3))

    def test_quality_and_fallback_flags(self):
        raw = mock_whisper_result()
        raw["segments"][1].update(temperature=0.4, compression_ratio=2.9, avg_logprob=-1.3)
        with tempfile.TemporaryDirectory() as d:
            t = build_transcript(make_result(raw, write_wav(Path(d) / "a.wav")), "enc_1")
        types = {w["type"] for w in t["segments"][1]["warnings"]}
        self.assertEqual(types, {"temperature_fallback", "whisper_quality_threshold_exceeded"})
        self.assertEqual(t["segments"][0]["warnings"], [])


class ValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        audio = write_wav(Path(cls.tmp.name) / "a.wav", seconds=1.0)
        cls.valid = build_transcript(make_result(mock_whisper_result(), audio), "enc_1")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def invalid(self, mutate):
        t = copy.deepcopy(self.valid)
        mutate(t)
        with self.assertRaises(TranscriptValidationError) as ctx:
            validate_transcript(t)
        return ctx.exception.problems

    def test_valid(self):
        validate_transcript(self.valid)

    def test_schema_missing_required_segment_field(self):
        self.invalid(lambda t: t["segments"][0].pop("lang"))

    def test_schema_rejects_unknown_status_and_language(self):
        self.invalid(lambda t: t.update(review_status="approved"))
        self.invalid(lambda t: t["segments"][0].update(lang="fr"))

    def test_schema_rejects_bad_segment_id(self):
        self.invalid(lambda t: t["segments"][0].update(id="1"))

    def test_corrected_requires_correction_metadata(self):
        self.invalid(lambda t: t["segments"][0].update(corrected=True, text="edited"))
        t = copy.deepcopy(self.valid)
        t["segments"][0].update(corrected=True, text="مرحبا يا دكتور",
                                correction={"edited_by": "clinician_demo", "edited_at": "2026-12-10T10:00:00+00:00"})
        validate_transcript(t)
        self.assertEqual(t["segments"][0]["original_text"], "مرحبا دكتور")

    def test_text_changed_without_corrected_flag(self):
        problems = self.invalid(lambda t: t["segments"][0].update(text="changed"))
        self.assertTrue(any("corrected=false" in p for p in problems))

    def test_end_before_start(self):
        self.invalid(lambda t: t["segments"][0].update(start=0.6, end=0.2))

    def test_beyond_audio_duration(self):
        self.invalid(lambda t: t["segments"][1].update(end=5.0))

    def test_overlap_and_order(self):
        self.invalid(lambda t: t["segments"][1].update(start=0.3))
        self.invalid(lambda t: t["segments"].reverse())

    def test_duplicate_ids(self):
        problems = self.invalid(lambda t: t["segments"][1].update(id="seg_0000"))
        self.assertTrue(any("duplicate" in p for p in problems))

    def test_word_timestamp_errors(self):
        self.invalid(lambda t: t["segments"][0]["words"][0].update(start=0.3, end=0.1))
        self.invalid(lambda t: t["segments"][1]["words"][-1].update(end=3.0))

    def test_save_refuses_overwrite_and_round_trips(self):
        with tempfile.TemporaryDirectory() as d:
            p = save_transcript(self.valid, Path(d) / "t" / "transcript.json")
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), self.valid)
            with self.assertRaises(FileExistsError):
                save_transcript(self.valid, p)

    def test_save_refuses_invalid_transcript(self):
        t = copy.deepcopy(self.valid)
        t["review_status"] = "approved"
        with tempfile.TemporaryDirectory() as d, self.assertRaises(TranscriptValidationError):
            save_transcript(t, Path(d) / "x.json")
        self.assertFalse((Path(d) / "x.json").exists())


@unittest.skipIf(os.environ.get("RAFIQ_SKIP_INTEGRATION") == "1", "integration disabled")
@unittest.skipUnless(checkpoint_path("turbo", asr_engine.DEFAULT_DOWNLOAD_ROOT).is_file(),
                     "Whisper Turbo checkpoint not cached (tests never download)")
class IntegrationTest(unittest.TestCase):
    def test_turbo_auto_device_on_visit_002(self):
        require("arabic_visits")
        from transcribe import transcribe_file
        clear_model_cache()
        engine = WhisperEngine(EngineConfig(model="turbo", device="auto", language="ar"))
        t = transcribe_file(V2 / "full_visit.wav", "visit_002", engine=engine,
                            data_classification="synthetic")
        validate_transcript(t)
        self.assertEqual(t["review_status"], "pending_review")
        expected_device = "mps" if asr_engine.mps_available() else "cpu"
        self.assertEqual(t["asr"]["device_used"], expected_device)
        self.assertEqual(t["asr"]["fallbacks"], [])
        # Same settings as the benchmark -> same text as the stored benchmark output.
        bench = load_fixture(V2 / f"whisper_turbo{'_mps' if expected_device == 'mps' else ''}.json")
        self.assertEqual([s["original_text"] for s in t["segments"]],
                         [s["text"].strip() for s in bench["segments"]])
        self.assertEqual(t["asr"]["raw_text"], bench["text"])
        # Automatic language identification on the cached model (recording-level).
        model, _, hit, _ = engine.load(t["asr"]["device_used"], [])
        self.assertTrue(hit)
        decision = WhisperEngine(EngineConfig(language="auto")).decide_language(
            model, load_audio(V2 / "full_visit.wav"))
        self.assertEqual(decision.code, "ar")
        with tempfile.TemporaryDirectory() as d:
            save_transcript(t, Path(d) / "transcript.json")
        print(f"\n  integration: device={t['asr']['device_used']} segments={len(t['segments'])} "
              f"transcribe={t['asr']['timing']['transcribe_seconds']}s rtf={t['asr']['timing']['rtf']} "
              f"auto-lang p(ar)={decision.detection_probabilities['ar']}")


if __name__ == "__main__":
    unittest.main()
