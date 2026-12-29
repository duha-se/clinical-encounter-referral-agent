"""ASR latency experiments (Phase 7b): one configuration per process, cold start then warm runs.

    python transcription/latency_benchmark.py --config ow_mps_fp16_greedy_wt --audio a.wav b.wav --warm 3 \
        --out-dir transcription/results/english/latency

For every audio file: the first run is "cold" (model just loaded, first GPU kernels), the following --warm runs reuse
the loaded model ("warm", as in the running app). Measured separately:
  load_seconds        checkpoint -> model on the device (once per process)
  decode_seconds      audio file -> 16 kHz float array (FFmpeg)
  asr_seconds         transcribe() incl. word timestamps when enabled
  segmentation_ms     build_transcript(..., segmentation="sentence")  (the pipeline's sentence units)
  guardrails_ms       analyze_transcript (guardrails 0.4.0, unchanged)
  total_seconds       decode + asr + segmentation + guardrails (+ load for the cold run)
  peak_rss_mb         process peak resident memory; GPU peak for MPS / MLX where the runtime reports it
The raw output of every run is saved (<out>/<config>/<audio stem>.run<N>.json); outputs of repeated runs are compared.
The project pipeline and its defaults are NOT changed by this script.

Configurations (all Whisper large-v3-turbo, language fixed by --language):
  ow_*   openai-whisper 20250625 (PyTorch), cpu or mps, fp32/fp16, beam 5 or greedy, word timestamps on/off
  mlx_*  mlx-whisper (Apple MLX), converted locally from the same checkpoint; greedy only (beam search is not
         implemented in mlx-whisper); needs MLX_PATH (packages) and MLX_MODEL (converted weights)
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
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
PROJECT_ROOT = Path(__file__).resolve().parent.parent

CONFIGS = {
    # name: (runtime, device, fp16, beam_size or None for greedy, word_timestamps)
    "ow_cpu_fp32_beam5_wt": ("ow", "cpu", False, 5, True),      # the evaluated baseline (benchmark_models)
    "ow_cpu_fp32_greedy_wt": ("ow", "cpu", False, None, True),
    "ow_mps_fp32_beam5_wt": ("ow", "mps", False, 5, True),      # the current pipeline default (asr_engine)
    "ow_mps_fp16_beam5_wt": ("ow", "mps", True, 5, True),
    "ow_mps_fp32_greedy_wt": ("ow", "mps", False, None, True),
    "ow_mps_fp16_greedy_wt": ("ow", "mps", True, None, True),
    "ow_mps_fp16_greedy_nowt": ("ow", "mps", True, None, False),  # overhead measurement only
    "mlx_fp16_greedy_wt": ("mlx", "gpu", True, None, True),
    "mlx_fp16_greedy_nowt": ("mlx", "gpu", True, None, False),    # overhead measurement only
    # added after the sweep showed hallucinated / empty zero-length segments in the last second of some outputs:
    "ow_mps_fp16_greedy_wt_hst2": ("ow", "mps", True, None, True),
    "mlx_fp16_greedy_wt_hst2": ("mlx", "gpu", True, None, True),
}
# extra decoding options per configuration (absent = the library defaults)
EXTRA_OPTIONS = {name: {"hallucination_silence_threshold": 2.0} for name in CONFIGS if name.endswith("_hst2")}


def rss_mb() -> float:
    if resource is None:
        return 0.0  # peak memory is not measured on Windows
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / (1024 * 1024) if platform.system() == "Darwin" else r / 1024, 1)


class OpenAIWhisper:
    def __init__(self, device: str, fp16: bool, beam: int | None, wt: bool, language: str, extra: dict | None = None):
        import torch
        import whisper
        from benchmark_models import enable_mps_word_timestamps
        self.torch, self.whisper, self.device = torch, whisper, device
        self.workarounds = []
        if device == "mps" and wt:
            enable_mps_word_timestamps()
            self.workarounds.append("whisper.timing.dtw computed on CPU (float64 not supported on MPS)")
        t0 = time.perf_counter()
        self.model = whisper.load_model("turbo", device=device, download_root=str(Path.home() / ".cache/whisper"))
        self._sync()
        self.load_seconds = time.perf_counter() - t0
        self.options = {"language": language, "task": "transcribe", "word_timestamps": wt, "fp16": fp16, "verbose": None}
        if beam:
            self.options.update(beam_size=beam, best_of=beam)
        self.options.update(extra or {})
        self.device_used = str(next(self.model.parameters()).device)

    def _sync(self):
        if self.device == "mps":
            self.torch.mps.synchronize()

    def decode(self, path: str) -> np.ndarray:
        return self.whisper.load_audio(path)

    def transcribe(self, audio: np.ndarray) -> dict:
        r = self.model.transcribe(audio, **self.options)
        self._sync()
        return r

    def gpu_peak_mb(self):
        if self.device == "mps":
            return round(self.torch.mps.driver_allocated_memory() / 2**20, 1)
        return None


class MLXWhisper:
    def __init__(self, fp16: bool, wt: bool, language: str, extra: dict | None = None):
        sys.path.insert(0, os.environ["MLX_PATH"])
        import mlx.core as mx
        import mlx_whisper
        from mlx_whisper.transcribe import ModelHolder
        self.mx, self.mlx_whisper = mx, mlx_whisper
        self.path = os.environ["MLX_MODEL"]
        dtype = mx.float16 if fp16 else mx.float32
        t0 = time.perf_counter()
        ModelHolder.get_model(self.path, dtype)  # loads and caches, as transcribe() would
        self.load_seconds = time.perf_counter() - t0
        self.options = {"path_or_hf_repo": self.path, "language": language, "task": "transcribe",
                        "word_timestamps": wt, "fp16": fp16, "verbose": None, **(extra or {})}
        self.device_used = str(mx.default_device())
        self.workarounds = []

    def decode(self, path: str) -> np.ndarray:
        from mlx_whisper.audio import load_audio
        return np.asarray(load_audio(path))

    def transcribe(self, audio: np.ndarray) -> dict:
        return self.mlx_whisper.transcribe(audio, **self.options)

    def gpu_peak_mb(self):
        return round(self.mx.get_peak_memory() / 2**20, 1)


def post_stages(raw: dict, duration: float, language: str) -> tuple[float, float, dict]:
    """Sentence segmentation + guardrails exactly as the pipeline does them (timed in ms)."""
    from asr_engine import ASRResult, AudioInfo, LanguageDecision
    from guardrails import analyze_transcript
    from transcribe import build_transcript
    res = ASRResult(raw=raw, audio=AudioInfo(path=Path("x.wav"), samples=np.zeros(0, dtype=np.float32), sha256="0" * 64,
                                             duration_seconds=duration),
                    language=LanguageDecision(mode="explicit", code=language), model="turbo", device_requested="mps",
                    device_used="mps", decode_options={"task": "transcribe", "beam_size": 5, "best_of": 5,
                                                       "word_timestamps": True, "condition_on_previous_text": True,
                                                       "temperature": (0.0,)},
                    fallbacks=[], runtime_workarounds=[], model_cache_hit=True, load_seconds=0.0, transcribe_seconds=0.0)
    t0 = time.perf_counter()
    t = build_transcript(res, "latency_test", data_classification="synthetic", segmentation="sentence")
    seg_ms = (time.perf_counter() - t0) * 1000
    t1 = time.perf_counter()
    g = analyze_transcript(t)
    return seg_ms, (time.perf_counter() - t1) * 1000, {"units": len(g["segments"]), "warnings": g["guardrails"]["summary"]["total"]}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", required=True, choices=sorted(CONFIGS))
    p.add_argument("--audio", nargs="+", required=True)
    p.add_argument("--warm", type=int, default=1, help="warm runs per file after the cold one")
    p.add_argument("--language", default="en")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--tag", default="", help="suffix for the result file (e.g. repetition number)")
    a = p.parse_args(argv)
    runtime, device, fp16, beam, wt = CONFIGS[a.config]
    out = Path(a.out_dir) / a.config
    out.mkdir(parents=True, exist_ok=True)
    result_path = out / f"latency{a.tag}.json"
    if result_path.exists():
        raise SystemExit(f"refusing to overwrite {result_path}")
    t_start = time.perf_counter()
    extra = EXTRA_OPTIONS.get(a.config)
    engine = (OpenAIWhisper(device, fp16, beam, wt, a.language, extra) if runtime == "ow"
              else MLXWhisper(fp16, wt, a.language, extra))
    report = {"config": a.config, "runtime": runtime, "device_requested": device, "device_used": engine.device_used,
              "fp16": fp16, "decoding": f"beam {beam}" if beam else "greedy", "word_timestamps": wt,
              "options": engine.options, "load_seconds": round(engine.load_seconds, 3),
              "process_start_to_model_ready_seconds": round(time.perf_counter() - t_start, 3),
              "runtime_workarounds": engine.workarounds, "files": []}
    first_run = True
    for path in a.audio:
        stem = Path(path).parent.name if Path(path).name == "audio.wav" else Path(path).parent.name
        runs, texts = [], []
        for k in range(1 + a.warm):
            t0 = time.perf_counter()
            audio = engine.decode(path)
            t1 = time.perf_counter()
            raw = engine.transcribe(audio)
            t2 = time.perf_counter()
            duration = len(audio) / 16000
            (out / f"{stem}.run{k}{a.tag}.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            try:
                seg_ms, guard_ms, info = post_stages(raw, duration, a.language) if wt else (None, None, {})
            except Exception as exc:  # e.g. the project's transcript validation rejects the output
                seg_ms, guard_ms, info = None, None, {"pipeline_error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            total = (t1 - t0) + (t2 - t1) + ((seg_ms or 0) + (guard_ms or 0)) / 1000
            kind = "cold" if k == 0 else "warm"
            runs.append({"run": k, "kind": kind, "first_run_in_process": first_run,
                         "decode_seconds": round(t1 - t0, 3), "asr_seconds": round(t2 - t1, 3),
                         "segmentation_ms": None if seg_ms is None else round(seg_ms, 2),
                         "guardrails_ms": None if guard_ms is None else round(guard_ms, 2),
                         "total_seconds": round(total, 3),
                         "total_with_load_seconds": round(total + (engine.load_seconds if first_run else 0), 3),
                         "rtf_asr": round((t2 - t1) / duration, 4), "rtf_total": round(total / duration, 4),
                         "segments": len(raw["segments"]), **info})
            texts.append(raw["text"])
            first_run = False
        report["files"].append({"audio": str(Path(path).resolve().relative_to(PROJECT_ROOT)), "stem": stem,
                                "duration_seconds": round(duration, 3), "runs": runs,
                                "outputs_identical_across_runs": len(set(texts)) == 1})
        print(f"{a.config} {stem} {duration:.0f}s " + " ".join(f"{r['kind']}:{r['asr_seconds']}s" for r in runs), flush=True)
    report["peak_rss_mb"] = rss_mb()
    report["gpu_peak_mb"] = engine.gpu_peak_mb()
    report["environment"] = {"python": platform.python_version(), "machine": platform.machine(),
                             "chip": os.popen("sysctl -n machdep.cpu.brand_string").read().strip()}
    result_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
