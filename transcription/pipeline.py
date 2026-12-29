"""End-to-end processing of one encounter.

    validate -> preprocess -> transcribe (Whisper) -> guardrails -> validate transcript -> prepare review

Every stage reports its real start/finish through `progress(stage, info)`;
nothing is simulated. One process-wide lock serializes Whisper (shared model
cache and MPS memory); a caller waiting for the lock is told so (info["waiting"]).
The encounter's consent is checked before anything is stored, again right before Whisper and again
after it. A running Whisper call can not be interrupted; if consent was withdrawn meanwhile, its result is
discarded and nothing is written. Recordings without any sign of a voice stop before Whisper, which would
invent text for them.
Failures are recorded in the encounter metadata and raised as PipelineError
with a stage and a stable code; nothing that was already saved is deleted.
"""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import consent
import diarization
from asr_engine import ASRError, EngineConfig, WhisperEngine
from encounter import Encounter
from guardrails import analyze_transcript
from recorder import DEFAULT_LIMITS, AudioLimits, AudioValidationError, ingest, probe
from review import ReviewSession
from sentence_segmentation import check_mode, default_mode
from speech_evidence import analyze_wav_speech, flag_segments
from transcribe import build_transcript, save_transcript
from transcript_validation import TranscriptValidationError, validate_transcript

STAGES = ("validate", "preprocess", "transcribe", "diarize", "guardrails", "validate_transcript", "prepare")
_WHISPER_LOCK = threading.Lock()


@dataclass(frozen=True)
class PipelineSettings:
    language: str = "auto"   # auto | ar | he | en
    model: str = "turbo"     # turbo | large-v3
    device: str = "auto"     # auto | mps | cpu
    segmentation: str = field(default_factory=default_mode)  # whisper | sentence (RAFIQ_SEGMENTATION)

    def engine_config(self) -> EngineConfig:
        return EngineConfig(model=self.model, device=self.device, language=self.language)


class PipelineError(Exception):
    def __init__(self, stage: str, code: str, detail: str = ""):
        self.stage, self.code, self.detail = stage, code, detail
        super().__init__(f"[{stage}] {code}: {detail}")


@dataclass
class PipelineResult:
    encounter: Encounter
    transcript_path: Path
    warnings_path: Path
    segments: int
    warnings: int
    asr_seconds: float


Progress = Callable[[str, dict], None]
Diarizer = Callable[[dict, Path], dict]


def diarize_file(transcript: dict, audio: Path) -> dict:
    """Speaker proposals from the processed recording (SpeechBrain ECAPA, local). Without the model the transcript
    gets an `unavailable` speakers block and the clinician assigns every speaker by hand."""
    return diarization.diarize(transcript, diarization.load_wav_samples(audio))


def run_pipeline(encounter: Encounter, source: str | Path, *, source_kind: str, display_name: str | None = None,
                 settings: PipelineSettings = PipelineSettings(), limits: AudioLimits = DEFAULT_LIMITS,
                 progress: Progress | None = None,
                 engine_factory: Callable[[EngineConfig], WhisperEngine] = WhisperEngine,
                 diarizer: Diarizer = diarize_file) -> PipelineResult:
    report = progress or (lambda stage, info: None)
    encounter.update_metadata(status="processing", settings=asdict(settings), stage=None)
    stage = STAGES[0]
    try:
        settings.engine_config()  # validate settings before doing any work
        check_mode(settings.segmentation)

        stage = "validate"
        report(stage, {"step": 1})
        consent.require(encounter, source=source_kind)
        probe(source, limits)

        stage = "preprocess"
        report(stage, {"step": 2})
        audio = ingest(source, encounter, source_kind=source_kind, display_name=display_name, limits=limits)

        evidence = analyze_wav_speech(encounter.processed_audio)
        encounter.update_metadata(speech=evidence.to_dict())
        if evidence.status == "none":
            raise PipelineError(stage, "no_detectable_speech", "unchanging sound without any sign of a voice")

        stage = "transcribe"
        report(stage, {"step": 3, "waiting": _WHISPER_LOCK.locked()})
        with _WHISPER_LOCK:
            report(stage, {"step": 3, "waiting": False})
            consent.require(encounter)  # it may have been withdrawn while this job was waiting
            started = time.perf_counter()
            result = engine_factory(settings.engine_config()).transcribe(encounter.processed_audio)
            asr_seconds = time.perf_counter() - started
        consent.require(encounter)
        transcript = build_transcript(result, encounter.id, data_classification="synthetic",
                                      segmentation=settings.segmentation)
        transcript["audio"]["file"] = encounter.relative(encounter.processed_audio)  # no local folder names
        if transcript["audio"]["sha256"] != audio["processed"]["sha256"]:
            raise PipelineError(stage, "audio_changed", "the processed recording changed during transcription")
        flagged = flag_segments(transcript, evidence)
        if not transcript["segments"]:  # nothing to review: stop clearly instead of opening an empty review
            save_transcript(transcript, encounter.transcript)
            raise PipelineError(stage, "no_speech", "Whisper returned no speech segments")

        stage = "diarize"
        report(stage, {"step": 4})
        consent.require(encounter)
        started = time.perf_counter()
        transcript = diarizer(transcript, encounter.processed_audio)
        diarize_seconds = time.perf_counter() - started
        save_transcript(transcript, encounter.transcript)

        stage = "guardrails"
        report(stage, {"step": 5})
        enriched = analyze_transcript(transcript)

        stage = "validate_transcript"
        report(stage, {"step": 6})
        validate_transcript(enriched)
        save_transcript(enriched, encounter.transcript_with_warnings)

        stage = "prepare"
        report(stage, {"step": 7})
        ReviewSession.from_file(encounter.transcript_with_warnings)  # the review workspace can open it
        consent.require(encounter)
        summary = enriched["guardrails"]["summary"]
        encounter.update_metadata(
            status="ready_for_review", stage=None,
            data_classification="synthetic",
            classification_basis="prototype policy: only synthetic recordings may be used",
            asr={"model": result.model, "device": result.device_used, "language": result.language.code,
                 "language_mode": result.language.mode, "transcribe_seconds": round(asr_seconds, 3),
                 "fallbacks": [f.to_dict() for f in result.fallbacks]},
            speakers={"status": transcript["speakers"]["diarization"]["status"],
                      "reason": transcript["speakers"]["diarization"].get("reason"),
                      "seconds": round(diarize_seconds, 3),
                      "voices": len(transcript["speakers"]["clusters"]),
                      "roles": transcript["speakers"]["roles"]["status"]},
            guardrails=summary, audio=audio, segments_without_voice=flagged)
        report("done", {"step": len(STAGES)})
        return PipelineResult(encounter, encounter.transcript, encounter.transcript_with_warnings,
                              len(enriched["segments"]), summary["total"], round(asr_seconds, 3))
    except consent.ConsentError as exc:
        _fail(encounter, stage, exc.code, "")
    except AudioValidationError as exc:
        _fail(encounter, stage, exc.code, exc.detail)
    except ASRError as exc:
        _fail(encounter, stage, type(exc).__name__, str(exc))
    except TranscriptValidationError as exc:
        _fail(encounter, stage, "invalid_transcript", "; ".join(exc.problems[:3]))
    except PipelineError as exc:
        _fail(encounter, exc.stage, exc.code, exc.detail)
    except Exception as exc:  # unexpected: still recorded, never swallowed silently
        _fail(encounter, stage, "unexpected_error", f"{type(exc).__name__}: {exc}")


def _fail(encounter: Encounter, stage: str, code: str, detail: str) -> None:
    encounter.update_metadata(status="failed", stage=stage, error={"code": code, "detail": detail[:500]})
    raise PipelineError(stage, code, detail)
