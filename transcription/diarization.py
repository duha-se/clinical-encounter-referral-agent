"""Automatic speaker identification for the review transcript (proposals only; the clinician verifies).

Two separate questions are answered, and neither answer is ever final until the clinician confirms it:

1. WHO spoke when (diarization, from the audio). Speech chunks are cut on Whisper's own word timestamps, so every
   label is aligned with the transcript. Each chunk is embedded with SpeechBrain's ECAPA-TDNN speaker model
   (speechbrain/spkrec-ecapa-voxceleb, Apache-2.0, loaded only from a local folder whose files are checked against
   pinned SHA-256 values; nothing is downloaded at run time) and the chunks are clustered by cosine similarity
   (average-linkage agglomerative clustering, numpy only). The number of speakers is not fixed in advance.
2. WHICH speaker is the doctor and which the patient (from what they say): questions, instructions and plans versus
   first-person complaints, with cue lists for Arabic, Hebrew and English. A role is proposed only when the evidence
   clearly separates the two main speakers; otherwise it stays "unknown".

Nothing is invented: a segment whose audio is ambiguous gets a status that the clinician must resolve
("uncertain", "mixed" = more than one speaker inside one segment, "possible_overlap" = an embedding between two
speakers, "additional_speaker" = a voice outside the two main speakers). ECAPA does not detect overlapping speech
directly; "possible_overlap" is an indirect signal and is reported as such. `overlap_hint` on a segment is weaker
still: "listen here, a second voice may be present" (about four hints in ten are right, see OVERLAP_HINT). It never
changes a status, a role or the text, and never replaces the clinician's decision.

Two voices that sound alike are first found as ONE voice. `separate_close_voices` then looks again after removing
what the recording's voices have in common, and accepts two voices only under strict checks; otherwise nothing is
proposed and the clinician assigns every segment.

Output (Person 1's review schema only; the team contract receives `speaker` only after clinician verification):
  segment["speaker"] = {"cluster", "role", "proposed_role", "status", "confidence", "source", "clusters"}
  transcript["speakers"] = {"diarization": {...}, "clusters": [...], "roles": {...}}
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

DIARIZATION_VERSION = "0.2.0"
MODEL_ID = "speechbrain/spkrec-ecapa-voxceleb"
SAMPLE_RATE = 16000
ROLES = ("doctor", "patient", "unknown")  # the team schema's enum for `speaker`
PROPOSAL_STATUSES = ("proposed", "uncertain", "mixed", "possible_overlap", "additional_speaker", "unassigned")
VERIFIED_STATUSES = ("confirmed", "corrected")
# Files of the pinned model (downloaded once, then used offline). A changed file is refused.
MODEL_FILES = {
    "hyperparams.yaml": None,
    "embedding_model.ckpt": None,
    "mean_var_norm_emb.ckpt": None,
    "classifier.ckpt": None,
    "label_encoder.ckpt": None,
}
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL_DIR = PROJECT_ROOT / ".venv-diarization" / "models" / "spkrec-ecapa-voxceleb"


class DiarizationUnavailable(RuntimeError):
    """The speaker model (or its library) is not available; the clinician assigns speakers by hand."""

    def __init__(self, code: str, detail: str = ""):
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}")


# Logistic score for "a second voice may be present in this segment", from values the diarization already has (no
# extra model run). Fitted on PriMock57 (real English consultations, speakers on separate channels); measured with
# each visit left out in turn (transcription/fit_overlap_hint.py). Features: overlap_features().
OVERLAP_FEATURES = ("residual", "second_component", "log_duration", "abuts_before", "abuts_after",
                    "change_before", "change_after", "gap_before", "gap_after", "word_probability")
OVERLAP_HINT = {
    "mean": [0.6886, 0.0219, 0.3203, 0.0622, 0.0622, 0.4748, 0.4748, 0.6214, 0.6214, 0.875],
    "scale": [0.1726, 0.0788, 0.9514, 0.1546, 0.1546, 0.4994, 0.4994, 0.5756, 0.5756, 0.1813],
    "weights": [0.3, 0.4939, 0.4325, 0.1882, 0.0759, 0.0135, 0.2675, -0.2603, -0.1408, -0.2632],
    "bias": -0.2337,
    "threshold": 0.9329,
}


@dataclass(frozen=True)
class DiarizationConfig:
    chunk_target_s: float = 2.0       # a chunk grows word by word up to this length
    chunk_max_gap_s: float = 0.6      # a pause longer than this starts a new chunk (possible turn change)
    reliable_chunk_s: float = 1.0     # chunks at least this long are clustered; shorter ones are assigned afterwards
    pad_s: float = 0.1
    merge_similarity: float = 0.35    # average-linkage cosine similarity above which two clusters are one speaker
    major_cluster_share: float = 0.08  # a speaker with less than this share of the speech is an additional speaker
    fragment_merge_similarity: float = 0.20  # a small cluster this close to a main speaker is that speaker
    assign_min_similarity: float = 0.25  # below this a chunk is not attributed to any speaker
    margin_min: float = 0.10          # best minus second-best similarity needed for a confident chunk
    overlap_second_min: float = 0.30  # a chunk this similar to two speakers at once may hold both
    dominant_share: float = 0.85      # share of a segment's chunked speech that must belong to one speaker
    role_margin: float = 0.25         # separation of the two speakers' role scores needed to propose roles
    role_min_evidence: int = 3        # at least this many cue hits in total
    # second look when one voice was found (all conditions must hold; see separate_close_voices)
    close_min_chunks: int = 30        # fewer reliable chunks than this: no second look
    close_min_explained: float = 0.22  # share of the variation between chunks that lies along one direction
    close_min_coherence: float = 0.85  # neighbouring chunks of one segment get the same voice (1 = always, 0 = chance)
    close_min_pairs: int = 8          # at least this many neighbouring pairs to judge that
    close_min_share: float = 0.15     # the smaller voice's share of the speech
    overlap_hint_min: float = OVERLAP_HINT["threshold"]
    overlap_hint_languages: tuple[str, ...] = ("en",)  # measured on real English only; on Arabic TTS it was wrong
    overlap_hint_max_share: float = 0.15  # hints go to the highest scores only, so they stay worth listening to


# --------------------------------------------------------------------------- #
# Speaker embeddings (SpeechBrain ECAPA-TDNN, local files only)
# --------------------------------------------------------------------------- #
def model_dir() -> Path:
    return Path(os.environ.get("RAFIQ_SPEAKER_MODEL_DIR") or DEFAULT_MODEL_DIR)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify_model(directory: Path, pinned: dict[str, str]) -> None:
    for name, digest in pinned.items():
        p = directory / name
        if not p.is_file() or p.is_symlink():
            raise DiarizationUnavailable("model_missing", name)
        if _sha256(p) != digest:
            raise DiarizationUnavailable("model_changed", name)


def pinned_hashes() -> dict[str, str]:
    path = Path(__file__).with_name("speaker_model.sha256")
    if not path.is_file():
        raise DiarizationUnavailable("model_not_pinned", path.name)
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            digest, name = line.split()
            out[name] = digest
    if set(out) != set(MODEL_FILES):
        raise DiarizationUnavailable("model_not_pinned", "incomplete list")
    return out


class EcapaEncoder:
    """Batch speaker embeddings, L2-normalised. Loaded once per process (thread-safe)."""

    _lock = threading.Lock()
    _call_lock = threading.Lock()  # one embedding run at a time (two review jobs may finish together)
    _cached: "EcapaEncoder | None" = None

    def __init__(self, directory: Path, device: str = "cpu"):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")  # never reach the network from the app
        try:
            from speechbrain.inference.speaker import EncoderClassifier
            from speechbrain.utils.fetching import LocalStrategy
        except Exception as exc:  # library not installed in this environment
            raise DiarizationUnavailable("library_missing", type(exc).__name__) from exc
        verify_model(directory, pinned_hashes())
        import torch
        self._torch = torch
        self.device = device
        started = time.perf_counter()
        self.model = EncoderClassifier.from_hparams(source=str(directory), savedir=str(directory),
                                                    run_opts={"device": device}, local_strategy=LocalStrategy.NO_LINK)
        self.model.eval()
        self.load_seconds = time.perf_counter() - started

    @classmethod
    def get(cls, directory: Path | None = None) -> "EcapaEncoder":
        with cls._lock:
            if cls._cached is None:
                cls._cached = cls(directory or model_dir())
            return cls._cached

    def __call__(self, chunks: list[np.ndarray]) -> np.ndarray:
        torch = self._torch
        out = []
        with self._call_lock, torch.inference_mode():
            # One chunk per call: measured 64 chunks in 0.77 s (batch 1) vs 48.6 s (batch 32, pathological on
            # CPU here), and no padding, so each embedding is exactly that chunk's.
            for c in chunks:
                e = self.model.encode_batch(torch.from_numpy(np.ascontiguousarray(c))[None]).reshape(1, -1)
                out.append(e.cpu().numpy())
        e = np.concatenate(out).astype(np.float64)
        return e / np.maximum(np.linalg.norm(e, axis=1, keepdims=True), 1e-9)


# --------------------------------------------------------------------------- #
# Chunks aligned with Whisper's word timestamps
# --------------------------------------------------------------------------- #
@dataclass
class Chunk:
    segment: int             # index into transcript["segments"]
    start: float
    end: float
    words: list[int] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start


def make_chunks(segments: list[dict], cfg: DiarizationConfig) -> list[Chunk]:
    chunks: list[Chunk] = []
    for si, seg in enumerate(segments):
        words = [(wi, w) for wi, w in enumerate(seg.get("words") or []) if w["end"] > w["start"]]
        if not words and seg["text"].strip() and seg["end"] > seg["start"]:
            chunks.append(Chunk(si, seg["start"], seg["end"]))
            continue
        cur: Chunk | None = None
        for wi, w in words:
            if cur is not None and (w["start"] - cur.end > cfg.chunk_max_gap_s or cur.duration >= cfg.chunk_target_s):
                chunks.append(cur)
                cur = None
            if cur is None:
                cur = Chunk(si, w["start"], w["end"], [wi])
            else:
                cur.end, cur.words = w["end"], cur.words + [wi]
        if cur is not None:
            # a very short tail joins the previous chunk of the same segment (too short to embed on its own)
            if chunks and chunks[-1].segment == si and cur.duration < cfg.reliable_chunk_s / 2 \
                    and cur.start - chunks[-1].end <= cfg.chunk_max_gap_s:
                chunks[-1].end, chunks[-1].words = cur.end, chunks[-1].words + cur.words
            else:
                chunks.append(cur)
    return chunks


def cut(samples: np.ndarray, c: Chunk, cfg: DiarizationConfig) -> np.ndarray:
    a = max(0, int((c.start - cfg.pad_s) * SAMPLE_RATE))
    b = min(len(samples), int((c.end + cfg.pad_s) * SAMPLE_RATE))
    x = samples[a:b].astype(np.float32)
    if len(x) < int(0.5 * SAMPLE_RATE):  # ECAPA needs some context; repeat a very short chunk (no new content)
        x = np.tile(x, int(np.ceil(0.5 * SAMPLE_RATE / max(1, len(x))))) if len(x) else np.zeros(SAMPLE_RATE // 2, np.float32)
    return x


# --------------------------------------------------------------------------- #
# Clustering (numpy only)
# --------------------------------------------------------------------------- #
def agglomerate(emb: np.ndarray, weights: np.ndarray, threshold: float) -> np.ndarray:
    """Average-linkage clustering on cosine similarity; merges while the best pair is above `threshold`."""
    n = len(emb)
    if n == 0:
        return np.zeros(0, int)
    sim = emb @ emb.T
    sizes = weights.astype(np.float64).copy()
    active = np.ones(n, bool)
    label = np.arange(n)
    np.fill_diagonal(sim, -np.inf)
    while active.sum() > 1:
        masked = np.where(active[:, None] & active[None, :], sim, -np.inf)
        i, j = np.unravel_index(np.argmax(masked), masked.shape)
        if masked[i, j] < threshold:
            break
        wi, wj = sizes[i], sizes[j]
        merged = (sim[i] * wi + sim[j] * wj) / (wi + wj)  # weighted average linkage
        sim[i, :], sim[:, i] = merged, merged
        sim[i, i] = -np.inf
        sizes[i] = wi + wj
        active[j] = False
        sim[j, :], sim[:, j] = -np.inf, -np.inf
        label[label == j] = i
    _, out = np.unique(label, return_inverse=True)
    return out


def _centroid(emb: np.ndarray, weights: np.ndarray, mask: np.ndarray) -> np.ndarray:
    c = (emb[mask] * weights[mask, None]).sum(0)
    return c / max(np.linalg.norm(c), 1e-9)


def merge_fragments(emb: np.ndarray, weights: np.ndarray, labels: np.ndarray, cfg: "DiarizationConfig") -> np.ndarray:
    """Join small clusters into the closest main speaker when their voices are close enough.

    Short or noisy chunks of one voice can stay apart in average linkage (seen: 7 clusters of 1-4 s next to the two
    PriMock57 speakers). A small cluster (< major_cluster_share of the clustered speech) is joined to the most
    similar main cluster only if the two centroids reach `fragment_merge_similarity`; a small cluster that is clearly
    a different voice stays separate (additional speaker), so a genuine third person is not absorbed."""
    if len(labels) == 0:
        return labels
    k = labels.max() + 1
    secs = np.array([weights[labels == j].sum() for j in range(k)])
    total = max(secs.sum(), 1e-9)
    main = [j for j in range(k) if secs[j] / total >= cfg.major_cluster_share] or [int(secs.argmax())]
    cents = {j: _centroid(emb, weights, labels == j) for j in range(k)}
    out = labels.copy()
    for j in range(k):
        if j in main:
            continue
        sims = [float(cents[m] @ cents[j]) for m in main]
        if max(sims) >= cfg.fragment_merge_similarity:
            out[labels == j] = main[int(np.argmax(sims))]
    _, out = np.unique(out, return_inverse=True)
    return out


def separate_close_voices(emb: np.ndarray, weights: np.ndarray, segment_of: np.ndarray,
                          cfg: "DiarizationConfig") -> tuple[np.ndarray | None, dict]:
    """Second look at a recording in which only one voice was found: two similar voices, or really one?

    The mean embedding (what all chunks share: channel, language, similar timbre) is removed and the rest is divided
    in two (2-means, started from the first principal direction, so the result is deterministic). 2-means ALWAYS
    returns two groups, so the division is accepted only if it looks like two people rather than one:
      * one direction explains much of the variation (one speaker's chunks vary in many directions at once), and
      * neighbouring chunks of the same segment fall in the same group, although the clustering never saw which
        segment a chunk belongs to.
    Returns (labels or None, the measured values)."""
    n = len(emb)
    info = {"tried": False, "accepted": False}
    if n < cfg.close_min_chunks:
        return None, info
    x = _centred(emb, np.average(emb, axis=0, weights=weights))
    _, sv, vt = np.linalg.svd(x * np.sqrt(weights)[:, None], full_matrices=False)
    labels = (x @ vt[0] > 0).astype(int)
    for _ in range(50):
        if labels.min() == labels.max():
            break
        new = (x @ np.array([_centroid(x, weights, labels == j) for j in (0, 1)]).T).argmax(1)
        if (new == labels).all():
            break
        labels = new
    share = float(min(weights[labels == j].sum() for j in (0, 1)) / weights.sum())
    pairs = [labels[i] == labels[i + 1] for i in range(n - 1) if segment_of[i] == segment_of[i + 1]]
    p = float(labels.mean())
    chance = p * p + (1 - p) ** 2
    coherence = (float(np.mean(pairs)) - chance) / (1 - chance) if pairs and chance < 1 else 0.0
    explained = float(sv[0] ** 2 / max((sv ** 2).sum(), 1e-12))
    ok = (share >= cfg.close_min_share and explained >= cfg.close_min_explained
          and len(pairs) >= cfg.close_min_pairs and coherence >= cfg.close_min_coherence)
    info = {"tried": True, "accepted": bool(ok), "explained": round(explained, 3), "coherence": round(coherence, 3),
            "pairs": len(pairs), "smaller_share": round(share, 3)}
    return (labels if ok else None), info


def _centred(emb: np.ndarray, mean: np.ndarray) -> np.ndarray:
    x = emb - mean
    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)


# --------------------------------------------------------------------------- #
# "A second voice may be present" (a listening hint, never a decision)
# --------------------------------------------------------------------------- #
def overlap_features(segments: list[dict], chunks: list[Chunk], emb: np.ndarray, pair: np.ndarray) -> dict[int, list]:
    """OVERLAP_FEATURES per segment index. `pair`: centroids of the two main voices (2 x dim)."""
    sim = emb @ pair.T
    cc = min(float(pair[0] @ pair[1]), 0.95)
    parts = sim @ np.linalg.inv(np.array([[1.0, cc], [cc, 1.0]]))  # each chunk as a mix of the two voices
    residual = 1 - np.einsum("ij,ij->i", parts, sim)
    second = parts.min(1)
    who = sim.argmax(1)
    by_segment: dict[int, list[int]] = {}
    for i, c in enumerate(chunks):
        by_segment.setdefault(c.segment, []).append(i)
    out = {}
    for si, own in by_segment.items():
        a, b = own[0], own[-1]
        before = chunks[a].start - chunks[a - 1].end if a else 2.0
        after = chunks[b + 1].start - chunks[b].end if b + 1 < len(chunks) else 2.0
        turn_before = float(a > 0 and who[a - 1] != who[a])
        turn_after = float(b + 1 < len(chunks) and who[b + 1] != who[b])
        probs = [w.get("probability") for w in segments[si].get("words") or [] if w.get("probability") is not None]
        out[si] = [float(residual[own].max()), float(second[own].max()),
                   float(np.log(max(segments[si]["end"] - segments[si]["start"], 0.0) + 0.1)),
                   turn_before * float(np.clip(0.6 - before, 0, 0.6)), turn_after * float(np.clip(0.6 - after, 0, 0.6)),
                   turn_before, turn_after, float(np.clip(before, 0, 2)), float(np.clip(after, 0, 2)),
                   float(np.mean(probs)) if probs else 1.0]
    return out


def overlap_score(features: list[float], model: dict = OVERLAP_HINT) -> float:
    z = (np.asarray(features) - np.asarray(model["mean"])) / np.asarray(model["scale"])
    return float(z @ np.asarray(model["weights"]) + model["bias"])


def hinted(scores: dict[int, float], minimum: float, max_share: float) -> list[int]:
    """The segments that carry the hint: above the threshold, highest scores first, at most `max_share` of them."""
    top = sorted((si for si in scores if scores[si] >= minimum), key=lambda si: (-scores[si], si))
    return top[:int(max_share * len(scores))]


# --------------------------------------------------------------------------- #
# Splitting a unit at a confident speaker change (before review: nothing has been reviewed or approved yet)
# --------------------------------------------------------------------------- #
def _squash(text: str) -> str:
    return "".join(text.split())


def _piece(seg: dict, a: int, b: int, part: int, parts: int) -> dict:
    """Words a..b-1 of `seg` as a segment of their own; text, timing, confidence and provenance follow the words."""
    import copy
    words = seg["words"][a:b]
    piece = copy.deepcopy({k: v for k, v in seg.items() if k not in ("words", "warnings", "source")})
    text = " ".join(w["text"] for w in words).strip()
    piece["text"] = piece["original_text"] = text
    piece["start"] = seg["start"] if part == 0 else words[0]["start"]
    piece["end"] = seg["end"] if part == parts - 1 else words[-1]["end"]
    probs = [w.get("probability") for w in words]
    if probs and all(p is not None for p in probs):
        piece["confidence"]["mean_word_probability"] = round(float(np.mean(probs)), 3)
        piece["confidence"]["min_word_probability"] = round(float(min(probs)), 3)
    piece["words"] = copy.deepcopy(words)
    piece["warnings"] = []
    for w in seg.get("warnings") or []:
        w = copy.deepcopy(w)
        if "word_indices" in w:  # re-indexed into this piece; a warning about none of its words stays out
            idx = [i - a for i in w["word_indices"] if a <= i < b]
            if not idx:
                continue
            w["word_indices"] = idx
        elif "start" in w and "end" in w and (w["end"] <= piece["start"] or w["start"] >= piece["end"]):
            continue
        if w.get("id"):
            w["id"] = f"{w['id']}_p{part + 1}"
        piece["warnings"].append(w)  # decoding-level warnings (temperature, thresholds) hold for every piece
    if "source" in seg:  # sentence units: split the Whisper word ranges at the same word
        out, k = [], 0
        for p in seg["source"]["whisper"]:
            first, last = p.get("first_word"), p.get("last_word")
            if first is None:  # a Whisper segment without words belongs to the piece at its position
                if a <= k < b or (k == b == len(seg["words"])):
                    out.append(dict(p))
                continue
            n = last - first + 1
            lo, hi = max(a, k), min(b, k + n)
            if lo < hi:
                out.append({**p, "first_word": first + (lo - k), "last_word": first + (hi - k) - 1})
            k += n
        piece["source"] = {**{x: y for x, y in seg["source"].items() if x != "whisper"}, "whisper": out}
    piece["speaker_split"] = {"from_segment": seg["id"], "part": part + 1, "of": parts}
    return piece


def split_at_speaker_changes(segments: list[dict], chunks: list[Chunk], best: np.ndarray, state: list[str],
                             cfg: DiarizationConfig) -> tuple[list[dict], list[Chunk], int]:
    out_segments: list[dict] = []
    out_chunks: list[Chunk] = []
    splits = 0
    for si, seg in enumerate(segments):
        own = [i for i, c in enumerate(chunks) if c.segment == si]
        cuts = []
        for j in range(1, len(own)):
            p, q = own[j - 1], own[j]
            if best[p] != best[q] and state[p] == "ok" and state[q] == "ok" and chunks[q].words:
                cuts.append(j)
        words = seg.get("words") or []
        ok = bool(cuts) and bool(words) and _squash(" ".join(w["text"] for w in words)) == _squash(seg["original_text"]) \
            and seg["text"] == seg["original_text"]
        if not ok:
            for i in own:
                out_chunks.append(Chunk(len(out_segments), chunks[i].start, chunks[i].end, list(chunks[i].words)))
            out_segments.append(seg)
            continue
        bounds = [0] + [chunks[own[j]].words[0] for j in cuts] + [len(words)]
        groups = [own[:cuts[0]]] + [own[cuts[k]:cuts[k + 1]] for k in range(len(cuts) - 1)] + [own[cuts[-1]:]]
        for part in range(len(bounds) - 1):
            a, b = bounds[part], bounds[part + 1]
            new_index = len(out_segments)
            out_segments.append(_piece(seg, a, b, part, len(bounds) - 1))
            for i in groups[part]:
                out_chunks.append(Chunk(new_index, chunks[i].start, chunks[i].end, [w - a for w in chunks[i].words]))
        splits += 1
    # out_chunks keep the input order (chunks are made segment by segment), so chunk-level arrays still match
    for n, s in enumerate(out_segments):
        s["id"] = f"seg_{n:04d}"  # same format as transcribe.segment_id; renumbered before any review exists
    return out_segments, out_chunks, splits


# --------------------------------------------------------------------------- #
# Roles from what is said (ar / he / en)
# --------------------------------------------------------------------------- #
_AR_NORMALIZE = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي"})
ROLE_CUES = {
    "en": {
        "doctor_start": ("what", "how", "when", "where", "which", "do you", "does", "did you", "have you", "are you",
                         "is it", "is there", "any ", "can you", "could you", "tell me", "would you"),
        "doctor": ("i'll prescribe", "i will prescribe", "i'm going to", "i am going to", "i'd like you to",
                   "i would like you to", "i recommend", "i'd recommend", "i'll refer", "i will refer", "we'll",
                   "we will", "let's", "you should", "make sure you", "i'll send", "i'll arrange", "it sounds like",
                   "how can i help", "your blood", "examine you", "i'll give you"),
        "patient": ("i have", "i've had", "i've been", "i had", "i've got", "it hurts", "i feel", "i'm feeling",
                    "i get ", "i take", "i'm taking", "i was", "it started", "my ", "i can't", "i don't",
                    "i noticed", "doctor,"),
    },
    "ar": {
        "doctor_start": ("شو", "كيف", "وين", "متي", "قديش", "في عندك", "عندك", "بتاخد", "بتاخدي", "هل", "بتحس",
                         "بتحسي", "صارلك", "صار معك", "احكيلي", "احكيلنا", "ماذا", "كم"),
        "doctor": ("رح اكتبلك", "رح نعمل", "رح نطلب", "رح احولك", "بدنا نعمل", "بدنا نطلب", "بدي افحصك", "بدي اكتبلك",
                   "لازم تاخد", "لازم تاخدي", "لازم نعمل", "بنصحك", "خد ", "خدي ", "تفضل", "تفضلي", "حولتك", "تحويله",
                   "وصفه", "صوره رنين", "فحص دم", "سلامتك", "عندك ", "بتاخد ", "بتاخدي "),
        "patient": ("عندي", "بوجعني", "بيوجعني", "بحس", "صارلي", "باخد", "بسعل", "معي ", "حاسس", "حاسه", "وجعني",
                    "يا دكتور", "دكتور", "ما بقدر", "ما عندي", "بعرفش", "انا "),
    },
    "he": {
        "doctor_start": ("מה", "איך", "מתי", "איפה", "כמה", "האם", "יש לך", "אתה", "את ", "ספר לי", "ספרי לי",
                         "תגיד לי", "תגידי לי"),
        "doctor": ("אני ממליץ", "אני ממליצה", "אני רושם", "אני רושמת", "אני אפנה", "אני מפנה", "נעשה", "נבדוק",
                   "תיקח", "תיקחי", "קח ", "קחי ", "בוא נבדוק", "בואי נבדוק", "הפניה", "מרשם", "שב ", "שבי "),
        "patient": ("יש לי", "כואב לי", "אני מרגיש", "אני מרגישה", "לקחתי", "אני לוקח", "אני לוקחת", "דוקטור",
                    "הרגשתי", "התחיל לי", "לא יכול", "לא יכולה"),
    },
}


def _norm(text: str, lang: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower()
    if lang == "ar":
        t = re.sub(r"[ً-ْـ]", "", t).translate(_AR_NORMALIZE)
    elif lang == "he":
        t = re.sub(r"[֑-ׇ]", "", t)
    return " " + re.sub(r"\s+", " ", t).strip() + " "


def role_evidence(text: str, lang: str) -> dict:
    """Cue hits in one segment's text (role is a property of the speaker, scored over all their segments)."""
    cues = ROLE_CUES.get(lang) or ROLE_CUES["en"]
    t = _norm(text, lang)
    stripped = re.sub(r"[^\w\s?؟']", " ", t)
    questions = t.count("?") + t.count("؟")
    # whole words only: "את" (you) must not match "אתמול" (yesterday), nor "كم" (how many) match "كمان" (also)
    opening = re.sub(r"[?؟]", " ", stripped).lstrip()
    starts = sum(1 for c in cues["doctor_start"] if opening.startswith(_norm(c, lang).lstrip()))
    doctor = sum(1 for c in cues["doctor"] if _norm(c, lang).rstrip() + (" " if c.endswith(" ") else "") in t)
    patient = sum(1 for c in cues["patient"] if _norm(c, lang).rstrip() + (" " if c.endswith(" ") else "") in t)
    return {"questions": min(questions, 2), "doctor": min(doctor + min(starts, 1), 3), "patient": min(patient, 3)}


def propose_roles(clusters: list[dict], evidence_by_cluster: dict[str, dict], cfg: DiarizationConfig) -> dict:
    """Doctor = the main speaker whose speech is clearly more doctor-like; otherwise no proposal."""
    main = [c for c in clusters if c["kind"] == "main"]
    roles = {c["id"]: "unknown" for c in clusters}
    scores = {}
    for c in clusters:
        e = evidence_by_cluster.get(c["id"], {"questions": 0, "doctor": 0, "patient": 0, "segments": 0})
        d, p = e["questions"] + e["doctor"], e["patient"]
        scores[c["id"]] = {"doctor_points": d, "patient_points": p, "score": round((d - p) / (d + p + 2), 3)}
    if len(main) != 2:
        return {"roles": roles, "scores": scores, "status": "no_two_main_speakers"}
    a, b = sorted(main, key=lambda c: scores[c["id"]]["score"], reverse=True)
    sa, sb = scores[a["id"]], scores[b["id"]]
    total = sa["doctor_points"] + sa["patient_points"] + sb["doctor_points"] + sb["patient_points"]
    if total < cfg.role_min_evidence or sa["score"] - sb["score"] < cfg.role_margin or sa["score"] <= 0:
        return {"roles": roles, "scores": scores, "status": "roles_uncertain"}
    roles[a["id"]], roles[b["id"]] = "doctor", "patient"
    return {"roles": roles, "scores": scores, "status": "proposed"}


# --------------------------------------------------------------------------- #
# The whole step
# --------------------------------------------------------------------------- #
Encoder = Callable[[list[np.ndarray]], np.ndarray]


def unavailable_block(code: str, detail: str = "") -> dict:
    return {"diarization": {"status": "unavailable", "reason": code, "detail": detail[:200],
                            "version": DIARIZATION_VERSION, "model": MODEL_ID},
            "clusters": [], "roles": {"status": "manual", "scores": {}}}


def diarize(transcript: dict, samples: np.ndarray, encoder: Encoder | None = None,
            cfg: DiarizationConfig = DiarizationConfig()) -> dict:
    """Return a NEW transcript with speaker proposals on every segment and a `speakers` block."""
    import copy
    t = copy.deepcopy(transcript)
    lang = t["language"]["code"]
    segments = t["segments"]
    started = time.perf_counter()
    if encoder is None:
        try:
            encoder = EcapaEncoder.get()
        except DiarizationUnavailable as exc:
            t["speakers"] = unavailable_block(exc.code, exc.detail)
            for seg in segments:
                seg["speaker"] = _manual(seg)
            return t
    chunks = make_chunks(segments, cfg)
    if not chunks:
        t["speakers"] = unavailable_block("no_speech_chunks")
        for seg in segments:
            seg["speaker"] = _manual(seg)
        return t
    embed_started = time.perf_counter()
    emb = encoder([cut(samples, c, cfg) for c in chunks])
    embed_seconds = time.perf_counter() - embed_started
    dur = np.array([c.duration for c in chunks])
    reliable = dur >= cfg.reliable_chunk_s
    if reliable.sum() < 2:
        reliable = dur >= np.sort(dur)[-min(2, len(dur))]
    idx = np.flatnonzero(reliable)
    labels_r = agglomerate(emb[idx], dur[idx], cfg.merge_similarity)

    labels_r = merge_fragments(emb[idx], dur[idx], labels_r, cfg)

    raw_emb, close = emb, {"tried": False, "accepted": False}
    if labels_r.max() == 0:  # one voice only: two similar ones? (a recording with extra voices is left alone)
        two, close = separate_close_voices(emb[idx], dur[idx], np.array([chunks[i].segment for i in idx]), cfg)
        if two is not None:
            labels_r = two
            emb = _centred(emb, np.average(emb[idx], axis=0, weights=dur[idx]))  # same space for the attribution

    # centroids, ordered by speaking time: S1 speaks most
    k = labels_r.max() + 1 if len(labels_r) else 0
    secs = np.array([dur[idx][labels_r == j].sum() for j in range(k)])
    order = np.argsort(-secs)
    centroids = np.array([_centroid(emb[idx], dur[idx], labels_r == j) for j in order])
    secs = secs[order]
    total = max(float(dur.sum()), 1e-9)

    # every chunk (reliable or short) is attributed to the most similar speaker, with its margin
    sims = emb @ centroids.T
    best = sims.argmax(1)
    srt = np.sort(sims, axis=1)
    best_sim = srt[:, -1]
    second = srt[:, -2] if sims.shape[1] > 1 else np.full(len(sims), -1.0)
    chunk_state = []
    for i in range(len(chunks)):
        if best_sim[i] < cfg.assign_min_similarity:
            chunk_state.append("uncertain")
        elif second[i] >= cfg.overlap_second_min and best_sim[i] - second[i] < cfg.margin_min:
            chunk_state.append("possible_overlap")
        elif best_sim[i] - second[i] < cfg.margin_min or not reliable[i]:
            chunk_state.append("weak")
        else:
            chunk_state.append("ok")

    seconds_by = np.zeros(len(centroids))
    for i, c in enumerate(chunks):
        seconds_by[best[i]] += c.duration
    clusters = []
    for j in range(len(centroids)):
        share = seconds_by[j] / total
        clusters.append({"id": f"S{j + 1}", "seconds": round(float(seconds_by[j]), 2), "share": round(float(share), 3),
                         "kind": "main" if share >= cfg.major_cluster_share else "additional"})
    main_ids = [c["id"] for c in clusters if c["kind"] == "main"]
    if len(main_ids) > 2:  # three or more substantial voices: the two largest are the main speakers
        for c in clusters[2:]:
            c["kind"] = "additional"
    separated = len([c for c in clusters if c["kind"] == "main"]) >= 2

    # A unit that holds two turns (Whisper joins them, e.g. unpunctuated speech) is split at the word where the
    # voice changes, when the chunks on both sides are confident. Only with two separated main voices.
    splits = 0
    if separated:
        segments, chunks, splits = split_at_speaker_changes(segments, chunks, best, chunk_state, cfg)
        t["segments"] = segments
    hints: dict[int, float] = {}
    if separated and not close["accepted"] and lang in cfg.overlap_hint_languages:  # the score was fitted and measured on clearly different voices only
        scores = {si: overlap_score(f) for si, f in
                  overlap_features(segments, chunks, raw_emb, centroids[:2]).items()}
        for si in hinted(scores, cfg.overlap_hint_min, cfg.overlap_hint_max_share):
            hints[si] = round(1 / (1 + float(np.exp(-scores[si]))), 3)

    # segments
    evidence: dict[str, dict] = {}
    for si, seg in enumerate(segments):
        own = [i for i, c in enumerate(chunks) if c.segment == si]
        if not seg["text"].strip() or not own:
            seg["speaker"] = _manual(seg, status="unassigned")
            continue
        by: dict[int, float] = {}
        for i in own:
            by[best[i]] = by.get(best[i], 0.0) + chunks[i].duration
        seg_total = sum(by.values())
        top = max(by, key=by.get)
        share = by[top] / seg_total
        states = [chunk_state[i] for i in own]
        overlap_s = sum(chunks[i].duration for i in own if chunk_state[i] == "possible_overlap")
        cid = f"S{top + 1}"
        kind = clusters[top]["kind"]
        conf = float(np.mean([best_sim[i] - max(second[i], 0.0) for i in own]))
        if share < cfg.dominant_share:
            status = "mixed"
        elif overlap_s >= 0.3 * seg_total:
            status = "possible_overlap"
        elif all(s in ("uncertain",) for s in states) or (all(s != "ok" for s in states) and conf < cfg.margin_min):
            status = "uncertain"
        elif kind == "additional":
            status = "additional_speaker"
        elif not separated:  # one voice found in a conversation: the separation failed, nothing is proposed
            status = "uncertain"
        else:
            status = "proposed"
        seg["speaker"] = {
            "cluster": cid, "role": "unknown", "proposed_role": "unknown", "status": status,
            "confidence": round(max(0.0, min(1.0, conf)), 3), "source": "diarization",
            "clusters": [{"cluster": f"S{j + 1}", "seconds": round(s, 2)} for j, s in sorted(by.items(), key=lambda x: -x[1])],
        }
        if si in hints:
            seg["speaker"]["overlap_hint"] = hints[si]
        if status == "proposed":
            e = evidence.setdefault(cid, {"questions": 0, "doctor": 0, "patient": 0, "segments": 0})
            for key, v in role_evidence(seg["text"], seg.get("lang") or lang).items():
                e[key] += v
            e["segments"] += 1

    roles = propose_roles(clusters, evidence, cfg)
    for c in clusters:
        c["proposed_role"] = roles["roles"][c["id"]]
        c["role"] = "unknown"
        c["role_status"] = "proposed"
        c["evidence"] = evidence.get(c["id"], {"questions": 0, "doctor": 0, "patient": 0, "segments": 0})
    for seg in segments:
        sp = seg["speaker"]
        if sp["source"] == "diarization" and sp["status"] == "proposed":
            sp["proposed_role"] = roles["roles"].get(sp["cluster"], "unknown")
    t["speakers"] = {
        "diarization": {"status": "ok", "version": DIARIZATION_VERSION, "model": MODEL_ID,
                        "chunks": len(chunks), "reliable_chunks": int(len(idx)),
                        "voices_separated": bool(separated), "close_voices": close,
                        "overlap_hints": sum(1 for s in segments if "overlap_hint" in s["speaker"]),
                        "segments_split_at_speaker_change": splits,
                        "seconds": round(time.perf_counter() - started, 3), "embed_seconds": round(embed_seconds, 3),
                        "config": asdict(cfg)},
        "clusters": clusters,
        "roles": {"status": roles["status"], "scores": roles["scores"]},
    }
    return t


def _manual(seg: dict, status: str = "unassigned") -> dict:
    return {"cluster": None, "role": "unknown", "proposed_role": "unknown", "status": status, "confidence": None,
            "source": "none", "clusters": []}


def load_wav_samples(path: str | Path) -> np.ndarray:
    """16 kHz mono PCM16 WAV (the pipeline's processed audio) as float32 in [-1, 1]."""
    import wave
    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError("expected 16 kHz mono 16-bit audio")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
