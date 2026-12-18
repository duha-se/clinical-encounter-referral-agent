"""Speech recognition engine for Rafiq (openai-whisper).

Responsibilities:
  * validate configuration (model, device, language)
  * decode and validate the audio file
  * pick the device (auto: MPS when available, otherwise CPU)
  * load models once per (model, device) and reuse them (in-process cache)
  * run Whisper with the evaluated settings: FP32, beam 5, word timestamps
  * fall back from MPS to CPU on failure and RECORD the fallback
  * return Whisper's raw result untouched, plus run metadata

This module does not interpret, correct or post-process the text. Turning the raw
result into transcript.json is transcribe.py's job.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import torch
import whisper

sys.path.insert(0, str(Path(__file__).resolve().parent))
# Reuse the MPS word-timestamp workaround validated during benchmarking.
from benchmark_models import enable_mps_word_timestamps  # noqa: E402

log = logging.getLogger(__name__)

SUPPORTED_MODELS = ("turbo", "large-v3")
SUPPORTED_DEVICES = ("auto", "mps", "cpu")
SUPPORTED_LANGUAGES = ("ar", "he", "en")
AUTO_LANGUAGE = "auto"
SAMPLE_RATE = whisper.audio.SAMPLE_RATE  # 16000
MPS_WORKAROUND = "whisper.timing.dtw patched to move tensor to CPU before float64 cast"
DEFAULT_DOWNLOAD_ROOT = os.path.expanduser("~/.cache/whisper")


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class ASRError(Exception):
    """Base class for engine errors."""


class ConfigurationError(ASRError, ValueError):
    """Unsupported model, device or language."""


class AudioInputError(ASRError):
    """Audio file missing, unreadable, empty or not decodable."""


class ModelLoadError(ASRError):
    """Model could not be loaded on any device."""


class TranscriptionError(ASRError):
    """Transcription failed on every device tried."""


# --------------------------------------------------------------------------- #
# Configuration and results
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EngineConfig:
    """Engine settings. Defaults are the decisions approved after evaluation."""

    model: str = "turbo"
    device: str = "auto"
    language: str = AUTO_LANGUAGE  # "ar" | "he" | "en" | "auto"
    beam_size: int = 5
    best_of: int = 5
    download_root: str = DEFAULT_DOWNLOAD_ROOT
    allow_download: bool = False  # never download implicitly (clinic / offline safety)

    def __post_init__(self) -> None:
        if self.model not in SUPPORTED_MODELS:
            raise ConfigurationError(
                f"Unsupported model '{self.model}'. Supported: {', '.join(SUPPORTED_MODELS)}")
        if self.device not in SUPPORTED_DEVICES:
            raise ConfigurationError(
                f"Unsupported device '{self.device}'. Supported: {', '.join(SUPPORTED_DEVICES)}")
        if self.language not in (*SUPPORTED_LANGUAGES, AUTO_LANGUAGE):
            raise ConfigurationError(
                f"Unsupported language '{self.language}'. "
                f"Supported: {', '.join(SUPPORTED_LANGUAGES)} or '{AUTO_LANGUAGE}'")
        if self.beam_size < 1 or self.best_of < 1:
            raise ConfigurationError("beam_size and best_of must be >= 1")

    def decode_options(self, language: str) -> dict[str, Any]:
        """Options passed to whisper's transcribe(): identical to the benchmark."""
        return {
            "language": language,
            "task": "transcribe",
            "word_timestamps": True,
            "fp16": False,  # FP32
            "beam_size": self.beam_size,
            "best_of": self.best_of,
            # Whisper's own defaults, stated explicitly so they are recorded.
            "temperature": (0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
            "condition_on_previous_text": True,
            "verbose": None,
        }


@dataclass
class Fallback:
    stage: str  # device_selection | model_load | transcription
    from_device: str
    to_device: str
    reason: str

    def to_dict(self) -> dict:
        return {"stage": self.stage, "from_device": self.from_device,
                "to_device": self.to_device, "reason": self.reason}


@dataclass
class AudioInfo:
    path: Path
    samples: np.ndarray = field(repr=False)
    sha256: str
    duration_seconds: float
    sample_rate_hz: int = SAMPLE_RATE


@dataclass
class LanguageDecision:
    mode: str  # explicit | auto
    code: str
    detection_probabilities: dict[str, float] | None = None
    detected_outside_supported: str | None = None


@dataclass
class ASRResult:
    """Raw Whisper output plus everything needed to describe the run."""

    raw: dict  # exactly what whisper's transcribe() returned
    audio: AudioInfo
    language: LanguageDecision
    model: str
    device_requested: str
    device_used: str
    decode_options: dict
    fallbacks: list[Fallback]
    runtime_workarounds: list[str]
    model_cache_hit: bool
    load_seconds: float
    transcribe_seconds: float
    engine_version: str = whisper.__version__

    @property
    def rtf(self) -> float:
        return self.transcribe_seconds / self.audio.duration_seconds


# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #
def load_audio(path: str | os.PathLike) -> AudioInfo:
    """Decode an audio file to 16 kHz mono float32 and validate it.

    Raises AudioInputError if the file is missing, empty, not decodable by
    FFmpeg, or contains no samples.
    """
    p = Path(path)
    if not p.exists():
        raise AudioInputError(f"Audio file not found: {p}")
    if not p.is_file():
        raise AudioInputError(f"Audio path is not a file: {p}")
    if p.stat().st_size == 0:
        raise AudioInputError(f"Audio file is empty (0 bytes): {p}")
    try:
        samples = whisper.load_audio(str(p))
    except Exception as exc:  # whisper raises RuntimeError with FFmpeg's stderr
        raise AudioInputError(f"Audio could not be decoded by FFmpeg: {p}") from exc
    if samples.size == 0:
        raise AudioInputError(f"Audio contains no samples: {p}")
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    return AudioInfo(path=p, samples=samples, sha256=sha,
                     duration_seconds=samples.size / SAMPLE_RATE)


# --------------------------------------------------------------------------- #
# Device selection
# --------------------------------------------------------------------------- #
def mps_available() -> bool:
    return bool(torch.backends.mps.is_available())


def resolve_device(requested: str) -> tuple[str, Fallback | None]:
    """auto -> mps if available else cpu; mps unavailable -> cpu (recorded)."""
    if requested not in SUPPORTED_DEVICES:
        raise ConfigurationError(f"Unsupported device '{requested}'")
    if requested == "cpu":
        return "cpu", None
    if mps_available():
        return "mps", None
    if requested == "mps":
        return "cpu", Fallback("device_selection", "mps", "cpu", "MPS backend is not available")
    return "cpu", None  # auto on a machine without MPS: not a fallback


# --------------------------------------------------------------------------- #
# Model cache
# --------------------------------------------------------------------------- #
_MODEL_CACHE: dict[tuple[str, str], Any] = {}
_CACHE_LOCK = threading.Lock()


def clear_model_cache() -> None:
    with _CACHE_LOCK:
        _MODEL_CACHE.clear()


def checkpoint_path(model: str, download_root: str) -> Path:
    return Path(download_root) / os.path.basename(whisper._MODELS[model])  # noqa: SLF001


_VERIFIED: dict[tuple, bool] = {}


def verify_checkpoint(model: str, ckpt: Path) -> None:
    """Security audit (2026-12-18): a changed checkpoint makes whisper.load_model re-download it from the internet
    (its own SHA-256 check), which breaks "never download implicitly". Check the published SHA-256 first and refuse
    instead. Once per file version and process (the model is cached after the first load)."""
    st = ckpt.stat()
    key = (str(ckpt), st.st_size, st.st_mtime_ns)
    if _VERIFIED.get(key):
        return
    expected = whisper._MODELS[model].split("/")[-2]  # noqa: SLF001 -- the hash is part of the official URL
    h = hashlib.sha256()
    with open(ckpt, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            h.update(chunk)
    if h.hexdigest() != expected:
        raise ModelLoadError(f"Model checkpoint {ckpt.name} does not match its published SHA-256; it was not "
                             "loaded and nothing was downloaded. Replace it deliberately.")
    _VERIFIED[key] = True


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #
class WhisperEngine:
    """Whisper Turbo / Large-v3 on MPS or CPU with recorded fallbacks.

    The model loader and transcribe function are injectable so the engine can
    be unit-tested without loading a real model.
    """

    def __init__(self, config: EngineConfig | None = None, *,
                 load_model_fn: Callable[..., Any] | None = None,
                 transcribe_fn: Callable[..., dict] | None = None,
                 detect_language_fn: Callable[[Any, np.ndarray], dict[str, float]] | None = None):
        self.config = config or EngineConfig()
        self._load_model_fn = load_model_fn or whisper.load_model
        self._transcribe_fn = transcribe_fn or whisper.transcribe
        self._detect_language_fn = detect_language_fn or _whisper_language_probs

    # -- model loading ----------------------------------------------------- #
    def _check_checkpoint(self) -> None:
        if self.config.allow_download or self._load_model_fn is not whisper.load_model:
            return
        ckpt = checkpoint_path(self.config.model, self.config.download_root)
        if not ckpt.is_file():
            raise ModelLoadError(
                f"Model checkpoint not found at {ckpt}. Download it deliberately "
                f"(EngineConfig(allow_download=True)) -- the engine never downloads implicitly.")
        verify_checkpoint(self.config.model, ckpt)

    def _load_on(self, device: str) -> tuple[Any, bool, float]:
        key = (self.config.model, device)
        with _CACHE_LOCK:
            if key in _MODEL_CACHE:
                return _MODEL_CACHE[key], True, 0.0
            start = time.perf_counter()
            model = self._load_model_fn(self.config.model, device=device,
                                        download_root=self.config.download_root)
            elapsed = time.perf_counter() - start
            _MODEL_CACHE[key] = model
            return model, False, elapsed

    def load(self, device: str, fallbacks: list[Fallback]) -> tuple[Any, str, bool, float]:
        """Load the model on `device`; on MPS failure fall back to CPU."""
        self._check_checkpoint()
        try:
            model, hit, secs = self._load_on(device)
            return model, device, hit, secs
        except Exception as exc:
            if device != "mps":
                raise ModelLoadError(f"Could not load '{self.config.model}' on {device}: {exc}") from exc
            log.warning("Model load on MPS failed, falling back to CPU: %s", exc)
            fallbacks.append(Fallback("model_load", "mps", "cpu", f"{type(exc).__name__}: {exc}"))
            try:
                model, hit, secs = self._load_on("cpu")
            except Exception as exc2:
                raise ModelLoadError(
                    f"Could not load '{self.config.model}' on MPS or CPU: {exc2}") from exc2
            return model, "cpu", hit, secs

    # -- language ---------------------------------------------------------- #
    def decide_language(self, model: Any, audio: AudioInfo) -> LanguageDecision:
        if self.config.language != AUTO_LANGUAGE:
            return LanguageDecision(mode="explicit", code=self.config.language)
        probs = self._detect_language_fn(model, audio.samples)
        supported = {lang: float(probs.get(lang, 0.0)) for lang in SUPPORTED_LANGUAGES}
        code = max(supported, key=supported.get)
        top = max(probs, key=probs.get) if probs else code
        return LanguageDecision(
            mode="auto", code=code,
            detection_probabilities={k: round(v, 4) for k, v in supported.items()},
            detected_outside_supported=top if top not in SUPPORTED_LANGUAGES else None)

    # -- main entry -------------------------------------------------------- #
    def transcribe(self, audio_path: str | os.PathLike) -> ASRResult:
        audio = load_audio(audio_path)  # validate audio before touching the model
        fallbacks: list[Fallback] = []
        device, sel_fallback = resolve_device(self.config.device)
        if sel_fallback:
            fallbacks.append(sel_fallback)

        model, device, cache_hit, load_seconds = self.load(device, fallbacks)

        workarounds: list[str] = []
        if device == "mps":
            enable_mps_word_timestamps()
            workarounds.append(MPS_WORKAROUND)

        try:
            language = self.decide_language(model, audio)
            options = self.config.decode_options(language.code)
            raw, seconds = self._run(model, audio, options, device)
        except Exception as exc:
            if device != "mps":
                raise TranscriptionError(f"Transcription failed on {device}: {exc}") from exc
            log.warning("Transcription on MPS failed, retrying on CPU: %s", exc)
            fallbacks.append(Fallback("transcription", "mps", "cpu", f"{type(exc).__name__}: {exc}"))
            model, device, cache_hit, extra_load = self.load("cpu", fallbacks)
            load_seconds += extra_load
            try:
                language = self.decide_language(model, audio)
                options = self.config.decode_options(language.code)
                raw, seconds = self._run(model, audio, options, device)
            except Exception as exc2:
                raise TranscriptionError(f"Transcription failed on MPS and CPU: {exc2}") from exc2

        if not isinstance(raw, dict) or "segments" not in raw or "text" not in raw:
            raise TranscriptionError("Whisper returned an unexpected result (missing 'text'/'segments')")

        return ASRResult(
            raw=raw, audio=audio, language=language, model=self.config.model,
            device_requested=self.config.device, device_used=device,
            decode_options={k: v for k, v in options.items() if k not in ("verbose", "language")},
            fallbacks=fallbacks, runtime_workarounds=workarounds,
            model_cache_hit=cache_hit, load_seconds=load_seconds, transcribe_seconds=seconds)

    def _run(self, model: Any, audio: AudioInfo, options: dict, device: str) -> tuple[dict, float]:
        if device == "mps":
            torch.mps.synchronize()
        start = time.perf_counter()
        raw = self._transcribe_fn(model, audio.samples, **options)
        if device == "mps":
            torch.mps.synchronize()
        return raw, time.perf_counter() - start


def _whisper_language_probs(model: Any, samples: np.ndarray) -> dict[str, float]:
    """Whisper language-ID on the first 30 s of the recording (recording-level)."""
    mel = whisper.log_mel_spectrogram(whisper.pad_or_trim(samples), model.dims.n_mels)
    _, probs = whisper.detect_language(model, mel.to(model.device))
    return {k: float(v) for k, v in probs.items()}
