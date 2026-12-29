"""Evaluate automatic speaker identification (diarization + doctor/patient role proposal) against ground truth.

Runs the real SpeechBrain ECAPA model (isolated environment) on the stored production Whisper outputs
(`whisper_turbo_mps.json`, Turbo MPS FP32 beam 5): Whisper is not re-run. Transcripts are built exactly as the
pipeline builds them (sentence units by default), then `diarization.diarize` is applied.

Ground truth (speaker per time interval):
  * English, PriMock57 visit_004..011: REAL human speakers (doctor and patient recorded on separate channels;
    reference_utterances.json from the two TextGrids). Natural overlapping speech exists.
  * Arabic visit_002, visit_003: two DIFFERENT synthetic voices (Hamsa AI TTS), one clip per turn (metadata.json).
  * Hebrew scenario_01..05, Arabic ar_long_01/02: ONE synthetic voice (Carmit / Majed) pitch- and rate-shifted per
    role: a weak test of voice separation, reported separately.
  * Additional speakers: composites built from PriMock57 audio (a third or fourth real voice inserted), with the
    stored Whisper outputs of each part shifted in time (no new transcription).
visit_001 is excluded: its clips carry no speaker labels.

    .venv-diarization/bin/python transcription/evaluate_diarization.py --out transcription/results/diarization
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import diarization as dz  # noqa: E402
import evaluate_guardrails as eg  # noqa: E402

AUDIO = HERE.parent / "data" / "sample_audio"
PREDICTION = "whisper_turbo_mps"
EN = [f"visit_{i:03d}" for i in range(4, 12)]
AR_TWO_VOICES = ["visit_002", "visit_003"]
HE = [f"hebrew_synthetic/scenario_0{i}" for i in range(1, 6)]
AR_LONG = ["arabic_synthetic/ar_long_01", "arabic_synthetic/ar_long_02"]
ROLE_OF = {"doctor": "doctor", "patient": "patient", "parent": "patient"}  # the non-doctor side of the visit


def truth_intervals(visit: str) -> list[tuple[float, float, str]]:
    folder = AUDIO / visit
    ref = folder / "reference_utterances.json"
    if ref.is_file():
        return [(u["start"], u["end"], u["speaker"]) for u in json.loads(ref.read_text(encoding="utf-8"))]
    meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    out, t = [], 0.0
    for c in meta["clips"]:  # concatenated without gaps, in clip order
        out.append((t, t + c["duration_seconds"], c["speaker"]))
        t += c["duration_seconds"]
    return out


def truth_at(intervals, a: float, b: float) -> tuple[str | None, bool]:
    """Speaker covering most of [a, b] and whether two speakers overlap there."""
    cover: dict[str, float] = {}
    for s, e, spk in intervals:
        o = min(b, e) - max(a, s)
        if o > 0:
            cover[spk] = cover.get(spk, 0.0) + o
    if not cover:
        return None, False
    overlap = len(cover) > 1 and sorted(cover.values())[-2] >= 0.3 * (b - a)
    return max(cover, key=cover.get), overlap


def load_samples(visit: str) -> np.ndarray:
    return dz.load_wav_samples(AUDIO / visit / "full_visit.wav")


def evaluate(name: str, t: dict, samples: np.ndarray, intervals, encoder) -> dict:
    started = time.perf_counter()
    out = dz.diarize(t, samples, encoder)
    seconds = time.perf_counter() - started
    duration = len(samples) / dz.SAMPLE_RATE
    segs = out["segments"]
    clusters = out["speakers"]["clusters"]
    true_speakers = sorted({spk for *_, spk in intervals})

    # word-level attribution: every word counts for its segment's speaker (a mixed segment therefore counts its
    # minority words as errors, although the clinician is asked to resolve it)
    pairs = []  # (duration, predicted cluster, true speaker, overlap)
    for si, seg in enumerate(segs):
        sp = seg["speaker"]
        for w in seg.get("words") or []:
            if w["end"] <= w["start"]:
                continue
            truth, ov = truth_at(intervals, w["start"], w["end"])
            if truth is None:
                continue
            pairs.append((w["end"] - w["start"], sp.get("cluster"), truth, ov, sp["status"], si))
    # many-to-one mapping cluster -> its majority true speaker
    votes: dict[str, dict[str, float]] = {}
    for d, c, tr, ov, st, si in pairs:
        if c is not None and not ov:
            votes.setdefault(c, {}).setdefault(tr, 0.0)
            votes[c][tr] += d
    mapping = {c: max(v, key=v.get) for c, v in votes.items()}
    clean = [p for p in pairs if not p[3]]
    total = sum(p[0] for p in clean) or 1e-9
    correct = sum(p[0] for p in clean if p[1] is not None and mapping.get(p[1]) == p[2])

    # segment level
    seg_rows = []
    for si, seg in enumerate(segs):
        if not seg["text"].strip() or seg["end"] <= seg["start"]:
            continue
        truth, ov = truth_at(intervals, seg["start"], seg["end"])
        if truth is None:
            continue
        cover = {}
        for s, e, spk in intervals:
            o = min(seg["end"], e) - max(seg["start"], s)
            if o > 0:
                cover[spk] = cover.get(spk, 0) + o
        minority = 1 - max(cover.values()) / sum(cover.values())
        sp = seg["speaker"]
        seg_rows.append({"truth": truth, "truth_role": ROLE_OF.get(truth, "other"), "truth_mixed": minority >= 0.15,
                         "status": sp["status"], "cluster": sp["cluster"], "mapped": mapping.get(sp["cluster"]),
                         "proposed_role": sp["proposed_role"]})
    auto = [r for r in seg_rows if r["status"] == "proposed"]
    flagged = [r for r in seg_rows if r["status"] != "proposed"]
    auto_single = [r for r in auto if not r["truth_mixed"]]
    auto_ok = sum(1 for r in auto_single if r["mapped"] == r["truth"])
    mixed_truth = [r for r in seg_rows if r["truth_mixed"]]
    role_rows = [r for r in auto if r["proposed_role"] != "unknown"]
    role_single = [r for r in role_rows if not r["truth_mixed"]]
    role_ok = sum(1 for r in role_single if r["proposed_role"] == r["truth_role"])
    role_wrong = [r for r in role_single if r["proposed_role"] != r["truth_role"]]

    # cluster roles against truth
    cluster_roles = []
    for c in clusters:
        truth = mapping.get(c["id"])
        cluster_roles.append({"id": c["id"], "seconds": c["seconds"], "kind": c["kind"], "truth": truth,
                              "proposed_role": c["proposed_role"],
                              "role_correct": None if c["proposed_role"] == "unknown"
                              else c["proposed_role"] == ROLE_OF.get(truth, "other")})
    ov_words = [p for p in pairs if p[3]]
    return {
        "name": name, "audio_seconds": round(duration, 1), "true_speakers": true_speakers,
        "clusters_found": len(clusters), "main_clusters": sum(1 for c in clusters if c["kind"] == "main"),
        "word_attribution_accuracy": round(correct / total, 4),
        "segments": len(seg_rows), "segments_auto": len(auto), "segments_flagged": len(flagged),
        "flag_reasons": {s: sum(1 for r in flagged if r["status"] == s) for s in sorted({r["status"] for r in flagged})},
        "auto_segment_accuracy": round(auto_ok / max(1, len(auto_single)), 4),
        "auto_segments_truly_mixed_not_flagged": len(auto) - len(auto_single),
        "auto_segments_wrong_speaker": [r for r in auto if r["mapped"] != r["truth"] and not r["truth_mixed"]][:5],
        "truth_mixed_segments": len(mixed_truth),
        "truth_mixed_flagged": sum(1 for r in mixed_truth if r["status"] != "proposed"),
        "roles_status": out["speakers"]["roles"]["status"],
        "role_proposals": cluster_roles,
        "segment_roles_proposed": len(role_single), "segment_roles_correct": role_ok,
        "segment_roles_wrong": len(role_wrong),
        "overlap_words": len(ov_words),
        "overlap_words_in_flagged_segments": sum(1 for p in ov_words if p[4] != "proposed"),
        "diarization_seconds": round(seconds, 2), "embed_seconds": out["speakers"]["diarization"]["embed_seconds"],
        "chunks": out["speakers"]["diarization"]["chunks"],
    }


def composite(base: str, inserts: list[tuple[str, float, float]], at: list[float]) -> tuple[dict, np.ndarray, list]:
    """Insert excerpts of other recordings (a different real voice) into `base` at the given base times.

    The stored Whisper output of every part is shifted with its audio, so no new transcription is involved."""
    t = eg.asr_transcript(base, PREDICTION, "whisper")
    x = load_samples(base)
    raw_base = json.loads((AUDIO / base / f"{PREDICTION}.json").read_text(encoding="utf-8"))
    truth = truth_intervals(base)
    pieces, segs_out, truth_out, offset, cursor = [], [], [], 0.0, 0.0
    cuts = sorted(zip(at, inserts))
    for cut_at, (src, a, b) in cuts:
        pieces.append(x[int(cursor * 16000):int(cut_at * 16000)])
        segs_out += _shift([s for s in raw_base["segments"] if s["start"] >= cursor and s["end"] <= cut_at], offset)
        truth_out += [(s + offset, e + offset, spk) for s, e, spk in truth if s >= cursor and e <= cut_at]
        offset_ins = offset + cut_at - cursor
        ins = load_samples(src)[int(a * 16000):int(b * 16000)]
        raw_src = json.loads((AUDIO / src / f"{PREDICTION}.json").read_text(encoding="utf-8"))
        segs_out += _shift([s for s in raw_src["segments"] if s["start"] >= a and s["end"] <= b], offset_ins - a)
        truth_out += [(s - a + offset_ins, e - a + offset_ins, f"{src}:{spk}") for s, e, spk in truth_intervals(src)
                      if s >= a and e <= b]
        pieces.append(ins)
        offset = offset_ins + (b - a) - cut_at
        cursor = cut_at
    pieces.append(x[int(cursor * 16000):])
    segs_out += _shift([s for s in raw_base["segments"] if s["start"] >= cursor], offset)
    truth_out += [(s + offset, e + offset, spk) for s, e, spk in truth if s >= cursor]
    samples = np.concatenate(pieces)
    from transcribe import build_segment
    lang = t["language"]["code"]
    t["segments"] = [build_segment(i, s, lang, "explicit") for i, s in enumerate(segs_out)]
    return t, samples, truth_out


def _shift(segs: list[dict], by: float) -> list[dict]:
    out = []
    for s in segs:
        s = json.loads(json.dumps(s))
        s["start"] += by
        s["end"] += by
        for w in s.get("words") or []:
            w["start"] += by
            w["end"] += by
        out.append(s)
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--segmentation", default="sentence")
    p.add_argument("--only", nargs="*")
    a = p.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    encoder = dz.EcapaEncoder.get()
    groups = {"en_primock57_human": EN, "ar_two_tts_voices": AR_TWO_VOICES,
              "he_one_voice_pitch_shifted": HE, "ar_long_one_voice_pitch_shifted": AR_LONG}
    results = {"model": dz.MODEL_ID, "diarization_version": dz.DIARIZATION_VERSION,
               "config": dz.DiarizationConfig().__dict__, "prediction": PREDICTION,
               "segmentation": a.segmentation, "groups": {}}
    for group, visits in groups.items():
        if a.only and group not in a.only:
            continue
        rows = []
        for v in visits:
            pred = PREDICTION if (AUDIO / v / f"{PREDICTION}.json").is_file() else "whisper_turbo"  # same model, CPU
            if not (AUDIO / v / f"{pred}.json").is_file():
                rows.append({"name": v, "skipped": "no stored Whisper Turbo output (not transcribed: over 10 minutes)"})
                print(group, v, rows[-1], flush=True)
                continue
            t = eg.asr_transcript(v, pred, a.segmentation)
            rows.append(evaluate(v, t, load_samples(v), truth_intervals(v), encoder))
            rows[-1]["prediction"] = pred
            print(group, v, {k: rows[-1][k] for k in ("word_attribution_accuracy", "main_clusters", "clusters_found",
                                                      "auto_segment_accuracy", "segments_auto", "segments",
                                                      "roles_status", "segment_roles_wrong", "diarization_seconds")},
                  flush=True)
        results["groups"][group] = rows
    if not a.only or "additional_speakers" in a.only:
        rows = []
        # a third real voice (a PriMock57 patient from another consultation) for ~45 s, twice
        for base, ins in (("visit_004", [("visit_007", 60.0, 105.0)]),
                          ("visit_009", [("visit_011", 30.0, 75.0), ("visit_010", 200.0, 240.0)])):
            t, x, truth = composite(base, ins, [150.0 + 120.0 * i for i in range(len(ins))])
            name = base + "+" + "+".join(s for s, *_ in ins)
            rows.append(evaluate(name, t, x, truth, encoder))
            print("additional", name, {k: rows[-1][k] for k in ("true_speakers", "clusters_found", "main_clusters",
                                                                 "word_attribution_accuracy", "flag_reasons",
                                                                 "roles_status")}, flush=True)
        results["groups"]["additional_speakers_composite"] = rows
    path = a.out / f"diarization_eval_{a.segmentation}.json"
    if path.exists():
        path = a.out / f"diarization_eval_{a.segmentation}_{int(time.time())}.json"
    path.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("written", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
