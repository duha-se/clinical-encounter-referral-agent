"""Resumable benchmark runner: every (visit, model, device) run in its own process via benchmark_models.py.

A run whose raw output (data/sample_audio/<visit>/<stem>.json) AND run record already exist is skipped, so the
command can be stopped and started again without repeating finished work. A half-finished run (output without
record or the reverse) is reported and NOT overwritten: delete it by hand after checking.

    python transcription/run_benchmarks.py --visits visit_004 visit_005 --language en \
        --results-root transcription/results/english --repeats 1
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNS = (("turbo", "cpu"), ("turbo", "mps"), ("large-v3", "mps"), ("small", "cpu"), ("medium", "cpu"), ("large-v3", "cpu"))
STEMS = {"small": "whisper_small", "medium": "whisper_medium", "large-v3": "whisper_large_v3", "turbo": "whisper_turbo"}


def stem(model: str, device: str) -> str:
    return STEMS[model] + ("" if device == "cpu" else f"_{device}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--visits", nargs="+", required=True)
    p.add_argument("--language", required=True, choices=("ar", "en", "he"))
    p.add_argument("--results-root", required=True)
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--runs", nargs="*", default=None, help="model:device pairs, default: all six")
    a = p.parse_args(argv)
    runs = [tuple(r.split(":")) for r in a.runs] if a.runs else list(RUNS)
    status = 0
    for model, device in runs:
        for visit in a.visits:
            name = stem(model, device)
            out = PROJECT_ROOT / "data" / "sample_audio" / visit / f"{name}.json"
            rec = Path(a.results_root) / visit / "runs" / f"{name}.run.json"
            if out.exists() and rec.exists():
                print(f"skip  {visit} {name} (done)", flush=True)
                continue
            if out.exists() or rec.exists():
                print(f"STOP  {visit} {name}: half-finished run ({out.exists()=}, {rec.exists()=}); check and remove", flush=True)
                status = 1
                continue
            cmd = [sys.executable, str(PROJECT_ROOT / "transcription" / "benchmark_models.py"), "--model", model,
                   "--device", device, "--visit-dir", str(PROJECT_ROOT / "data" / "sample_audio" / visit),
                   "--language", a.language, "--results-root", a.results_root, "--repeats", str(a.repeats)]
            if device != "cpu":
                cmd += ["--output-name", name]
            t0 = time.time()
            print(f"start {visit} {name} {time.strftime('%H:%M:%S')}", flush=True)
            r = subprocess.run(cmd, capture_output=True, text=True)
            print(f"{'done ' if r.returncode == 0 else 'FAIL '} {visit} {name} {time.time() - t0:.0f}s"
                  + ("" if r.returncode == 0 else f" | {r.stderr.strip()[-400:]}"), flush=True)
            status |= r.returncode != 0
    return status


if __name__ == "__main__":
    sys.exit(main())
