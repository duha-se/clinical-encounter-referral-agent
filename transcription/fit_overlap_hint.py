"""Fit and measure the "a second voice may be present" hint (diarization.OVERLAP_HINT).

Data: PriMock57 visits 004-011 (real English consultations; each speaker has a separate channel, so overlapping
speech is known), with the stored Whisper Turbo outputs. A segment is positive when both people speak at the same
time for at least 0.2 s. Every reported number is leave-one-visit-out: the visit measured is never in the fit, and
the threshold comes from the training visits. The final weights use all visits.

    .venv-diarization/bin/python transcription/fit_overlap_hint.py [--out results.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import diarization as dz  # noqa: E402
import evaluate_diarization as ed  # noqa: E402
import evaluate_guardrails as eg  # noqa: E402

HINT_SHARE = 0.10  # about one segment in ten carries the hint


def overlap_seconds(intervals, a: float, b: float) -> float:
    grid = {k: np.zeros(max(1, int(round((b - a) * 100))), bool) for *_, k in intervals}
    for s, e, k in intervals:
        if e > a and s < b:
            grid[k][max(0, int((s - a) * 100)):max(0, int((e - a) * 100))] = True
    return float((np.sum(list(grid.values()), axis=0) >= 2).sum()) / 100


def prediction(visit: str) -> str | None:
    """The stored production output, or the same model's CPU output (visits 005 and 006, over 10 minutes)."""
    return next((p for p in (ed.PREDICTION, "whisper_turbo") if (ed.AUDIO / visit / f"{p}.json").is_file()), None)


def collect(visit: str, encoder) -> dict:
    captured = {}
    original = dz.overlap_features

    def spy(segments, chunks, emb, pair):
        captured["f"] = original(segments, chunks, emb, pair)
        return captured["f"]

    dz.overlap_features = spy  # the very features used in production, not a copy of their code
    try:
        out = dz.diarize(eg.asr_transcript(visit, prediction(visit), "sentence"), ed.load_samples(visit), encoder)
    finally:
        dz.overlap_features = original
    truth = ed.truth_intervals(visit)
    keep = [i for i in sorted(captured["f"]) if out["segments"][i]["text"].strip()]
    segs = [out["segments"][i] for i in keep]
    return {"x": np.array([captured["f"][i] for i in keep]),
            "seconds": np.array([overlap_seconds(truth, s["start"], s["end"]) for s in segs]),
            "flagged": np.array([s["speaker"]["status"] != "proposed" for s in segs])}


def fit(x: np.ndarray, y: np.ndarray, l2: float = 5.0) -> dict:
    mean, scale = x.mean(0), x.std(0) + 1e-9
    z = np.c_[(x - mean) / scale, np.ones(len(x))]
    w, sw = np.zeros(z.shape[1]), np.where(y, (~y).sum() / y.sum(), 1.0)
    for _ in range(30):  # Newton steps, class-balanced, L2
        p = 1 / (1 + np.exp(-np.clip(z @ w, -30, 30)))
        h = (z * (sw * p * (1 - p) + 1e-6)[:, None]).T @ z + l2 * np.eye(len(w))
        w -= np.linalg.solve(h, z.T @ (sw * (p - y)) + l2 * w)
    model = {"mean": mean.tolist(), "scale": scale.tolist(), "weights": w[:-1].tolist(), "bias": float(w[-1])}
    model["threshold"] = float(np.quantile([dz.overlap_score(r, model) for r in x], 1 - HINT_SHARE))
    return model


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    encoder = dz.EcapaEncoder.get()
    visits = [v for v in ed.EN if prediction(v)]
    data = {v: collect(v, encoder) for v in visits}
    rows, total = {}, {"segments": 0, "hints": 0, "hints_right": 0, "overlapping": 0, "overlapping_flagged": 0,
                       "overlapping_marked": 0, "seconds": 0.0, "seconds_flagged": 0.0, "seconds_marked": 0.0}
    for v in visits:
        rest = [data[o] for o in visits if o != v]
        m = fit(np.vstack([d["x"] for d in rest]), np.concatenate([d["seconds"] >= 0.2 for d in rest]))
        d = data[v]
        scores = {i: dz.overlap_score(r, m) for i, r in enumerate(d["x"])}
        hint = np.zeros(len(d["x"]), bool)
        hint[dz.hinted(scores, m["threshold"], dz.DiarizationConfig().overlap_hint_max_share)] = True
        y, marked = d["seconds"] >= 0.2, hint | d["flagged"]
        rows[v] = {"segments": len(y), "hints": int(hint.sum()), "hints_right": int((hint & y).sum()),
                   "overlapping": int(y.sum()), "overlapping_flagged": int((y & d["flagged"]).sum()),
                   "overlapping_marked": int((y & marked).sum()), "seconds": float(d["seconds"].sum()),
                   "seconds_flagged": float(d["seconds"][d["flagged"]].sum()),
                   "seconds_marked": float(d["seconds"][marked].sum())}
        for k, n in rows[v].items():
            total[k] += n
        print(v, rows[v], flush=True)
    final = fit(np.vstack([d["x"] for d in data.values()]), np.concatenate([d["seconds"] >= 0.2 for d in data.values()]))
    final = {k: ([round(q, 4) for q in x] if isinstance(x, list) else round(x, 4)) for k, x in final.items()}
    print("total", total)
    print("OVERLAP_HINT =", json.dumps(final))
    if a.out:
        a.out.write_text(json.dumps({"method": "leave-one-visit-out", "features": dz.OVERLAP_FEATURES,
                                     "visits": rows, "total": total, "model": final}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
