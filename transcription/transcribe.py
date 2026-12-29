"""Turn raw Whisper output into a validated Rafiq transcript.json.

Pipeline:  audio -> WhisperEngine (asr_engine.py) -> build_transcript()
           -> validate_transcript() -> save_transcript()

Guarantees:
  * original_text of every segment is Whisper's segment text (only the
    surrounding whitespace is trimmed); asr.raw_text keeps Whisper's full text
    byte-for-byte. Nothing is corrected, normalized or inferred.
  * text == original_text and corrected == false for every segment written by
    this module. Only the (future) review step may set corrected = true.
  * review_status is always "pending_review". This module never approves.
  * Segment IDs (seg_0000, seg_0001, ...) are assigned once, in time order,
    and are meant to be used as stable source references downstream.

Segmentation: with segmentation="whisper" segments are Whisper's decoding
segments, NOT sentences. With segmentation="sentence" they are sentence-like
review units built from the same words (sentence_segmentation.py), each with
its source in the Whisper output. Neither is a speaker turn: without
diarization a segment can hold both speakers.

Confidence: every value comes from Whisper. mean_word_probability is the
arithmetic mean of the decoder probabilities of the segment's words (min_... is
the lowest); both are null when any word has none. They are decoder scores, NOT
calibrated probabilities that the text is correct, and they always describe
original_text, never a clinician's edit. avg_logprob, no_speech_prob,
compression_ratio and temperature describe Whisper decoding windows.

CLI:
  .venv/bin/python transcription/transcribe.py \
      --audio data/sample_audio/visit_002/full_visit.wav --encounter-id visit_002 \
      --language ar --data-classification synthetic --consent-confirmed \
      --out data/transcripts/visit_002/transcript.json
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import consent  # noqa: E402
from asr_engine import (  # noqa: E402
    ASRResult,
    EngineConfig,
    SUPPORTED_DEVICES,
    SUPPORTED_LANGUAGES,
    SUPPORTED_MODELS,
    WhisperEngine,
)
from sentence_segmentation import MODES, build_units, check_mode  # noqa: E402
# Validation lives in a torch/whisper-free module; re-exported here for
# backward compatibility (tests and callers import it from transcribe).
from transcript_validation import (  # noqa: E402,F401
    AUDIO_END_TOLERANCE,
    SCHEMA_PATH,
    TS_EPS,
    WORD_OUTSIDE_ERROR,
    TranscriptValidationError,
    runtime_problems,
    schema_validator,
    validate_transcript,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_VERSION = "0.1.0"
INITIAL_REVIEW_STATUS = "pending_review"

# Technical-flag thresholds: the same values Whisper itself uses to decide
# that a decoding attempt failed (compression_ratio_threshold,
# logprob_threshold, no_speech_threshold).
COMPRESSION_RATIO_THRESHOLD = 2.4
LOGPROB_THRESHOLD = -1.0
NO_SPEECH_THRESHOLD = 0.6

# Whisper sometimes ends its output with segments that carry no text, no words and no duration (seen at the
# very end of the audio, after a temperature fallback, on CPU and MPS, beam and greedy). They break the
# time-order check although they contain nothing. Only such a run at the END of the output is removed; an
# empty segment between real ones, and any segment with text or words, is kept and validated as before.
TRAILING_EMPTY_RULE = "trailing_empty_zero_duration_v1"
ZERO_DURATION_S = 0.001


def _is_empty_zero_duration(seg: dict) -> bool:
    return (not (seg.get("text") or "").strip()
            and not any((w.get("word") or "").strip() for w in seg.get("words") or [])
            and abs(float(seg["end"]) - float(seg["start"])) <= ZERO_DURATION_S)


def split_trailing_empty_segments(segments: list[dict]) -> tuple[list[dict], list[dict]]:
    """(kept, removed): removed is the maximal suffix of empty, word-less, zero-duration segments."""
    k = len(segments)
    while k and _is_empty_zero_duration(segments[k - 1]):
        k -= 1
    return segments[:k], segments[k:]


def removed_segment_record(index: int, seg: dict) -> dict:
    """What was dropped, so the removal can be audited against the raw output."""
    return {
        "index": index,
        "start": _round(seg["start"]),
        "end": _round(seg["end"]),
        "text": seg.get("text") or "",
        "avg_logprob": _round(seg.get("avg_logprob", 0.0)),
        "no_speech_prob": _round(seg.get("no_speech_prob", 0.0)),
        "temperature": float(seg.get("temperature", 0.0)),
        "reason": TRAILING_EMPTY_RULE,
    }


# --------------------------------------------------------------------------- #
# Building
# --------------------------------------------------------------------------- #
def segment_id(index: int) -> str:
    return f"seg_{index:04d}"


def _round(x: float) -> float:
    return round(float(x), 3)


def technical_warnings(seg: dict) -> list[dict]:
    """Flags derived only from Whisper's own signals (no medical logic)."""
    flags = []
    words = seg.get("words") or []
    outside = [i for i, w in enumerate(words)
               if w["start"] < seg["start"] - TS_EPS or w["end"] > seg["end"] + TS_EPS]
    if outside:
        offset = max(max(seg["start"] - words[i]["start"], words[i]["end"] - seg["end"]) for i in outside)
        flags.append({
            "type": "word_timestamp_outside_segment", "severity": "info", "source": "asr_engine",
            "message": "Word timestamps fall outside the segment boundaries (recorded, not adjusted).",
            "word_indices": outside, "details": {"max_offset_seconds": _round(offset)}})
    if seg.get("temperature", 0.0) > 0:
        flags.append({
            "type": "temperature_fallback", "severity": "warning", "source": "asr_engine",
            "message": "Segment was re-decoded at a higher temperature after a failed first attempt.",
            "details": {"temperature": seg["temperature"]}})
    exceeded = {}
    if seg.get("compression_ratio", 0.0) > COMPRESSION_RATIO_THRESHOLD:
        exceeded["compression_ratio"] = {"value": seg["compression_ratio"], "threshold": COMPRESSION_RATIO_THRESHOLD}
    if seg.get("avg_logprob", 0.0) < LOGPROB_THRESHOLD:
        exceeded["avg_logprob"] = {"value": seg["avg_logprob"], "threshold": LOGPROB_THRESHOLD}
    if seg.get("no_speech_prob", 0.0) > NO_SPEECH_THRESHOLD:
        exceeded["no_speech_prob"] = {"value": seg["no_speech_prob"], "threshold": NO_SPEECH_THRESHOLD}
    if exceeded:
        flags.append({
            "type": "whisper_quality_threshold_exceeded", "severity": "warning", "source": "asr_engine",
            "message": "Whisper's own quality thresholds were exceeded (possible repetition, "
                       "low-confidence decoding or non-speech).",
            "details": exceeded})
    return flags


def build_segment(index: int, seg: dict, lang: str, lang_source: str) -> dict:
    words = seg.get("words") or []
    probs = [w.get("probability") for w in words]
    if any(p is None for p in probs):
        probs = []  # a mean over some of the words would look like a value for all of them
    original = seg["text"].strip()
    return {
        "id": segment_id(index),
        "start": _round(seg["start"]),
        "end": _round(seg["end"]),
        "text": original,
        "lang": lang,
        "lang_source": lang_source,
        "corrected": False,
        "original_text": original,
        "confidence": {
            "avg_logprob": _round(seg["avg_logprob"]),
            "no_speech_prob": _round(seg["no_speech_prob"]),
            "compression_ratio": _round(seg["compression_ratio"]),
            "temperature": float(seg.get("temperature", 0.0)),
            "mean_word_probability": _round(sum(probs) / len(probs)) if probs else None,
            "min_word_probability": _round(min(probs)) if probs else None,
        },
        "words": [{"text": w["word"].strip(), "start": _round(w["start"]), "end": _round(w["end"]),
                   "probability": None if w.get("probability") is None else _round(w["probability"])} for w in words],
        "warnings": technical_warnings(seg),
        **({"source": seg["source"]} if "source" in seg else {}),
    }


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def build_transcript(result: ASRResult, encounter_id: str, *,
                     data_classification: str | None = None,
                     created_at: str | None = None, segmentation: str = "whisper") -> dict:
    """Map an ASRResult onto the transcript structure. Does not mutate result.raw."""
    raw = copy.deepcopy(result.raw)
    lang = result.language
    kept, removed = split_trailing_empty_segments(raw["segments"])
    segments, provenance = kept, None
    if check_mode(segmentation) == "sentence":
        segments, provenance = build_units(kept, lang.code, result.audio.duration_seconds)
    lang_source = "explicit" if lang.mode == "explicit" else "recording_detection"
    transcript = {
        "schema_version": SCHEMA_VERSION,
        "encounter_id": encounter_id,
        "created_at": created_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "review_status": INITIAL_REVIEW_STATUS,
        "language": {
            "mode": lang.mode,
            "code": lang.code,
            "scope": "recording",
            "detection_probabilities": lang.detection_probabilities,
            "detected_outside_supported": lang.detected_outside_supported,
        },
        "audio": {
            "file": _display_path(result.audio.path),
            "sha256": result.audio.sha256,
            "duration_seconds": _round(result.audio.duration_seconds),
            "sample_rate_hz": result.audio.sample_rate_hz,
        },
        "asr": {
            "engine": "openai-whisper",
            "engine_version": result.engine_version,
            "model": result.model,
            "device_requested": result.device_requested,
            "device_used": result.device_used,
            "precision": "fp32",
            "decoding": {
                "task": result.decode_options["task"],
                "beam_size": result.decode_options["beam_size"],
                "best_of": result.decode_options["best_of"],
                "word_timestamps": result.decode_options["word_timestamps"],
                "condition_on_previous_text": result.decode_options["condition_on_previous_text"],
                "temperature": list(result.decode_options["temperature"]),
            },
            "fallbacks": [f.to_dict() for f in result.fallbacks],
            "runtime_workarounds": list(result.runtime_workarounds),
            "timing": {
                "model_cache_hit": result.model_cache_hit,
                "load_seconds": _round(result.load_seconds),
                "transcribe_seconds": _round(result.transcribe_seconds),
                "rtf": round(result.rtf, 4),
            },
            "raw_text": raw["text"],
            **({"removed_segments": [removed_segment_record(len(kept) + i, seg) for i, seg in enumerate(removed)]}
               if removed else {}),
        },
        "segments": [build_segment(i, s, lang.code, lang_source)
                     for i, s in enumerate(segments)],
    }
    if provenance is not None:
        transcript["segmentation"] = provenance
    if data_classification is not None:
        transcript["data_classification"] = data_classification
    return transcript


# --------------------------------------------------------------------------- #
# I/O and entry points
# --------------------------------------------------------------------------- #
def save_transcript(t: dict, path: str | Path, *, overwrite: bool = False) -> Path:
    validate_transcript(t)
    p = Path(path)
    if (p.exists() or p.is_symlink()) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing transcript: {p}")
    if p.is_symlink():
        raise FileExistsError(f"Refusing to write through a symbolic link: {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    # Security audit (2026-12-18): exclusive create unless overwriting was asked for (no race with the check)
    with open(p, "w" if overwrite else "x", encoding="utf-8") as f:
        f.write(json.dumps(t, ensure_ascii=False, indent=2))
    return p


def transcribe_file(audio_path: str | Path, encounter_id: str, *,
                    config: EngineConfig | None = None,
                    engine: WhisperEngine | None = None,
                    data_classification: str | None = None,
                    guardrails: bool = False,
                    guardrail_config=None, segmentation: str = "whisper") -> dict:
    """Transcribe one file. With guardrails=True, medical review warnings are
    added as an optional post-processing step (guardrails.analyze_transcript);
    the ASR text itself is never changed."""
    consent.require_for_audio(audio_path)
    engine = engine or WhisperEngine(config)
    result = engine.transcribe(audio_path)
    transcript = build_transcript(result, encounter_id, data_classification=data_classification,
                                  segmentation=segmentation)
    validate_transcript(transcript)
    if guardrails:
        from guardrails import analyze_transcript  # local import: guardrails are optional
        transcript = analyze_transcript(transcript, guardrail_config)
    return transcript


def transcribe(encounter_id: str, audio_path: str | Path) -> dict:
    """Team pipeline entry point, called by core/wiring.py and Orchestrator.start.

    Contract: ``transcription.transcribe.transcribe(encounter_id, audio_path) -> dict``.

    Returns a NEW dict in the team transcript format (schemas/transcript.schema.json,
    version 1.0), but ONLY for a transcript that a clinician reviewed and approved
    in the transcript review screen (ui/review_screen.py). Whisper and the medical
    guardrails ran earlier, in that screen's background job; this call loads and
    re-verifies the approved result (handoff.load_approved) and maps it
    (team_contract.to_team_transcript). Anything else raises
    handoff.TranscriptNotApproved, so an unreviewed transcript can never reach
    the documentation agent through the orchestrator. See transcription/INTEGRATION.md.
    """
    from handoff import approved_contract

    return approved_contract(encounter_id, audio_path)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--audio", required=True)
    p.add_argument("--encounter-id", required=True)
    p.add_argument("--out", required=True, help="Output transcript.json path (never overwritten)")
    p.add_argument("--model", default="turbo", choices=SUPPORTED_MODELS)
    p.add_argument("--device", default="auto", choices=SUPPORTED_DEVICES)
    p.add_argument("--language", default="auto", choices=(*SUPPORTED_LANGUAGES, "auto"))
    p.add_argument("--data-classification", required=True, choices=("synthetic", "real"))
    p.add_argument("--guardrails", action="store_true",
                   help="Add medical review warnings (guardrails.py) after transcription")
    p.add_argument("--segmentation", default="whisper", choices=MODES)
    p.add_argument("--consent-confirmed", action="store_true", required=True,
                   help="You confirm that the (simulated) patient agreed to the processing of this recording")
    a = p.parse_args(argv)

    if Path(a.out).exists():
        p.error(f"output already exists: {a.out}")
    config = EngineConfig(model=a.model, device=a.device, language=a.language)
    t = transcribe_file(a.audio, a.encounter_id, config=config,
                        data_classification=a.data_classification, guardrails=a.guardrails,
                        segmentation=a.segmentation)
    out = save_transcript(t, a.out)
    asr = t["asr"]
    print(f"Saved {out}  | model={asr['model']} device={asr['device_used']} "
          f"lang={t['language']['code']} ({t['language']['mode']}) segments={len(t['segments'])} "
          f"rtf={asr['timing']['rtf']} fallbacks={len(asr['fallbacks'])} status={t['review_status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
