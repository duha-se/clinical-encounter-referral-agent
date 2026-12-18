"""Tests for audio intake (transcription/recorder.py) and encounter folders (encounter.py).

Format fixtures are FFmpeg conversions of an existing synthetic clip
(data/sample_audio/visit_002/01.wav) into a temporary folder; no new audio
scenarios are created. The original data files are only read.

Run:  .venv/bin/python -m unittest tests.test_recorder -v
"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "transcription"))
sys.path.insert(0, str(ROOT))

from encounter import Encounter, EncounterError  # noqa: E402
from tests.consent_helper import consented_encounter  # noqa: E402
from tests.local_data import require  # noqa: E402
from recorder import AudioLimits, AudioValidationError, analyze_wav, describe, ingest, probe  # noqa: E402

CLIP = ROOT / "data" / "sample_audio" / "visit_002" / "01.wav"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_wav(path: Path, samples: np.ndarray, rate: int = 16000) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(samples.astype("<i2").tobytes())
    return path


class FormatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls._files = None

    @property
    def files(self) -> dict:
        """Conversions of the visit_002 clip, made on first use (local data: skipped in a fresh clone)."""
        cls = type(self)
        if cls._files is None:
            require("arabic_visits")
            files = {"wav": CLIP}
            for ext in ("mp3", "m4a", "webm", "ogg"):
                out = cls.dir / f"clip.{ext}"
                subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(CLIP), str(out)], check=True)
                files[ext] = out
            cls._files = files
        return cls._files

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_supported_formats_detected_from_content(self):
        for ext, path in self.files.items():
            with self.subTest(ext=ext):
                pr = probe(path)
                self.assertEqual(pr.container, ext)
                self.assertGreater(pr.size_bytes, 0)

    def test_extension_is_not_trusted(self):
        disguised = self.dir / "really_mp3.wav"
        shutil.copy(self.files["mp3"], disguised)
        self.assertEqual(probe(disguised).container, "mp3")
        fake = self.dir / "not_audio.mp3"
        fake.write_text("this is a text file", encoding="utf-8")
        with self.assertRaises(AudioValidationError) as ctx:
            probe(fake)
        self.assertEqual(ctx.exception.code, "unreadable")

    def test_empty_and_missing(self):
        empty = self.dir / "empty.wav"
        empty.touch()
        for path, code in ((empty, "empty_file"), (self.dir / "nope.wav", "missing")):
            with self.subTest(code=code), self.assertRaises(AudioValidationError) as ctx:
                probe(path)
            self.assertEqual(ctx.exception.code, code)

    def test_corrupted_audio(self):
        corrupted = self.dir / "corrupted.mp3"
        corrupted.write_bytes(b"ID3" + bytes(range(256)) * 40)
        with self.assertRaises(AudioValidationError) as ctx:
            probe(corrupted)
        self.assertIn(ctx.exception.code, ("unreadable", "unsupported_format", "no_audio_stream"))

    def test_limits(self):
        require("arabic_visits")
        with self.assertRaises(AudioValidationError) as ctx:
            probe(CLIP, AudioLimits(max_bytes=1000))
        self.assertEqual(ctx.exception.code, "too_large")
        with self.assertRaises(AudioValidationError) as ctx:
            probe(CLIP, AudioLimits(max_duration_s=1.0))
        self.assertEqual(ctx.exception.code, "too_long")

    def test_describe_reports_duration(self):
        info = describe(self.files["m4a"])
        self.assertAlmostEqual(info["duration_s"], 2.79, delta=0.1)


class DatasetMetadataTests(unittest.TestCase):
    def test_visit_002_durations_match_the_audio(self):
        """The clips have a streaming WAV header (size 0xFFFFFFFF), which once produced 134217.728 s."""
        require("arabic_visits")
        folder = CLIP.parent
        meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
        for entry in [*meta["clips"], meta["full_visit"]]:
            with self.subTest(entry["file"]):
                self.assertEqual(sha(folder / entry["file"]), entry["sha256"])
                self.assertAlmostEqual(entry["duration_seconds"], analyze_wav(folder / entry["file"])["duration_s"], delta=0.001)


class FlacTests(unittest.TestCase):
    """FLAC was offered by the upload widget but rejected by the recorder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.enc = consented_encounter(self.dir / "encounters")

    @property
    def flac(self) -> Path:
        if not hasattr(self, "_flac"):
            self._flac = self.encode("clip.flac")
        return self._flac

    def encode(self, name, *args):
        require("arabic_visits")  # encodes the visit_002 clip
        out = self.dir / name
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(CLIP), *args, "-c:a", "flac", "-f", "flac",
                        str(out)], check=True)
        return out

    def samples(self, path):
        with wave.open(str(path), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 16000))
            return w.readframes(w.getnframes())

    def assertRejected(self, path, *codes):
        with self.assertRaises(AudioValidationError) as ctx:
            ingest(path, self.enc, source_kind="upload")
        self.assertIn(ctx.exception.code, codes)
        self.assertFalse(self.enc.processed_audio.exists())  # nothing that could be transcribed is left

    def test_valid_flac_is_decoded_losslessly(self):
        meta = ingest(self.flac, self.enc, source_kind="upload")
        self.assertEqual((meta["original"]["container"], meta["original"]["codec"]), ("flac", "flac"))
        self.assertEqual(self.samples(self.enc.processed_audio), self.samples(CLIP))
        self.assertEqual(sha(self.enc.original_audio()), sha(self.flac))

    def test_stereo_48k_flac_is_normalized(self):
        meta = ingest(self.encode("stereo.flac", "-ar", "48000", "-ac", "2"), self.enc, source_kind="upload")
        self.assertAlmostEqual(meta["processed"]["duration_s"], 2.79, delta=0.02)
        self.samples(self.enc.processed_audio)

    def test_content_decides_not_the_extension(self):
        hidden = shutil.copy(self.flac, self.dir / "really_flac.wav")
        self.assertEqual(probe(hidden).container, "flac")
        mp3 = self.dir / "clip.mp3"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(CLIP), str(mp3)], check=True)
        self.assertEqual(probe(shutil.copy(mp3, self.dir / "really_mp3.flac")).container, "mp3")

    def test_files_disguised_as_flac_are_rejected(self):
        text = self.dir / "text.flac"
        text.write_text("not audio", encoding="utf-8")
        header_only = self.dir / "header.flac"
        header_only.write_bytes(b"fLaC" + bytes(range(256)) * 40)
        for path in (text, header_only):
            with self.subTest(path.name):
                self.enc = consented_encounter(self.dir / "encounters")
                self.assertRejected(path, "unreadable", "unsupported_format", "no_audio_stream")

    def test_damaged_flac_is_rejected_not_shortened(self):
        data = self.flac.read_bytes()
        cut, garbled = self.dir / "cut.flac", self.dir / "garbled.flac"
        cut.write_bytes(data[:len(data) // 2])
        third, half = len(data) // 3, len(data) // 2
        garbled.write_bytes(data[:third] + bytes((i * 37) % 251 for i in range(half - third)) + data[half:])
        for path in (cut, garbled):
            with self.subTest(path.name):
                self.enc = consented_encounter(self.dir / "encounters")
                self.assertRejected(path, "unreadable")

    def test_upload_widget_offers_exactly_the_accepted_formats(self):
        sys.path.insert(0, str(ROOT))
        from i18n.loader import Translator
        from recorder import ACCEPTED_FORMATS
        from ui.review_screen import UPLOAD_TYPES
        self.assertEqual(sorted(UPLOAD_TYPES), sorted(ACCEPTED_FORMATS.values()))
        for lang in ("ar", "en", "he"):
            for key in ("review.upload_label", "review.err.unsupported_format"):
                for ext in UPLOAD_TYPES:
                    self.assertIn(ext, Translator(lang).t(key).lower(), (lang, key))


class DecodedContentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_digital_silence_rejected(self):
        with self.assertRaises(AudioValidationError) as ctx:
            analyze_wav(write_wav(self.dir / "silent.wav", np.zeros(16000)))
        self.assertEqual(ctx.exception.code, "silent")

    def test_no_samples_rejected(self):
        with self.assertRaises(AudioValidationError) as ctx:
            analyze_wav(write_wav(self.dir / "zero.wav", np.zeros(0)))
        self.assertEqual(ctx.exception.code, "no_samples")

    def test_too_short_rejected(self):
        tone = (np.sin(np.arange(1600) / 5) * 8000)
        with self.assertRaises(AudioValidationError) as ctx:
            analyze_wav(write_wav(self.dir / "short.wav", tone))
        self.assertEqual(ctx.exception.code, "too_short")

    def test_valid_clip(self):
        require("arabic_visits")
        info = analyze_wav(CLIP)
        self.assertAlmostEqual(info["duration_s"], 2.79, delta=0.01)
        self.assertGreater(info["peak"], 0)


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "encounters"

    @property
    def clip_hash(self) -> str:
        require("arabic_visits")
        return sha(CLIP)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ingest_preserves_original_and_converts(self):
        require("arabic_visits")
        enc = consented_encounter(self.base)
        meta = ingest(CLIP, enc, source_kind="upload", display_name="01.wav")
        original = enc.root / meta["original"]["file"]
        self.assertEqual(original.read_bytes(), CLIP.read_bytes())   # byte-for-byte
        self.assertEqual(meta["original"]["sha256"], self.clip_hash)
        self.assertEqual(original.stat().st_mode & 0o222, 0)          # read-only
        with wave.open(str(enc.processed_audio)) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 16000))
        self.assertEqual(meta["processed"]["sha256"], sha(enc.processed_audio))
        self.assertEqual(enc.read_metadata()["status"], "audio_ready")
        self.assertEqual(sha(CLIP), self.clip_hash)                   # source untouched

    def test_never_overwrites(self):
        require("arabic_visits")
        enc = consented_encounter(self.base)
        ingest(CLIP, enc, source_kind="upload")
        with self.assertRaises(FileExistsError):
            ingest(CLIP, enc, source_kind="upload")

    def test_converts_compressed_formats(self):
        require("arabic_visits")
        with tempfile.TemporaryDirectory() as d:
            webm = Path(d) / "rec.webm"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(CLIP), str(webm)], check=True)
            enc = consented_encounter(self.base, "microphone")
            meta = ingest(webm, enc, source_kind="microphone")
            self.assertEqual(meta["original"]["container"], "webm")
            self.assertTrue((enc.root / "original.webm").is_file())
            self.assertAlmostEqual(meta["processed"]["duration_s"], 2.79, delta=0.1)

    def test_rejected_audio_leaves_no_processed_file(self):
        with tempfile.TemporaryDirectory() as d:
            silent = write_wav(Path(d) / "silent.wav", np.zeros(16000))
            enc = consented_encounter(self.base)
            with self.assertRaises(AudioValidationError):
                ingest(silent, enc, source_kind="upload")
            self.assertFalse(enc.processed_audio.exists())
            self.assertTrue((enc.root / "original.wav").exists())      # the original is still preserved


class EncounterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "encounters"

    def tearDown(self):
        self.tmp.cleanup()

    def test_unique_identifiers_and_folders(self):
        ids = {Encounter.create(self.base).id for _ in range(25)}
        self.assertEqual(len(ids), 25)
        self.assertEqual(len([p for p in self.base.iterdir() if p.is_dir()]), 25)

    def test_recordings_protected_from_git(self):
        Encounter.create(self.base)
        self.assertIn("*", (self.base / ".gitignore").read_text())

    def test_open_rejects_invalid_or_traversal_ids(self):
        enc = Encounter.create(self.base)
        self.assertEqual(Encounter.open(enc.id, self.base).root, enc.root)
        for bad in ("../etc", "encounter_x", enc.id + "/..", "", "encounter_20260101T000000Z_00000000"):
            with self.subTest(bad=bad), self.assertRaises(EncounterError):
                Encounter.open(bad, self.base)

    def test_metadata_update_is_atomic_and_merged(self):
        enc = Encounter.create(self.base)
        enc.update_metadata(status="processing", x=1)
        enc.update_metadata(y=2)
        m = enc.read_metadata()
        self.assertEqual((m["status"], m["x"], m["y"], m["encounter_id"]), ("processing", 1, 2, enc.id))
        self.assertEqual([p.name for p in enc.root.glob(".metadata.*")], [])  # no temp files left


if __name__ == "__main__":
    unittest.main()
