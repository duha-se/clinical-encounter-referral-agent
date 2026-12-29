"""Run pretrained Whisper models on one recording and record timing metadata.

Each invocation benchmarks ONE model in a fresh process, so that load time
and peak memory are not contaminated by previously loaded models.

Outputs (never overwritten; the script refuses if a file exists):
  <visit_dir>/<output_name>.json
      The model's original, uncorrected ``model.transcribe`` result
      (text, segments with word timestamps, language) -- same format as the
      existing whisper_small.json.
  transcription/results/<visit>/runs/<output_name>.run.json
      Timing / environment metadata for that run.

Timings are measured separately:
  download_seconds       only when the checkpoint was not already cached
  load_seconds           checkpoint -> model on the target device
  audio_decode_seconds   FFmpeg decode + resample to 16 kHz
  transcribe_seconds     model.transcribe() on the decoded array
                         (one value per repeat; the saved output is repeat 1)

Example:
  .venv/bin/python transcription/benchmark_models.py --model medium
  .venv/bin/python transcription/benchmark_models.py --model turbo --device mps
"""

from __future__ import annotations

import argparse
import json
import os
import platform
try:
    import resource  # Unix only
except ImportError:  # Windows
    resource = None
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import torch
import whisper

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VISIT_DIR = PROJECT_ROOT / "data" / "sample_audio" / "visit_001"
DEFAULT_RESULTS_ROOT = PROJECT_ROOT / "transcription" / "results"

# File-name stem used for each Whisper checkpoint name.
OUTPUT_STEMS = {
    "small": "whisper_small",
    "medium": "whisper_medium",
    "large-v3": "whisper_large_v3",
    "turbo": "whisper_turbo",
}


def checkpoint_path(model_name: str, root: Path) -> Path:
    url = whisper._MODELS[model_name]  # noqa: SLF001 - documented model table
    return root / os.path.basename(url)


def ensure_downloaded(model_name: str, root: Path) -> dict:
    """Download the checkpoint if missing; time only the download step."""
    path = checkpoint_path(model_name, root)
    if path.is_file():
        return {"downloaded_now": False, "download_seconds": None,
                "checkpoint": str(path), "checkpoint_bytes": path.stat().st_size}
    start = time.perf_counter()
    whisper._download(whisper._MODELS[model_name], str(root), False)  # noqa: SLF001
    elapsed = time.perf_counter() - start
    return {"downloaded_now": True, "download_seconds": round(elapsed, 3),
            "checkpoint": str(path), "checkpoint_bytes": path.stat().st_size}


def enable_mps_word_timestamps() -> None:
    """Runtime workaround for word timestamps on Apple MPS.

    openai-whisper 20250625 runs DTW as ``dtw_cpu(x.double().cpu().numpy())``
    for non-CUDA tensors; ``.double()`` on an MPS tensor raises because MPS has
    no float64. Moving to CPU *before* casting is numerically identical and the
    DTW itself already runs on CPU. Only this process is patched; the
    installed package is not modified.
    """
    from whisper import timing

    def dtw_mps_safe(x):
        return timing.dtw_cpu(x.cpu().double().numpy())

    timing.dtw = dtw_mps_safe


def peak_rss_mb() -> float:
    # On macOS ru_maxrss is reported in bytes (on Linux, kilobytes).
    if resource is None:
        return 0.0  # peak memory is not measured on Windows
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
    return round(rss / divisor, 1)


def environment_info(device: str) -> dict:
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "torch": torch.__version__,
        "whisper": whisper.__version__,
        "torch_num_threads": torch.get_num_threads(),
        "mps_available": torch.backends.mps.is_available(),
        "device": device,
    }


def run(args: argparse.Namespace) -> dict:
    visit_dir = Path(args.visit_dir).resolve()
    audio_path = visit_dir / args.audio
    stem = args.output_name or OUTPUT_STEMS.get(args.model, f"whisper_{args.model}")
    if args.device != "cpu" and not args.output_name:
        stem = f"{stem}_{args.device}"
    output_path = visit_dir / f"{stem}.json"
    run_dir = Path(args.results_root) / visit_dir.name / "runs"
    run_path = run_dir / f"{stem}.run.json"

    for path in (output_path, run_path):
        if path.exists():
            raise SystemExit(f"Refusing to overwrite existing file: {path}")

    cache_root = Path(args.download_root).expanduser()
    cache_root.mkdir(parents=True, exist_ok=True)

    settings = {
        "language": args.language,
        "task": "transcribe",
        "word_timestamps": True,
        "fp16": False,  # FP32 for the consistent benchmark
        "verbose": None,
        # beam_size/best_of default to the Whisper CLI values (5/5).
        # Everything else is left at openai-whisper defaults: temperature
        # fallback (0.0, 0.2, ..., 1.0), condition_on_previous_text=True.
    }
    if args.beam_size and args.beam_size > 1:
        settings["beam_size"] = args.beam_size
        settings["best_of"] = args.beam_size

    workarounds = []
    if args.device == "mps":
        enable_mps_word_timestamps()
        workarounds.append("whisper.timing.dtw patched to move tensor to CPU before float64 cast")

    download = ensure_downloaded(args.model, cache_root)

    start = time.perf_counter()
    model = whisper.load_model(args.model, device=args.device,
                               download_root=str(cache_root))
    load_seconds = time.perf_counter() - start

    start = time.perf_counter()
    audio = whisper.load_audio(str(audio_path))
    decode_seconds = time.perf_counter() - start
    audio_duration = len(audio) / whisper.audio.SAMPLE_RATE

    transcribe_times, texts, first_result = [], [], None
    for _ in range(args.repeats):
        if args.device == "mps":
            torch.mps.synchronize()
        start = time.perf_counter()
        result = model.transcribe(audio, **settings)
        if args.device == "mps":
            torch.mps.synchronize()
        transcribe_times.append(round(time.perf_counter() - start, 3))
        texts.append(result["text"])
        if first_result is None:
            first_result = result

    output_path.write_text(json.dumps(first_result, ensure_ascii=False),
                           encoding="utf-8")

    mean_t = sum(transcribe_times) / len(transcribe_times)
    record = {
        "model": args.model,
        "output_file": str(output_path.relative_to(PROJECT_ROOT)),
        "audio_file": str(audio_path.relative_to(PROJECT_ROOT)),
        "audio_duration_seconds": round(audio_duration, 3),
        "settings": settings,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": environment_info(args.device),
        "runtime_workarounds": workarounds,
        **download,
        "load_seconds": round(load_seconds, 3),
        "audio_decode_seconds": round(decode_seconds, 3),
        "repeats": args.repeats,
        "transcribe_seconds_runs": transcribe_times,
        "transcribe_seconds_first": transcribe_times[0],
        "transcribe_seconds_mean": round(mean_t, 3),
        "rtf_first": round(transcribe_times[0] / audio_duration, 4),
        "rtf_mean": round(mean_t / audio_duration, 4),
        "outputs_identical_across_repeats": len(set(texts)) == 1,
        "peak_rss_mb": peak_rss_mb(),
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    run_path.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    return record


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", required=True, choices=whisper.available_models())
    p.add_argument("--device", default="cpu", choices=["cpu", "mps"])
    p.add_argument("--language", default="ar", choices=["ar", "en", "he"],
                   help="Decoding language (fixed, not detected), default ar as in the Arabic benchmarks")
    p.add_argument("--visit-dir", default=str(DEFAULT_VISIT_DIR))
    p.add_argument("--audio", default="full_visit.wav")
    p.add_argument("--output-name", default=None,
                   help="Output file stem (default: whisper_<model>[_<device>])")
    p.add_argument("--repeats", type=int, default=2,
                   help="Number of timed transcriptions (output saved from the first)")
    p.add_argument("--beam-size", type=int, default=5,
                   help="Beam size (and best_of). 5 = Whisper CLI default; 1 = greedy")
    p.add_argument("--results-root", default=str(DEFAULT_RESULTS_ROOT))
    p.add_argument("--download-root", default="~/.cache/whisper")
    return p.parse_args(argv)


if __name__ == "__main__":
    rec = run(parse_args())
    print(json.dumps({k: rec[k] for k in (
        "model", "output_file", "download_seconds", "load_seconds",
        "transcribe_seconds_runs", "rtf_first", "peak_rss_mb",
        "outputs_identical_across_repeats")}, ensure_ascii=False, indent=2))
