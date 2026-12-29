"""Phase 7b: one comparison table of the latency configurations (latency + accuracy + power conditions).

Reads transcription/results/english/latency/<config>/latency*.json (timing) and accuracy.json (evaluate_latency.py),
and writes latency_summary.json / latency_summary.csv next to them:
  per configuration and file: runs, cold / warm ASR seconds, end-to-end seconds (min / median / max), model load,
  RTF, peak memory, device, decoding, word timestamps; pooled normalized WER / CER, critical terms, meaning-changing
  errors, transcripts rejected by the project validation, timestamp agreement with the baseline;
  whether every run of a recording close to 10 minutes (>= 540 s) stayed within the 40 s target, and whether
  every run stayed within the 60 s maximum (requirement updated 2026-12-18; above 60 s = requirement not met).
Power conditions are attached per result file from --power (a JSON list of [start, end, condition] periods, local time).

    python transcription/summarize_latency.py --dir transcription/results/english/latency --power power_periods.json
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import statistics
from datetime import datetime
from pathlib import Path

TARGET_S, MAX_S, LONG_S = 40.0, 60.0, 540.0  # target, maximum acceptable, "close to 10 minutes"


def set_name(tag: str) -> str:
    """full / sweep, with "_ac" for the repeats made on AC power after the power-affected runs."""
    return ("full" if "full" in tag else "sweep") + ("_ac" if "_ac" in tag else "")


def power_for(span: tuple[str, str] | None, periods: list) -> list[str]:
    """Every power condition that overlapped the run (start / end from the scheduler logs)."""
    if span is None:
        return ["unknown (no log entry)"]
    a, b = span
    return [cond for start, end, cond in periods if start <= b and a <= end] or ["unknown"]


def log_spans(logs: list[Path], first_day: str) -> dict:
    """(config, tag) -> (start, end) from the scheduler logs ("=== HH:MM:SS --config X ... [--tag T]" / "exit N HH:MM:SS").
    Times before 12:00 are taken as the next day (the runs went past midnight)."""
    import re
    from datetime import date, timedelta
    d0 = date.fromisoformat(first_day)
    stamp = lambda hms: f"{(d0 + timedelta(days=1 if int(hms[:2]) < 12 else 0)).isoformat()}T{hms}"  # noqa: E731
    spans, cur = {}, None
    for log in logs:
        for line in log.read_text(encoding="utf-8").splitlines():
            m = re.match(r"=== (\d\d:\d\d:\d\d) --config (\S+).*?(?:--tag (\S+))?\s*$", line)
            if m:
                cur = (m[2], m[3] or "", stamp(m[1]))
                continue
            m = re.match(r"exit (\d+) (\d\d:\d\d:\d\d)", line)
            if m and cur:
                spans[(cur[0], cur[1])] = (cur[2], stamp(m[2]))
                cur = None
    return spans


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dir", type=Path, required=True)
    p.add_argument("--power", type=Path)
    p.add_argument("--logs", type=Path, nargs="*", default=[], help="scheduler logs with start / exit times")
    p.add_argument("--first-day", default="2026-12-17")
    a = p.parse_args(argv)
    periods = json.loads(a.power.read_text()) if a.power else []
    spans = log_spans(a.logs, a.first_day)
    acc = json.loads((a.dir / "accuracy.json").read_text(encoding="utf-8"))
    acc_by = collections.defaultdict(list)
    for r in acc:
        acc_by[(r["config"], set_name(r["tag"]))].append(r)
    rows = []
    for lf in sorted(a.dir.glob("*/latency*.json")):
        j = json.loads(lf.read_text(encoding="utf-8"))
        kind = set_name(lf.stem[len("latency"):])
        rows.append({"config": j["config"], "set": kind, "file": lf.name, "runtime": j["runtime"],
                     "device_used": j["device_used"], "fp16": j["fp16"], "decoding": j["decoding"],
                     "word_timestamps": j["word_timestamps"],
                     "extra_options": {k: v for k, v in j["options"].items() if k == "hallucination_silence_threshold"},
                     "load_seconds": j["load_seconds"], "peak_rss_mb": j["peak_rss_mb"], "gpu_peak_mb": j["gpu_peak_mb"],
                     "run_span": spans.get((j["config"], lf.stem[len("latency"):])),
                     "power": power_for(spans.get((j["config"], lf.stem[len("latency"):])), periods), "files": j["files"]})
    summary = {}
    for (cfg, kind), group in sorted(collections.defaultdict(list, {(r["config"], r["set"]): [] for r in rows}).items()):
        group = [r for r in rows if r["config"] == cfg and r["set"] == kind]
        per_file = collections.defaultdict(lambda: {"cold": [], "warm": [], "total": [], "duration": None})
        for r in group:
            for f in r["files"]:
                d = per_file[f["stem"]]
                d["duration"] = f["duration_seconds"]
                for run in f["runs"]:
                    d[run["kind"]].append(run["asr_seconds"])
                    d["total"].append(run["total_seconds"])
        files = {}
        for stem, d in sorted(per_file.items()):
            files[stem] = {"duration_s": d["duration"], "runs": len(d["total"]),
                           "cold_asr_s": [round(x, 2) for x in d["cold"]], "warm_asr_s": [round(x, 2) for x in d["warm"]],
                           "total_s_min": round(min(d["total"]), 2), "total_s_median": round(statistics.median(d["total"]), 2),
                           "total_s_max": round(max(d["total"]), 2),
                           "rtf_median": round(statistics.median(d["total"]) / d["duration"], 4),
                           "all_runs_within_40s": max(d["total"]) <= TARGET_S,
                           "all_runs_within_60s": max(d["total"]) <= MAX_S}
        ar = acc_by[(cfg, kind)]
        n = sum(x["normalized"]["substitutions"] + x["normalized"]["deletions"] + x["normalized"]["hits"] for x in ar)
        e = sum(x["normalized"]["substitutions"] + x["normalized"]["deletions"] + x["normalized"]["insertions"] for x in ar)
        nr = sum(x["raw"]["substitutions"] + x["raw"]["deletions"] + x["raw"]["hits"] for x in ar)
        er = sum(x["raw"]["substitutions"] + x["raw"]["deletions"] + x["raw"]["insertions"] for x in ar)
        ts = [x["timestamp_agreement_with_baseline"] for x in ar if x.get("timestamp_agreement_with_baseline")]
        long_runs = [t for f in files.values() if f["duration_s"] >= LONG_S for t in [f["total_s_max"]]]
        summary[f"{cfg}|{kind}"] = {
            "config": cfg, "set": kind, "runtime": group[0]["runtime"], "device_used": group[0]["device_used"],
            "precision": "fp16" if group[0]["fp16"] else "fp32", "decoding": group[0]["decoding"],
            "word_timestamps": group[0]["word_timestamps"], "extra_options": group[0]["extra_options"],
            "processes": len(group), "load_seconds": [r["load_seconds"] for r in group],
            "peak_rss_mb": max(r["peak_rss_mb"] for r in group), "gpu_peak_mb": max((r["gpu_peak_mb"] or 0) for r in group) or None,
            "power": sorted({c for r in group for c in r["power"]}),
            "runs_power": {r["file"]: {"span": r["run_span"], "power": r["power"]} for r in group},
            "files": files,
            "accuracy": {"outputs": len(ar), "wer_raw_pooled": round(er / nr, 4) if nr else None,
                         "wer_normalized_pooled": round(e / n, 4) if n else None,
                         "cer_normalized_mean": round(statistics.mean(x["normalized"]["cer"] for x in ar), 4) if ar else None,
                         "terms_preserved": sum(x["terms_preserved"] for x in ar), "terms_total": sum(x["terms_total"] for x in ar),
                         "meaning_changed": dict(collections.Counter(f"{x['stem']}:{t}" for x in ar for t in x["terms_meaning_changed"])),
                         "rejected_by_validation": sum(x["pipeline"] != "accepted" for x in ar),
                         "words_with_probability_pct_min": min((x["timestamps"]["words_with_probability_pct"] for x in ar), default=None),
                         "timestamp_p95_abs_diff_s_max": max((t["p95_abs_start_diff_s"] for t in ts), default=None),
                         "timestamp_share_within_0_5s_min": min((t["share_within_0_5s"] for t in ts), default=None)},
            "target_40s_on_recordings_ge_540s": (all(t <= TARGET_S for t in long_runs) if long_runs else None),
            "max_60s_on_all_recordings": all(f["total_s_max"] <= MAX_S for f in files.values()),
            "performance_requirement": ("meets the 40 s target" if all(f["total_s_max"] <= TARGET_S for f in files.values())
                                        else "within the 60 s maximum" if all(f["total_s_max"] <= MAX_S for f in files.values())
                                        else "does NOT meet the performance requirement (> 60 s)"),
        }
    out = a.dir / "latency_summary.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(a.dir / "latency_summary.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["config", "set", "runtime", "device", "precision", "decoding", "word_timestamps", "extra", "power",
                    "file", "duration_s", "runs", "cold_asr_s", "warm_asr_s", "total_s_median", "total_s_max", "rtf_median",
                    "load_s", "peak_rss_mb", "wer_norm_pooled", "cer_norm_mean", "terms", "meaning_changed",
                    "rejected", "within_40s_all_runs", "within_60s_all_runs", "performance_requirement"])
        for s in summary.values():
            for stem, f in s["files"].items():
                acc_ = s["accuracy"]
                w.writerow([s["config"], s["set"], s["runtime"], s["device_used"], s["precision"], s["decoding"],
                            s["word_timestamps"], json.dumps(s["extra_options"]), ";".join(s["power"]), stem, f["duration_s"],
                            f["runs"], " ".join(map(str, f["cold_asr_s"])), " ".join(map(str, f["warm_asr_s"])),
                            f["total_s_median"], f["total_s_max"], f["rtf_median"], " ".join(map(str, s["load_seconds"])),
                            s["peak_rss_mb"], acc_["wer_normalized_pooled"], acc_["cer_normalized_mean"],
                            f"{acc_['terms_preserved']}/{acc_['terms_total']}", sum(acc_["meaning_changed"].values()),
                            acc_["rejected_by_validation"], f["all_runs_within_40s"], f["all_runs_within_60s"],
                            s["performance_requirement"]])
    print(f"{len(summary)} configuration sets -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
