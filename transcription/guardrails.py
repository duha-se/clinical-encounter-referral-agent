"""Medical guardrails: structured review warnings for Rafiq transcripts.

analyze_transcript(transcript, config) returns a NEW transcript in which every
segment's `warnings` list is enriched with guardrail warnings. It never
changes text, original_text, raw_text, ids, timestamps, words or
review_status, never corrects a term and never approves anything.

Independent detectors (each can be read and tested on its own):
  A. low confidence       word probability < threshold (probability kept as-is;
                          NOT a calibrated probability of correctness)
  B. medical terms        exact lexicon matches (normalized); medications and
                          other critical terms flagged even at high confidence
  C. fuzzy near-misses    RapidFuzz Levenshtein similarity on words and
                          multi-word n-grams; candidates are suggested, never applied;
                          close candidates -> ambiguous, no single suggestion
  D. negation             cue + scope (window, clause breakers, new statements,
                          coordinated lists, questions, uncertainty, adjacent
                          segments, short "لا" answers). When the scope is not
                          clear the polarity is "uncertain", never a guess
  E. critical values      numbers (digits / Arabic & English words), dosage
                          units, frequencies, glucose, temperature, BP, pulse, SpO2
  G. non-speech           segments whose audio holds no human voice (flag from
                          speech_evidence.py): the text may be invented
  F. allergies            statements vs questions, affirmed / denied / uncertain,
                          allergen identification (exact or fuzzy)

The detectors read the CURRENT text of a segment. While it equals the ASR text, they work
on Whisper's words; once a clinician edited it, they work on the edited text, and a warning
gets word timestamps / probabilities only for words that are still Whisper's own.
refresh_after_edit() updates the warnings of a reviewed transcript after one edit.

Guardrails do not import torch or whisper; they work on transcript JSON only.

CLI (analyze an existing transcript without running Whisper):
  .venv/bin/python transcription/guardrails.py \
      --input data/transcripts/visit_002/transcript.json \
      --output data/transcripts/visit_002/transcript_with_warnings.json
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass, field, fields
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import product
from pathlib import Path

from rapidfuzz import process
from rapidfuzz.distance import Levenshtein

sys.path.insert(0, str(Path(__file__).resolve().parent))
from text_normalization import normalize_arabic  # noqa: E402
from transcript_validation import validate_transcript  # noqa: E402

GUARDRAILS_VERSION = "0.5.0"
SOURCE = "guardrails"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LEXICON = "transcription/medical_lexicon.json"

TYPE_ORDER = {t: i for i, t in enumerate(
    ["possible_hallucination", "allergy", "negation", "critical_value", "medical_term_near_miss", "medical_term", "low_confidence"])}

# Categories whose polarity (affirmed / negated / uncertain) matters.
POLAR_CATEGORIES = {"symptom", "condition", "medication"}
FUZZY_CATEGORIES = {"medication", "symptom", "condition", "lab_test", "healthcare"}
TERM_SEVERITY = {"medication": "critical", "condition": "warning", "symptom": "info",
                 "lab_test": "info", "healthcare": "info"}
NEAR_MISS_SEVERITY = {"medication": "critical", "condition": "warning", "symptom": "warning",
                      "lab_test": "warning", "healthcare": "info"}
TYPICAL_RANGES = {"temperature": (34, 43), "blood_glucose": (20, 600), "pulse": (30, 220),
                  "oxygen_saturation": (50, 100), "systolic": (60, 260), "diastolic": (30, 160)}


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
@dataclass
class GuardrailConfig:
    low_confidence_threshold: float = 0.70
    fuzzy_min_score: float = 0.80        # Levenshtein normalized similarity (0-1)
    fuzzy_min_length: int = 5            # shorter words are never fuzzy-matched
    fuzzy_ambiguity_margin: float = 0.05 # candidates this close -> ambiguous
    fuzzy_max_ngram: int = 3
    negation_window: int = 3             # tokens before a term searched for a cue
    context_window: int = 5              # tokens searched for vital keywords / medications
    neighbor_tokens: int = 2             # tokens inspected at the edge of adjacent segments
    medical_term_categories: tuple = ("medication", "condition", "symptom", "lab_test", "healthcare")
    lexicon_path: str = DEFAULT_LEXICON

    def to_dict(self) -> dict:
        d = asdict(self)
        d["medical_term_categories"] = list(self.medical_term_categories)
        return d

    @classmethod
    def from_transcript(cls, t: dict) -> "GuardrailConfig":
        """The configuration recorded by the last analysis of `t` (defaults if there was none)."""
        saved = (t.get("guardrails") or {}).get("config") or {}
        values = {f.name: saved[f.name] for f in fields(cls) if f.name in saved}
        if "medical_term_categories" in values:
            values["medical_term_categories"] = tuple(values["medical_term_categories"])
        return cls(**values)


# --------------------------------------------------------------------------- #
# Normalization helpers
# --------------------------------------------------------------------------- #
_HE_POINTS = re.compile("[֑-ׇֽֿׁׂׅׄ]")
_HE_INWORD_QUOTE = re.compile("(?<=[א-ת])[׳״'\"](?=[א-ת])")
_ARABIC = re.compile("[؀-ۿ]")
_HEBREW = re.compile("[א-ת]")
_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)?$")
_NUM_UNIT_RE = re.compile(r"^(\d+(?:\.\d+)?)([a-z]+)$")
QUESTION_MARKS = ("؟", "?")
CLAUSE_END_PUNCT = ("،", ",", ".", "؛", ";", "!", "؟", "?")
AR_PROCLITICS = ("وال", "بال", "فال", "كال", "لل", "عال", "ال", "و", "ف", "ب", "ل", "ك", "ع")
HE_PREFIXES = ("ו", "ה", "ב", "ל", "מ", "ש", "כ")


def norm(text: str) -> str:
    """Project normalization + Hebrew niqqud / in-word geresh removal."""
    text = _HE_POINTS.sub("", text)
    text = _HE_INWORD_QUOTE.sub("", text)
    return normalize_arabic(text)


def term_candidates(tok: str) -> tuple[str, ...]:
    """Surface forms used for lexicon lookup: token + clitic-stripped forms."""
    out = [tok]
    if _ARABIC.search(tok):
        frontier = [tok]
        for _ in range(2):
            nxt = []
            for t in frontier:
                for p in AR_PROCLITICS:
                    if t.startswith(p) and len(t) - len(p) >= 2:
                        r = t[len(p):]
                        if r not in out:
                            out.append(r)
                            nxt.append(r)
            frontier = nxt
    elif _HEBREW.search(tok):
        frontier = [tok]  # 0.5.0: stacked prefixes ("ושהכולסטרול", "מהאמלודיפין"), at most three letters
        for _ in range(3):
            nxt = []
            for t in frontier:
                if t[:1] in HE_PREFIXES and len(t) - 1 >= 3 and t[1:] not in out:
                    out.append(t[1:])
                    nxt.append(t[1:])
            frontier = nxt
    return tuple(out)


def _rest_forms(tok: "Token") -> tuple[str, ...]:
    """Later words of a multi-word term: Hebrew may add the article ה to each word ("ההמוגלובין המסוכרר")."""
    n = tok.norm
    if _HEBREW.search(n) and n.startswith("ה") and len(n) > 3:
        return (n, n[1:])
    return (n,)


def conj_candidates(tok: str) -> tuple[str, ...]:
    """Narrow candidates for function words: only a leading و/ف/ו conjunction is
    removed (so لما 'when' is never read as the negation ما)."""
    if len(tok) > 2 and tok[0] in "وفו":
        return (tok, tok[1:])
    return (tok,)


def _phrases(items) -> set[tuple[str, ...]]:
    return {tuple(norm(x).split()) for x in items if norm(x)}


# --------------------------------------------------------------------------- #
# Lexicon
# --------------------------------------------------------------------------- #
class Lexicon:
    def __init__(self, data: dict):
        self.version = data["version"]
        self.entries = {e["id"]: e for e in data["entries"]}
        self.term_index: dict[str, set[str]] = {}
        self.allergen_index: dict[str, set[str]] = {}
        for e in data["entries"]:
            index = self.allergen_index if e["category"] == "allergen" else self.term_index
            for form in self._forms(e):
                key = norm(form)
                if not key:
                    continue
                index.setdefault(key, set()).add(e["id"])
                if _ARABIC.search(key) and key.startswith("ال") and len(key) > 4:
                    index.setdefault(key[2:], set()).add(e["id"])
        self.max_term_tokens = max(len(k.split()) for k in self.term_index)
        self.fuzzy_single = sorted(k for k, ids in self.term_index.items()
                                   if " " not in k and self._fuzzy_ok(ids))
        self.fuzzy_multi: dict[int, list[str]] = {}
        for k, ids in self.term_index.items():
            if " " in k and self._fuzzy_ok(ids):
                self.fuzzy_multi.setdefault(len(k.split()), []).append(k)

        self.units: dict[tuple, tuple[str, str]] = {}
        for kind, key in (("dosage", "dosage_units"), ("measurement", "measurement_units")):
            for u in data[key]:
                for p in _phrases(u["variants"]):
                    self.units[p] = (u["id"], kind)
        self.frequencies = {p: f["id"] for f in data["frequencies"] for p in _phrases(f["variants"])}
        flat = lambda d: [x for v in d.values() for x in v]  # noqa: E731
        self.negation = _phrases(flat(data["negation_cues"]))
        self.uncertainty = _phrases(flat(data["uncertainty_cues"]))
        # Hedges that qualify the PRECEDING statement ("..., على حسب علمي").
        self.trailing_hedges = _phrases(flat(data.get("trailing_hedges", {})))
        self.breakers = {p[0] for p in _phrases(flat(data["scope_breakers"])) if len(p) == 1}
        self.question_words = _phrases(flat(data["question_words"]))
        self.second_person = _phrases(flat(data["second_person_markers"]))
        self.answer_negative = {p[0] for p in _phrases(data["answer_tokens"]["negative"])}
        self.answer_positive = {p[0] for p in _phrases(data["answer_tokens"]["positive"])}
        self.openers = _phrases(x for k in ("ar", "he", "en") for x in data["statement_openers"][k])
        self.bare_verbs = _phrases(x for k in ("ar", "he", "en") for x in data["bare_verbs"][k])
        words = lambda group, key: {norm(x) for x in data[group][key]}  # noqa: E731
        self.alternative, self.additive = words("coordinators", "alternative"), words("coordinators", "additive")
        self.determiners, self.subordinators = words("coordinators", "determiner"), words("coordinators", "subordinator")
        self.dependent_cues = words("coordinators", "needs_earlier_negation")
        self.changers, self.neg_changers = words("meaning_changers", "always"), words("meaning_changers", "after_negation")
        self.q_initial, self.q_any = words("question_rules", "clause_initial"), words("question_rules", "any")
        self.q_aux = words("question_rules", "auxiliaries")
        self.initial_second_person = words("question_rules", "initial_second_person")
        self.generic_medication = _phrases(flat(data.get("generic_medication_terms", {})))
        self.allergy_keywords = {p[0] for p in _phrases(data["allergy_keywords"])}
        self.finding_heads = ({k.split()[0] for k in (*self.term_index, *self.allergen_index)} | self.allergy_keywords
                              | {p[0] for p in self.generic_medication})
        self.vital_keywords = {k: _phrases(v) for k, v in data["vital_keywords"].items()}
        nw = data["number_words"]
        self.numbers = {norm(k): v for k, v in {**nw["ar"], **nw["en"]}.items()}
        self.multipliers = {norm(k): v for k, v in nw["ar_multipliers"].items()}
        self.multipliers["hundred"] = 100
        self.fractions = {norm(k): v for k, v in nw["ar_fractions"].items()}
        # 0.5.0: Hebrew / English number words, parsed only for Hebrew and Latin tokens (Arabic parsing unchanged)
        self.he_numbers = {norm(k): v for k, v in nw.get("he", {}).items()}
        self.word_multipliers = {norm(k): v for k, v in {**nw.get("he_multipliers", {}), **nw.get("en_multipliers", {}),
                                                         "hundred": 100, "hundreds": 100}.items()}
        self.word_fractions = {norm(k): v for k, v in {**nw.get("he_fractions", {}), **nw.get("en_fractions", {})}.items()}
        self.decimal_markers = {norm(x) for x in nw.get("decimal_markers", [])}
        self.teen_markers = {norm(x) for x in nw.get("teen_markers", {}).get("he", [])}
        self.other_person = _phrases(x for k in ("ar", "he", "en") for x in data.get("other_person_markers", {}).get(k, []))
        self.first_person = _phrases(x for k in ("ar", "he", "en") for x in data.get("first_person_markers", {}).get(k, []))
        self.resolved = _phrases(x for k in ("ar", "he", "en") for x in data.get("resolved_markers", {}).get(k, []))
        self.stopwords = {norm(w) for w in data["fuzzy_stopwords"]}
        # Number roles (0.3.0): a duration, an interval or a clock time is not a measurement or a dose.
        langs = lambda key: [x for k in ("ar", "he", "en") for x in data.get(key, {}).get(k, [])]  # noqa: E731
        self.time_units = _phrases(langs("time_units"))
        self.interval_markers = {norm(x) for x in langs("interval_markers")}
        self.clock_markers = {norm(x) for x in langs("clock_time_markers")}
        # Temporal / comparative ما ("قبل ما" = before) is not a negation; "بعد ما" can be both.
        self.ma_conj_heads = {norm(x) for x in langs("ma_conjunction_heads")}
        self.ma_ambiguous_heads = {norm(x) for x in langs("ma_ambiguous_heads")}
        sound = data.get("negation_soundalikes", {})
        self.soundalikes = {norm(k): v for lang in ("ar", "he", "en") for k, v in sound.get(lang, {}).items()}
        self.functional = (set(self.numbers) | set(self.multipliers) | set(self.fractions) | set(self.he_numbers)
                           | set(self.word_multipliers) | set(self.word_fractions) | self.decimal_markers
                           | {w for p in self.time_units for w in p} | set(self.soundalikes)
                           | self.allergy_keywords | self.breakers
                           | {w for group in (self.negation, self.uncertainty, self.trailing_hedges, self.question_words,
                                              self.second_person, set(self.units), set(self.frequencies))
                              for p in group for w in p}
                           | {w for g in self.vital_keywords.values() for p in g for w in p})

    @staticmethod
    def _forms(e: dict) -> list[str]:
        forms = [v for v in e["canonical"].values() if v]
        for vs in e.get("variants", {}).values():
            forms += vs
        return forms

    def _fuzzy_ok(self, ids: set[str]) -> bool:
        return any(self.entries[i]["category"] in FUZZY_CATEGORIES for i in ids)

    def category(self, entry_id: str) -> str:
        return self.entries[entry_id]["category"]

    def canonical(self, entry_id: str, lang: str = "ar") -> str:
        c = self.entries[entry_id]["canonical"]
        return c.get(lang) or c.get("ar") or c.get("en")

    @classmethod
    def load(cls, path: str | Path = DEFAULT_LEXICON) -> "Lexicon":
        return _load_lexicon(str((PROJECT_ROOT / path) if not Path(path).is_absolute() else path))


@lru_cache(maxsize=8)
def _load_lexicon(path: str) -> Lexicon:
    return Lexicon(json.loads(Path(path).read_text(encoding="utf-8")))


# --------------------------------------------------------------------------- #
# Tokens
# --------------------------------------------------------------------------- #
@dataclass
class Token:
    pos: int
    word_index: int
    raw: str
    norm: str
    cands: tuple
    conj: tuple
    prob: float | None
    ends_clause: bool
    question: bool
    is_number: bool


@dataclass
class SegmentView:
    index: int
    seg: dict
    tokens: list[Token]
    basis: str  # "words", "edited_text" or "segment_text"
    units: list[tuple]  # (word_index, raw_text, start, end, prob); times/prob are None for edited words
    evidence: dict[int, list[int]] = field(default_factory=dict)  # edited_text: unit -> original word indices
    findings: set[int] = field(default_factory=set)  # token positions of any term, allergy word or generic drug word


def is_edited(seg: dict) -> bool:
    return seg["text"] != seg["original_text"]


def _words_per_token(tokens: list[str], words: list[dict]) -> list[list[int]]:
    """Whisper word indices behind each token of the original text ("37" + ".5" -> "37.5")."""
    pieces = ["".join(w["text"].split()) for w in words]
    if "".join(tokens) != "".join(pieces):
        return [[i] for i in range(len(words))] if tokens == pieces else [[] for _ in tokens]
    out, i, pos = [], 0, 0  # pos: characters consumed up to word i
    end = 0
    for tok in tokens:
        end += len(tok)
        group = []
        while i < len(pieces) and pos < end:
            group.append(i)
            pos += len(pieces[i])
            i += 1
        out.append(group)
    return out


def original_evidence(seg: dict) -> dict[int, list[int]]:
    """Token index in the edited text -> indices of the original words it still is.

    Only words that were kept unchanged are linked. A word that occurs a different number of
    times than before is left out, because it is not known which occurrence was kept."""
    if not seg["words"]:
        return {}
    old, new = seg["original_text"].split(), seg["text"].split()
    groups = _words_per_token(old, seg["words"])
    a, b = [norm(x) for x in old], [norm(x) for x in new]
    out = {}
    for block in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            token = a[block.a + k]
            if token and groups[block.a + k] and a.count(token) == b.count(token):
                out[block.b + k] = groups[block.a + k]
    return out


def tokenize(index: int, seg: dict) -> SegmentView:
    evidence: dict[int, list[int]] = {}
    if is_edited(seg):
        evidence, words, units = original_evidence(seg), seg["words"], []
        for i, piece in enumerate(seg["text"].split()):
            own = [words[k] for k in evidence.get(i, [])]
            probs = [w["probability"] for w in own if w.get("probability") is not None]
            units.append((i, piece, own[0]["start"], own[-1]["end"], min(probs) if probs else None)
                         if own else (i, piece, None, None, None))
        basis = "edited_text"
    elif seg["words"]:
        units = [(i, w["text"], w["start"], w["end"], w.get("probability")) for i, w in enumerate(seg["words"])]
        basis = "words"
    else:
        units = [(i, piece, seg["start"], seg["end"], None) for i, piece in enumerate(seg["text"].split())]
        basis = "segment_text"
    tokens = []
    for wi, raw, _, _, prob in units:
        pieces = norm(raw).split()
        q = any(m in raw for m in QUESTION_MARKS)
        ends = raw.rstrip().endswith(CLAUSE_END_PUNCT)
        for k, piece in enumerate(pieces):
            last = k == len(pieces) - 1
            tokens.append(Token(len(tokens), wi, raw, piece, term_candidates(piece), conj_candidates(piece),
                                prob, ends and last, q and last, bool(_NUMBER_RE.match(piece))))
    return SegmentView(index, seg, tokens, basis, units, evidence)


def phrase_at(tokens: list[Token], i: int, phrases: set[tuple], *, full_cands=False) -> tuple | None:
    """Longest phrase from `phrases` starting at token i (first token may carry a clitic)."""
    best, rank = None, None
    for p in phrases:
        n = len(p)
        if i + n > len(tokens):
            continue
        first = tokens[i].cands if full_cands else tokens[i].conj
        if p[0] in first and all(tokens[i + k].norm == p[k] for k in range(1, n)):
            key = (n, p[0] == tokens[i].norm, p)  # "ولا" before "لا"; never dependent on set order
            if rank is None or key > rank:
                best, rank = p, key
    return best


# --------------------------------------------------------------------------- #
# Term occurrences (B + C share them; D, E, F consume them)
# --------------------------------------------------------------------------- #
@dataclass
class Occurrence:
    seg: int
    positions: tuple[int, ...]
    entry_id: str
    category: str
    kind: str  # exact | fuzzy
    key: str
    ranked: list = field(default_factory=list)  # fuzzy: [(entry_id, key, score)]
    ambiguous: bool = False
    context: "Context | None" = None


def find_exact(view: SegmentView, lex: Lexicon) -> list[Occurrence]:
    toks, out, i = view.tokens, [], 0
    while i < len(toks):
        hit = None
        for n in range(min(lex.max_term_tokens, len(toks) - i), 0, -1):
            for rest in product(*(_rest_forms(t) for t in toks[i + 1:i + n])):
                for c in toks[i].cands:
                    key = " ".join([c, *rest])
                    if key in lex.term_index:
                        hit = (n, key)
                        break
                if hit:
                    break
            if hit:
                break
        if hit:
            n, key = hit
            ids = sorted(lex.term_index[key])
            out.append(Occurrence(view.index, tuple(range(i, i + n)), ids[0], lex.category(ids[0]), "exact", key,
                                  ranked=[(e, key, 1.0) for e in ids], ambiguous=len(ids) > 1))
            i += n
        else:
            i += 1
    return out


def _rank(query_forms: set[str], keys: list[str], lex: Lexicon, cfg: GuardrailConfig,
          *, split_word: bool = False) -> list[tuple]:
    """split_word (0.5.0): the query is several tokens written together ("לפני צילין" -> "פניצילין"); an exact
    match then means a term split by ASR, which the exact search cannot see, so it is kept."""
    best: dict[str, tuple] = {}
    for q in query_forms:
        if len(q.replace(" ", "")) < cfg.fuzzy_min_length:
            continue
        for key, score, _ in process.extract(q, keys, scorer=Levenshtein.normalized_similarity,
                                             score_cutoff=cfg.fuzzy_min_score, limit=10):
            if len(key.replace(" ", "")) < cfg.fuzzy_min_length or (score >= 1.0 and not split_word):
                continue
            score = min(score, 0.99)  # a split term is still a near miss, never an exact finding
            for eid in lex.term_index[key]:
                if lex.category(eid) in FUZZY_CATEGORIES and score > best.get(eid, ("", "", 0))[2]:
                    best[eid] = (eid, key, score)
    return sorted(best.values(), key=lambda r: (-r[2], r[0]))


def find_fuzzy(view: SegmentView, covered: set[int], lex: Lexicon, cfg: GuardrailConfig) -> list[Occurrence]:
    toks, cands = view.tokens, []
    for n in range(1, cfg.fuzzy_max_ngram + 1):
        for i in range(len(toks) - n + 1):
            span = tuple(range(i, i + n))
            group = toks[i:i + n]
            if any(p in covered for p in span):
                continue
            if any(t.is_number or t.norm in lex.functional or set(t.conj) & lex.functional for t in group):
                continue
            if all(t.norm in lex.stopwords for t in group):
                continue
            if n == 1:
                ranked = _rank({c for c in group[0].cands if not set([c]) & lex.functional},
                               lex.fuzzy_single, lex, cfg)
            else:
                rest = [t.norm for t in group[1:]]
                spaced = {" ".join([c, *rest]) for c in group[0].cands}
                joined = {"".join([c, *rest]) for c in group[0].cands}
                ranked = sorted(_rank(spaced, lex.fuzzy_multi.get(n, []), lex, cfg)
                                + _rank(joined, lex.fuzzy_single, lex, cfg, split_word=True), key=lambda r: (-r[2], r[0]))
                seen, dedup = set(), []
                for r in ranked:
                    if r[0] not in seen:
                        seen.add(r[0])
                        dedup.append(r)
                ranked = dedup
            if ranked:
                cands.append((span, ranked))
    # 0.5.0: a term split in two by ASR ("לפני צילין" = פניצילין): exact when joined, even if one half is a
    # function word (לפני). Only exact joins, so ordinary word pairs are not matched.
    for i in range(len(toks) - 1):
        span = (i, i + 1)
        if any(p in covered for p in span) or toks[i].is_number or toks[i + 1].is_number:
            continue
        for c in toks[i].cands:
            ids = lex.term_index.get(c + toks[i + 1].norm, set())
            ids = sorted(e for e in ids if lex.category(e) in FUZZY_CATEGORIES)
            if ids and len(c) >= 2 and len(toks[i + 1].norm) >= 2:
                cands.append((span, [(e, c + toks[i + 1].norm, 0.99) for e in ids]))
                break
    chosen, used = [], set()
    for span, ranked in sorted(cands, key=lambda c: (-c[1][0][2], -len(c[0]), c[0])):
        if used & set(span):
            continue
        used |= set(span)
        top = ranked[0]
        close = [r for r in ranked if top[2] - r[2] < cfg.fuzzy_ambiguity_margin]
        confusables = set(lex.entries[top[0]].get("confusable_with", []))
        ambiguous = len(close) > 1 or any(r[0] in confusables for r in ranked)
        chosen.append(Occurrence(view.index, span, top[0], lex.category(top[0]), "fuzzy", top[1],
                                 ranked=ranked, ambiguous=ambiguous))
    return chosen


# --------------------------------------------------------------------------- #
# Context: statement type, polarity, negation scope
# --------------------------------------------------------------------------- #
@dataclass
class Context:
    statement_type: str = "statement"  # statement | question | possible_question
    polarity: str = "affirmed"         # affirmed | negated | uncertain
    negation_cue: str | None = None
    negation_positions: tuple = ()
    uncertainty_cue: str | None = None
    cross_segment: bool = False
    related_segment_ids: list = field(default_factory=list)
    scope_note: str | None = None
    experiencer: str = "patient"       # patient | other_person (0.5.0: family history, a neighbour)
    experiencer_cue: str | None = None

    def to_dict(self) -> dict:
        return {"statement_type": self.statement_type, "polarity": self.polarity,
                "negation_cue": self.negation_cue, "uncertainty_cue": self.uncertainty_cue,
                "cross_segment": self.cross_segment, "related_segment_ids": self.related_segment_ids,
                "scope_note": self.scope_note, "experiencer": self.experiencer,
                "experiencer_cue": self.experiencer_cue}


def clause_bounds(toks: list[Token], start: int, end: int, lex: Lexicon) -> tuple[int, int]:
    lo = start
    while lo > 0 and not toks[lo - 1].ends_clause and not (set(toks[lo - 1].conj) & lex.breakers):
        lo -= 1
    hi = end
    if end > 0 and toks[end - 1].ends_clause:  # punctuation attached to the span itself ("حرارة،")
        return lo, end
    while hi < len(toks) and not (set(toks[hi].conj) & lex.breakers):
        if toks[hi].ends_clause:
            hi += 1
            break
        hi += 1
    return lo, hi


def _find_phrases(toks: list[Token], lo: int, hi: int, phrases: set, skip: set[int] = frozenset()) -> list[tuple]:
    found = []
    for j in range(lo, hi):
        if j in skip:
            continue
        p = phrase_at(toks, j, phrases)
        if p and j + len(p) <= hi:
            found.append((j, p))
    return found


SCOPE_WINDOW_NOTE = "negation cue earlier in the clause, outside the scope window"
HE_NOT_VERBS = {"יש", "אני", "הוא", "היא"}  # Hebrew openers that are not verbs (existential / pronouns)


def _joined(toks: list[Token], i: int, lex: Lexicon, head: str | None = None) -> bool:
    """Is token i attached with "and" (و / ו prefix, or a separate additive word before it)?"""
    if i > 0 and toks[i - 1].norm in lex.additive:
        return True
    n = toks[i].norm
    if head is not None:
        return n != head
    return len(n) > 2 and n[0] in "وו" and n not in lex.finding_heads and bool(
        {n[1:], n[3:] if n.startswith("وال") else n[1:]} & lex.finding_heads)


def _opens_statement(toks: list[Token], i: int, lex: Lexicon) -> tuple[tuple, bool, bool] | None:
    """(phrase, has its own subject, joined with "and") if a new statement may start at token i."""
    opener, verb = phrase_at(toks, i, lex.openers), phrase_at(toks, i, lex.bare_verbs)
    p = opener or verb
    return (p, opener is not None, _joined(toks, i, lex, p[0])) if p else None


def _new_statement_between(toks: list[Token], lo: int, hi: int, lex: Lexicon) -> bool:
    return any(o[1] and o[2] for o in (_opens_statement(toks, i, lex) for i in range(lo, hi)) if o)


def negation_scope(toks: list[Token], cue_at: int, cue: tuple, start: int, findings: set[int],
                   lex: Lexicon, cfg: GuardrailConfig) -> tuple[str, str | None]:
    """Does the negation at `cue_at` reach the finding at `start`?

    "negated"    it does: nothing but its verb, a list of findings ("لا ... ولا", "or") or few words between
    "closed"     it does not: it has its own object, or "and" + a new subject/verb came first
                 ("ما عندي ضغط | وباخد وارفارين")
    "uncertain"  the wording allows both readings; the reason is returned and the clinician decides"""
    i = first = cue_at + len(cue)
    particle = len(cue) == 1 and cue[0] in lex.answer_negative  # "لا" / "no" / "לא" can also be a whole answer
    has_object, linked, distance = False, False, 0  # linked: a connecting word came after the last object
    while i < start:
        if i in findings:
            has_object, linked = True, False
            i += 1
            continue
        opened = _opens_statement(toks, i, lex)
        if opened and i + len(opened[0]) <= start:
            phrase, own_subject, joined = opened
            after_or = i > 0 and toks[i - 1].norm in lex.alternative
            if joined or has_object:
                if own_subject and not after_or:
                    return "closed", None
                if not after_or:
                    return "uncertain", "it is not clear whether the negation also covers the second verb"
            elif _ARABIC.search(phrase[0]):
                if particle:
                    return "uncertain", "the negative word may be a separate answer, not part of this statement"
                if i - first > 1:
                    return "uncertain", "a new statement may start between the negation and the term"
            elif _HEBREW.search(phrase[0]) and i == first and phrase[0] not in HE_NOT_VERBS:
                pass  # 0.5.0: "לא היה לי קוצר נשימה": לא directly before the verb negates that verb
                # ("לא יש לי" / "לא אני" are not Hebrew: they keep the uncertain reading)
            elif own_subject:
                return "uncertain", "the negative word may belong to a separate answer or statement"
            i += len(phrase)
            continue
        n = toks[i].norm
        if n in lex.neg_changers:
            return "uncertain", "'not only' / 'nothing except' does not negate the term"
        if n in lex.alternative or n in lex.determiners or n in lex.additive:
            follows = i + 1
            while follows < start and toks[follows].norm in lex.determiners:
                follows += 1
            if (n in lex.additive and has_object and follows < start and follows not in findings
                    and not _opens_statement(toks, follows, lex)):
                return "uncertain", "something else was said between the negated finding and this term"
            linked = linked or n not in lex.determiners
            i += 1
            continue
        if has_object and len(n) > 2 and n[0] in "وו":
            return "uncertain", "something else was said between the negated finding and this term"
        distance += 1
        i += 1
    if has_object and not linked and not _joined(toks, start, lex):
        return "uncertain", "two findings follow one negation without a connecting word"
    if distance > cfg.negation_window - 1:
        return "uncertain", SCOPE_WINDOW_NOTE
    return "negated", None


AMBIGUOUS_MA_NOTE = "'ما' after this word can mean 'after' as well as 'not yet'"


def cue_role(toks: list[Token], j: int, p: tuple, lex: Lexicon) -> str:
    """What a negation cue found at token j really is, from the word before it:
    "negation", "conjunction" ("قبل ما يبلش الوجع" = before the pain started) or
    "ambiguous" ("بعد ما" = after / not yet)."""
    if p[0] != "ما" or j == 0:
        return "negation"
    head = set(toks[j - 1].conj)  # "وقبل ما": the head keeps its meaning after "and"
    if head & lex.ma_conj_heads:
        return "conjunction"
    if head & lex.ma_ambiguous_heads:
        return "ambiguous"
    return "negation"


def _negation_cues(toks: list[Token], lo: int, hi: int, lex: Lexicon, skip: set[int] = frozenset()) -> list[tuple]:
    return [(j, p) for j, p in _find_phrases(toks, lo, hi, lex.negation, skip=skip)
            if cue_role(toks, j, p, lex) != "conjunction"]


def _last_negation(toks: list[Token], lo: int, start: int, lex: Lexicon, skip: set[int] = frozenset()) -> tuple | None:
    negs = [(j, p) for j, p in _negation_cues(toks, lo, start, lex, skip=skip) if j + len(p) <= start]
    return negs[-1] if negs else None


def _only_list_items(toks: list[Token], lo: int, hi: int, findings: set[int], lex: Lexicon) -> bool:
    return all(i in findings or toks[i].norm in lex.alternative | lex.additive | lex.determiners for i in range(lo, hi))


def _negated_list(view: SegmentView, lo: int, start: int, lex: Lexicon, cfg: GuardrailConfig) -> tuple | None:
    """"no fever, cough, or headache": a finding in a later, verbless list item of a negated clause."""
    toks, item, has_or = view.tokens, lo, False
    while True:
        if not _only_list_items(toks, item, start if item == lo else prev_end, view.findings, lex):
            return None
        has_or = has_or or toks[item].norm in lex.alternative
        if item == 0 or not toks[item - 1].raw.rstrip().endswith((",", "،")):
            return None
        prev_end = item
        item = clause_bounds(toks, item - 1, item, lex)[0]
        objects = [k for k in range(item, prev_end) if k in view.findings]
        cue = _last_negation(toks, item, objects[-1], lex) if objects else None
        if cue:
            if negation_scope(toks, cue[0], cue[1], objects[-1], view.findings, lex, cfg)[0] != "negated":
                return None
            if has_or:
                return cue, "negated", None
            return cue, "uncertain", "listed after a negated finding, without a word that connects them"


def _statement_type(toks: list[Token], lo: int, hi: int, start: int, negated: bool, lex: Lexicon) -> str:
    if any(t.question for t in toks[lo:hi]):
        return "question"
    for j, p in _find_phrases(toks, lo, start, lex.question_words):
        if len(p) == 1 and p[0] in lex.q_any and negated:
            continue
        if len(p) == 1 and p[0] in lex.q_initial:
            if any(t.norm not in lex.additive for t in toks[lo:j]):
                continue
            if p[0] in ("when", "where", "how", "what") and not (j + 1 < hi and toks[j + 1].norm in lex.q_aux):
                continue
        return "question"
    for j, p in _find_phrases(toks, lo, hi, lex.second_person):
        if len(p) == 1 and p[0] in lex.initial_second_person and j != lo:
            continue
        return "possible_question"
    return "statement"


def _marker_at(toks: list[Token], i: int, phrases: set[tuple]) -> tuple | None:
    """phrase_at with clitic-stripped first word, also for short Hebrew words ("לאח שלי" -> "אח שלי")."""
    n = toks[i].norm
    firsts = set(toks[i].cands) | ({n[1:], n[2:]} if _HEBREW.search(n) and n[:1] in HE_PREFIXES and len(n) > 2 else set())
    best = None
    for p in phrases:
        if p[0] in firsts and i + len(p) <= len(toks) and all(toks[i + k].norm == p[k] for k in range(1, len(p))):
            if best is None or len(p) > len(best):
                best = p
    return best


def analyze_context(views: list[SegmentView], s: int, start: int, end: int,
                    lex: Lexicon, cfg: GuardrailConfig) -> Context:
    view, toks = views[s], views[s].tokens
    lo, hi = clause_bounds(toks, start, end, lex)
    # 0.5.0: a clause cannot end on a determiner: "I didn't have any, fever" is one clause (a disfluent comma)
    while (lo > 0 and toks[lo - 1].raw.rstrip().endswith(",") and toks[lo - 1].norm in lex.determiners
           and toks[lo - 1].norm not in lex.answer_negative and not _ARABIC.search(toks[lo - 1].norm)):
        lo = clause_bounds(toks, lo - 1, lo, lex)[0]
    ctx = Context()

    unc = _find_phrases(toks, lo, hi, lex.uncertainty)
    unc_positions = {j + k for j, p in unc for k in range(len(p))}
    ctx.statement_type = _statement_type(toks, lo, hi, start, _last_negation(toks, lo, start, lex) is not None, lex)

    def hedges_this(j: int, p: tuple) -> bool:
        if j < start:  # "يمكن عندي حرارة | وباخد وارفارين"
            return not _new_statement_between(toks, j + len(p), start, lex)
        about_other = any(k in view.findings for k in range(j + len(p), hi))  # "باخد وارفارين | ويمكن عندي حرارة"
        return not (about_other and (_joined(toks, j, lex, p[0]) or _new_statement_between(toks, end, j, lex)))

    unc = [(j, p) for j, p in unc if hedges_this(j, p)]
    trailing = None
    if hi < len(toks):
        trailing = phrase_at(toks, hi, lex.trailing_hedges)
    elif s + 1 < len(views) and views[s + 1].tokens:
        trailing = phrase_at(views[s + 1].tokens, 0, lex.trailing_hedges)
        if trailing:
            ctx.related_segment_ids = [views[s + 1].seg["id"]]
    if trailing and not unc:
        unc = [(hi, trailing)]
    if unc:
        ctx.polarity, ctx.uncertainty_cue = "uncertain", " ".join(unc[0][1])

    prev = views[s - 1] if s > 0 and views[s - 1].tokens and not views[s - 1].tokens[-1].ends_clause else None

    def negate(cue: tuple, positions: tuple, scope: str, note: str | None) -> None:
        ctx.negation_cue, ctx.negation_positions = " ".join(cue), positions
        if scope == "uncertain":
            ctx.polarity, ctx.scope_note = "uncertain", note
        elif ctx.polarity != "uncertain":
            ctx.polarity = "negated"

    def across(note: str) -> None:
        ctx.cross_segment = True
        ctx.related_segment_ids = sorted({*ctx.related_segment_ids, prev.seg["id"]})
        ctx.scope_note = ctx.scope_note or note

    last = _last_negation(toks, lo, start, lex, skip=unc_positions)
    if last:
        j, p = last
        scope, note = negation_scope(toks, j, p, start, view.findings, lex, cfg)
        if scope != "closed" and toks[j].norm in lex.dependent_cues:  # "ولا" = "nor", but also "or" in questions
            earlier = _last_negation(toks, lo, j, lex)
            before = prev and _last_negation(prev.tokens, 0, len(prev.tokens), lex)
            if not earlier and ctx.statement_type != "statement":
                scope = "closed"
            elif not earlier and before:
                ctx.related_segment_ids = sorted({*ctx.related_segment_ids, prev.seg["id"]})
            elif not earlier and scope == "negated":
                scope, note = "uncertain", "'nor' without an earlier negation"
        if scope == "negated" and cue_role(toks, j, p, lex) == "ambiguous":
            scope, note = "uncertain", AMBIGUOUS_MA_NOTE
        if scope != "closed":
            negate(p, tuple(range(j, j + len(p))), scope, note)
    elif (listed := _negated_list(view, lo, start, lex, cfg)):
        (j, p), scope, note = listed
        negate(p, tuple(range(j, j + len(p))), scope, note)
    elif lo == 0 and prev:
        size = len(prev.tokens)
        k0 = max(0, size - cfg.neighbor_tokens)
        hits = [(j, p) for j, p in _negation_cues(prev.tokens, k0, size, lex) if j + len(p) == size]
        if hits and start < cfg.neighbor_tokens:
            j, p = hits[-1]
            both = prev.tokens + toks  # the statement as it was spoken, across the Whisper boundary
            scope, note = negation_scope(both, j, p, size + start, {size + k for k in view.findings}, lex, cfg)
            if scope != "closed":
                negate(p, (), scope, note)
                across("negation cue at the end of the previous segment (statement split by Whisper)")
        elif toks[0].norm in lex.alternative and _only_list_items(toks, 0, start, view.findings, lex):
            objects = [k for k in range(size) if k in prev.findings]
            cue = _last_negation(prev.tokens, 0, objects[-1], lex) if objects else None
            if cue and negation_scope(prev.tokens, *cue, objects[-1], prev.findings, lex, cfg)[0] != "closed":
                negate(cue[1], (), "uncertain", "continues a negated list from the previous segment")
                across("")

    changed = next((k for k in range(start - 1, max(lo, start - 4) - 1, -1) if set(toks[k].conj) & lex.changers
                    and not _new_statement_between(toks, k + 1, start, lex)), None)
    if changed is not None and not any(k in view.findings for k in range(changed, start)):
        ctx.polarity = "uncertain"
        ctx.scope_note = "a word about stopping or forgetting comes before the term"

    # 0.5.0 Hebrew word order: the term opens the clause and a bare negation closes it ("סחרחורת לא.", "חום אין.")
    if (ctx.polarity == "affirmed" and ctx.statement_type == "statement" and lo == start and end < hi
            and _HEBREW.search(toks[start].norm) and toks[end].norm in ("לא", "אין") and end + 1 == hi):
        ctx.polarity, ctx.negation_cue, ctx.negation_positions = "negated", toks[end].norm, (end,)
        ctx.scope_note = "negation after the term (Hebrew word order)"

    # 0.5.0: "בהתחלה היו שלשולים, אבל עכשיו לא." -- a short closing clause says the finding is over
    if ctx.polarity == "affirmed" and hi < len(toks):
        k = hi + 1 if toks[hi].norm in lex.alternative | {"אבל", "but", "بس", "لكن"} and hi + 1 < len(toks) else hi
        done = phrase_at(toks, k, lex.resolved) or phrase_at(toks, hi, lex.resolved)
        if done:
            start_at = k if phrase_at(toks, k, lex.resolved) == done else hi
            last = start_at + len(done) - 1
            if last == len(toks) - 1 or toks[last].ends_clause:
                ctx.polarity, ctx.uncertainty_cue = "uncertain", " ".join(done)
                ctx.scope_note = "described as past / resolved, not as a current finding"

    # 0.5.0: about someone else ("my dad has got heart disease", "לאחותי יש אלרגיה לאספירין")
    sent_lo = start
    while sent_lo > 0 and not toks[sent_lo - 1].raw.rstrip().endswith((".", "?", "!", "؟")):
        sent_lo -= 1
    other = None
    for j in range(sent_lo, start):
        p = _marker_at(toks, j, lex.other_person)
        if p and j + len(p) <= start:
            other = (j, p)
    if other:
        j, p = other
        mine = any(phrase_at(toks, k, lex.first_person) for k in range(j + len(p), start))
        # "كنت بساعد أخوي ينقل ... ومن يومها بلش الوجع": "and" opening a new clause between the marker and the
        # finding ends the attribution; "my dad has heart disease and diabetes" (a list of findings) does not.
        new_clause = any((toks[k].norm in lex.additive or (len(toks[k].norm) > 2 and toks[k].norm[0] in "وו"
                                                            and toks[k].norm not in lex.finding_heads))
                         and k not in view.findings and k + 1 not in view.findings
                         for k in range(j + len(p), start))
        if not mine and not new_clause:
            ctx.experiencer, ctx.experiencer_cue = "other_person", " ".join(p)

    if ctx.polarity == "affirmed" and ctx.statement_type == "statement":  # "وارفارين ما باخده"
        k = end
        while k < hi and toks[k].norm in {"i", "انا", "אני"}:
            k += 1
        cue = phrase_at(toks, k, lex.negation) if k < hi else None
        if cue and not _joined(toks, k, lex, cue[0]):
            verbs = {p[0] for p in lex.openers | lex.bare_verbs if len(p[0]) > 2}
            rest = toks[k + len(cue):hi]
            if len(rest) <= 2 and all(t.norm.startswith(tuple(verbs)) or t.norm in {"it", "them", "אותו", "אותה"}
                                      for t in rest):
                ctx.polarity, ctx.negation_cue = "uncertain", " ".join(cue)
                ctx.negation_positions = tuple(range(k, k + len(cue)))
                ctx.scope_note = "a negation follows the term"

    # "ما عندي حرارة وأنا صعوبة بالتبول": ASR may write a look-alike of a negation ("وانا" for "ولا") directly
    # before a finding. After an earlier negation in the same statement this reading is plausible, so the
    # finding is not reported as affirmed: the clinician checks the audio. The text is never changed.
    k = start - 1
    if (ctx.polarity == "affirmed" and k >= 0 and toks[k].norm in lex.soundalikes
            and (_last_negation(toks, 0, k, lex) or set(toks[0].conj) & lex.answer_negative)):
        ctx.polarity, ctx.negation_cue, ctx.negation_positions = "uncertain", toks[k].norm, (k,)
        ctx.scope_note = (f"possible misrecognized negation: '{toks[k].norm}' directly before the term may have been "
                          f"'{lex.soundalikes[toks[k].norm]}' (a negation earlier in the statement)")
    return ctx


# --------------------------------------------------------------------------- #
# Warning construction
# --------------------------------------------------------------------------- #
def make_warning(view: SegmentView, wtype: str, severity: str, positions, message: str,
                 details: dict, key: str, *, suggestions: list | None = None,
                 requires_confirmation: bool | None = None) -> dict:
    # Contiguous word span: the quoted text is always the speaker's actual wording.
    covered = sorted({view.tokens[p].word_index for p in positions}) if positions else []
    word_idx = list(range(covered[0], covered[-1] + 1)) if covered else []
    seg = view.seg
    token_idx = word_idx
    own = [view.evidence.get(i) for i in word_idx] if view.basis == "edited_text" else []
    flat = [k for group in own if group for k in group]
    traced = bool(own) and all(own) and flat == list(range(flat[0], flat[-1] + 1))
    if traced or (word_idx and view.basis == "words"):
        start = min(view.units[i][2] for i in word_idx)
        end = max(view.units[i][3] for i in word_idx)
    else:
        start, end = seg["start"], seg["end"]
    text = " ".join(view.units[i][1] for i in word_idx) if word_idx else seg["text"]
    identity = f"{wtype}|{seg['id']}|{word_idx}|{key}"
    if view.basis == "edited_text":
        # The id covers the content: another dose or polarity at the same place is another warning.
        identity += "|edited|" + json.dumps([severity, text, details], sort_keys=True, ensure_ascii=False)
        word_idx = flat if traced else []  # word_indices always point into the ORIGINAL words
        details = {**details, "token_basis": "edited_text", "text_token_indices": token_idx,
                   "timestamps": ("original word timestamps (words unchanged by the edit)" if traced else
                                  "segment bounds (no word timestamps for edited text)")}
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
    if view.basis == "segment_text":
        details = {**details, "token_basis": "segment_text", "timestamps": "segment bounds (no word timestamps)"}
    w = {"id": f"gw_{digest}", "type": wtype, "severity": severity, "source": SOURCE,
         "message": message, "word_indices": word_idx, "start": start, "end": end, "text": text,
         "requires_confirmation": severity != "info" if requires_confirmation is None else requires_confirmation,
         "review_status": "open", "details": details}
    if suggestions is not None:
        w["suggestions"] = suggestions
    return w


def _suggestions(occ: Occurrence, lex: Lexicon, lang: str, cfg: GuardrailConfig) -> list[dict]:
    top = occ.ranked[0][2]
    keep = [r for r in occ.ranked if top - r[2] < cfg.fuzzy_ambiguity_margin]
    conf = set(lex.entries[occ.entry_id].get("confusable_with", []))
    keep += [r for r in occ.ranked if r[0] in conf and r not in keep]
    return [{"text": lex.canonical(e, lang), "term_id": e, "category": lex.category(e), "score": round(sc, 3)}
            for e, _, sc in keep]


def _term_ref(occ: Occurrence, lex: Lexicon, lang: str, view: SegmentView) -> dict:
    return {"term_id": occ.entry_id, "canonical": lex.canonical(occ.entry_id, lang), "category": occ.category,
            "match": occ.kind, "segment_id": view.seg["id"],
            "text": " ".join(view.tokens[p].norm for p in occ.positions)}


# --------------------------------------------------------------------------- #
# Detectors
# --------------------------------------------------------------------------- #
def detect_terms(views, occs, lex, cfg, lang, skip: set) -> list[tuple[int, dict]]:
    """B (exact) and C (fuzzy) term warnings, plus D (negation) for polar terms."""
    out = []
    for o in occs:
        v, ctx = views[o.seg], o.context
        if (o.seg, o.positions) in skip:
            continue
        details = {"term": _term_ref(o, lex, lang, v), **ctx.to_dict()}
        if o.category not in POLAR_CATEGORIES:
            details.update(polarity="not_assessed", negation_cue=None, uncertainty_cue=None, scope_note=None)
        question = ctx.statement_type != "statement"
        if o.kind == "fuzzy":
            sev = "critical" if o.ambiguous and o.category == "medication" else NEAR_MISS_SEVERITY[o.category]
            msg = ("Possible misrecognition of a medical term. Candidates are shown for review and are NOT applied."
                   + (" Several candidates are similar: do not choose automatically." if o.ambiguous else ""))
            out.append((o.seg, make_warning(
                v, "medical_term_near_miss", sev, o.positions, msg,
                {**details, "query": details["term"]["text"], "ambiguous": o.ambiguous,
                 "confusable_with": lex.entries[o.entry_id].get("confusable_with", [])},
                key=f"near|{o.entry_id}", suggestions=_suggestions(o, lex, lang, cfg))))
        if o.category in POLAR_CATEGORIES and ctx.polarity in ("negated", "uncertain"):
            if question:
                sev = "info"
            else:
                sev = "critical" if o.category in ("medication", "condition") else "warning"
            msg = {"negated": "Negated finding: the term is preceded by a negation cue. Confirm that the "
                              "patient does NOT have / take it.",
                   "uncertain": "Uncertain statement or uncertain negation scope. Confirm with the patient record."
                   }[ctx.polarity]
            if ctx.cross_segment:
                msg += " The negation is at the end of the previous segment."
            out.append((o.seg, make_warning(v, "negation", sev, tuple(ctx.negation_positions) + o.positions, msg,
                                            details, key=f"neg|{o.entry_id}")))
        elif o.kind == "exact" and o.category in cfg.medical_term_categories:
            sev = "info" if question else TERM_SEVERITY[o.category]
            msg = (f"{o.category.replace('_', ' ').capitalize()} mentioned"
                   + (" in a question." if question else ". Confirm against the audio / record."))
            if ctx.experiencer == "other_person":
                msg += (f" The sentence is about another person ('{ctx.experiencer_cue}'), e.g. family history: "
                        "do not record it as the patient's own finding without checking.")
            out.append((o.seg, make_warning(v, "medical_term", sev, o.positions, msg, details,
                                            key=f"term|{o.entry_id}")))
    return out


def detect_answers(views, occs, lex) -> list[tuple[int, dict]]:
    """D: a short negative answer ("لا") right after a question about medical terms."""
    out = []
    for s in range(1, len(views)):
        toks = views[s].tokens
        if not toks or not set(toks[0].conj) & lex.answer_negative:
            continue
        asked = [o for o in occs if o.seg == s - 1 and o.context.statement_type != "statement"
                 and o.category in POLAR_CATEGORIES]
        if not asked:
            continue
        terms = sorted({o.entry_id for o in asked})
        out.append((s, make_warning(
            views[s], "negation", "warning", (0,),
            "Short negative answer to a question about several items; which items it negates is uncertain. "
            "Confirm each item.",
            {"answer": toks[0].norm, "answer_to_segment": views[s - 1].seg["id"], "asked_terms": terms,
             "polarity": "negated", "statement_type": "answer", "cross_segment": True,
             "related_segment_ids": [views[s - 1].seg["id"]]},
            key=f"answer|{','.join(terms)}")))
    return out


def detect_medication_denials(views, occs, lex, cfg) -> list[tuple[int, dict]]:
    """D: "I take no medication": a negated GENERIC word for medication (no drug is named)."""
    out, named = [], {(o.seg, p) for o in occs for p in o.positions}
    for v in views:
        toks, i = v.tokens, 0
        while i < len(toks):
            p = phrase_at(toks, i, lex.generic_medication)
            if not p or (v.index, i) in named:
                i += 1
                continue
            span, i = tuple(range(i, i + len(p))), i + len(p)
            ctx = analyze_context(views, v.index, span[0], span[-1] + 1, lex, cfg)
            lo, hi = clause_bounds(toks, span[0], span[-1] + 1, lex)
            about_allergy = any(set(t.cands) & lex.allergy_keywords for t in toks[lo:hi])
            asked = (ctx.statement_type == "possible_question" or any(t.question for t in toks[lo:hi])
                     or bool(_find_phrases(toks, lo, hi, lex.second_person)))
            if ctx.negation_cue is None or ctx.polarity == "affirmed" or about_allergy or asked:
                continue
            ctx.statement_type = "statement"  # "any" / "do not" are not question words in a denial
            details = {"term": {"term_id": "generic_medication", "canonical": None, "category": "medication",
                                "match": "exact", "segment_id": v.seg["id"], "text": " ".join(p)}, **ctx.to_dict()}
            out.append((v.index, make_warning(
                v, "negation", "warning", tuple(ctx.negation_positions) + span,
                ("Patient denies taking medication. Confirm (a 'no regular medication' statement is clinically relevant)."
                 if ctx.polarity == "negated" else "It is not clear whether the patient denies taking medication. Confirm."),
                details, key="neg|generic_medication")))
    return out


def _word_value(tok: "Token", lex: Lexicon, *, prefix_ok: bool) -> float | None:
    n = tok.norm
    if n in lex.he_numbers:
        return float(lex.he_numbers[n])
    if n in lex.numbers and not _ARABIC.search(n):
        return float(lex.numbers[n])
    if prefix_ok and _HEBREW.search(n) and n[:1] in "ובלמהכש" and n[1:] in lex.he_numbers:
        return float(lex.he_numbers[n[1:]])  # "מחמישה", "לעשרה", "ושש"
    return None


def parse_number_words(toks: list[Token], i: int, lex: Lexicon) -> tuple[float, int] | None:
    """0.5.0: Hebrew / English number words, compounds without "and" ("thirty seven", "מאה חמישים",
    "שמונה מאות שבעים וחמישה", "מאה ושמונה עשרה", "שלושים ותשע נקודה ארבע", "שתיים וחצי")."""
    value = _word_value(toks[i], lex, prefix_ok=True)
    if value is None:
        return None
    last, j = value, i + 1
    while j < len(toks):
        w = toks[j].norm
        if w == "and" and j + 1 < len(toks) and _word_value(toks[j + 1], lex, prefix_ok=False) is not None:
            j += 1
            continue
        joined = _HEBREW.search(w) and w.startswith("ו") and len(w) > 2
        base = w[1:] if joined else w
        nv = _word_value(toks[j], lex, prefix_ok=False) if not joined else (
            float(lex.he_numbers[base]) if base in lex.he_numbers else None)
        if base in lex.word_multipliers and last < 1000:
            mult = lex.word_multipliers[base]
            value, last = value - last + last * mult, last * mult
        elif w in lex.teen_markers and 1 <= last < 10:
            value, last = value + 10, last + 10
        elif w in lex.decimal_markers and j + 1 < len(toks):
            d = toks[j + 1]
            dv = float(d.norm) if d.is_number else _word_value(d, lex, prefix_ok=False)
            if dv is None or not dv.is_integer() or value != int(value):
                break
            value = float(f"{int(value)}.{int(dv)}")
            j += 2
            break
        elif joined and base in lex.word_fractions:
            value += lex.word_fractions[base]
            j += 1
            break
        elif nv is not None and nv < last and (last >= 100 or last % 10 == 0) and nv < 10 ** len(str(int(last % 1000 or last))):
            value, last = value + nv, nv
        else:
            break
        j += 1
    return value, j - i


def parse_number(toks: list[Token], i: int, lex: Lexicon) -> tuple[float, int] | None:
    t = toks[i]
    if not t.is_number and not _ARABIC.search(t.norm):
        return parse_number_words(toks, i, lex)
    # 0.5.0: Arabic preposition ل/ب on a number word ("لألف ملغ", "بخمسة"), only when the rest is a number word
    bare = t.norm[1:] if (len(t.norm) > 3 and t.norm[0] in "لب" and t.norm not in lex.numbers
                          and t.norm[1:] in lex.numbers.keys() | lex.multipliers.keys()) else t.norm
    if t.is_number:
        value = float(t.norm)
    elif bare in lex.numbers:
        value = float(lex.numbers[bare])
    elif bare in lex.multipliers:
        value = float(lex.multipliers[bare])
    elif t.norm in lex.fractions:
        value = float(lex.fractions[t.norm])
    else:
        return None
    j = i + 1
    while j < len(toks):
        w = toks[j].norm
        if (toks[j].is_number and value.is_integer() and toks[j].word_index != t.word_index
                and re.match(r"^\s*[.,٫]\d", toks[j].raw)):
            value = float(f"{int(value)}.{w}")  # Whisper split "37.5" into "37" + ".5"
            j += 1
            continue
        tail = w[1:] if w.startswith("و") else None
        if w in lex.multipliers and value < 100:
            value = (value or 1) * lex.multipliers[w]
        elif tail and tail in lex.numbers:
            value += lex.numbers[tail]
        elif tail and tail in lex.multipliers:
            value += lex.multipliers[tail]
        elif tail and tail in lex.fractions:
            value += lex.fractions[tail]
        else:
            break
        j += 1
    return value, j - i


def _fmt(v: float):
    return int(v) if float(v).is_integer() else round(v, 3)


def _nearest_medication(occs, views, s, before: int, after: int, cfg) -> Occurrence | None:
    """Medication a value/frequency most plausibly belongs to. Order: preceding
    in the same segment, end of the previous segment (statement split by
    Whisper), then directly following ("500 ملغ ميتفورمين"). The link type is
    reported so the reviewer can judge it."""
    same = [o for o in occs if o.seg == s and o.category == "medication"]
    prior = [o for o in same if o.positions[-1] < before and before - o.positions[-1] <= cfg.context_window + 1]
    if prior:
        return max(prior, key=lambda o: o.positions[-1])
    if before < cfg.context_window and s > 0:
        prev = [o for o in occs if o.seg == s - 1 and o.category == "medication"]
        if prev:
            return max(prev, key=lambda o: o.positions[-1])
    nxt = [o for o in same if o.positions[0] >= after and o.positions[0] - after <= 2]
    if nxt:
        return min(nxt, key=lambda o: o.positions[0])
    return None


def _med_link(med: Occurrence | None, s: int, pos: int) -> str | None:
    if med is None:
        return None
    if med.seg != s:
        return "previous_segment"
    return "preceding" if med.positions[0] < pos else "following"


def _separated(toks: list[Token], lo: int, hi: int, lex: Lexicon) -> bool:
    """Does a clause end or a 'but' lie between token lo (inclusive) and hi (exclusive)?"""
    return (any(toks[k].ends_clause for k in range(lo, hi))
            or any(set(toks[k].conj) & lex.breakers for k in range(lo + 1, hi)))


ANSWER_FILLERS = {"uh", "um", "er", "erm", "ah", "eh", "אה", "אמ", "אממ", "אהה"}  # Arabic fillers: unchanged (none)


def _vital_keyword(views, s, i, lex, cfg) -> tuple[str, str, bool, tuple] | None:
    """(kind, keyword, from previous segment, keyword positions in segment s) for the number at token i.
    The keyword must belong to the number's own clause: "ما عندي سكري بس عندي ضغط ..." does not make a later
    number a glucose value."""
    toks = views[s].tokens
    best = None
    for j in range(max(0, i - cfg.context_window), i):
        for kind, phrases in lex.vital_keywords.items():
            p = phrase_at(toks, j, phrases, full_cands=True)
            if (p and j + len(p) <= i and (best is None or j >= best[0])
                    and not _separated(toks, j + len(p) - 1, i, lex)):
                best = (j, kind, " ".join(p), len(p))
    if best:
        return best[1], best[2], False, tuple(range(best[0], best[0] + best[3]))
    first = 0
    while first < i and toks[first].norm in ANSWER_FILLERS:  # 0.5.0: "Uh, thirty seven" answers the question
        first += 1
    if i - first < cfg.context_window and s > 0 and not _separated(toks, first, i, lex):
        prev = views[s - 1].tokens
        # 0.5.0: a question that ends the previous segment is the number's context ("What was your temperature?")
        asked = bool(prev) and prev[-1].question
        for j in range(len(prev) - 1, max(-1, len(prev) - 1 - (cfg.context_window - (i - first))), -1):
            for kind, phrases in lex.vital_keywords.items():
                p = phrase_at(prev, j, phrases, full_cands=True)
                if p and not _separated(prev, j + len(p) - 1, len(prev) - (1 if asked else 0), lex):
                    return kind, " ".join(p), True, ()
    return None


def number_role(toks: list[Token], i: int, end: int, unit, lex: Lexicon) -> tuple[str, int]:
    """What a number (tokens i..end, unit already read) describes, and how many time-unit tokens follow it:
    "duration"   "من تلات سنين", "صارلي 5 أيام"  -> not a measurement and not a dose
    "interval"   "كل 6 ساعات"                    -> a dosing frequency
    "clock_time" "الساعة 8"                      -> not a measurement
    "value"      anything else (dose, measurement, or unclassified)"""
    if unit is not None:
        return "value", 0
    if i > 0 and toks[i - 1].norm in lex.clock_markers:
        return "clock_time", 0
    tu = phrase_at(toks, end, lex.time_units) if end < len(toks) else None
    if tu:
        return ("interval" if i > 0 and set(toks[i - 1].conj) & lex.interval_markers else "duration"), len(tu)
    return "value", 0


def detect_critical_values(views, occs, lex, cfg, lang) -> tuple[list, set]:
    """E: dosages, frequencies, glucose, temperature, BP, pulse, SpO2."""
    out, covered_terms = [], set()
    term_pos = {(o.seg, p) for o in occs for p in o.positions}
    for v in views:
        s, toks = v.index, v.tokens
        freq_pos = set()
        i = 0
        while i < len(toks):  # frequencies first (they contain numbers: "3 مرات باليوم")
            p = phrase_at(toks, i, set(lex.frequencies))
            if not p:
                i += 1
                continue
            span = tuple(range(i, i + len(p)))
            freq_pos |= set(span)
            med = _nearest_medication(occs, views, s, i, i + len(p), cfg)
            details = {"category": "frequency", "frequency": lex.frequencies[p], "value_text": " ".join(p),
                       "medication": _term_ref(med, lex, lang, views[med.seg]) if med else None,
                       "medication_link": _med_link(med, s, i),
                       "related_segment_ids": [views[med.seg].seg["id"]] if med and med.seg != s else []}
            out.append((s, make_warning(v, "critical_value", "warning", span,
                                        "Medication frequency. Confirm against the audio.", details,
                                        key=f"freq|{lex.frequencies[p]}")))
            i += len(p)
        i = 0
        while i < len(toks):
            if i in freq_pos or (s, i) in term_pos:
                i += 1
                continue
            m = _NUM_UNIT_RE.match(toks[i].norm)
            parsed = parse_number(toks, i, lex) if not m else (float(m.group(1)), 1)
            if not parsed:
                i += 1
                continue
            value, n = parsed
            end = i + n
            unit, unit_text = None, None
            if m and (m.group(2),) in lex.units:
                unit, unit_text = lex.units[(m.group(2),)], m.group(2)
            elif end < len(toks):
                up = phrase_at(toks, end, set(lex.units))
                if up:
                    unit, unit_text = lex.units[up], " ".join(toks[end + k].raw for k in range(len(up)))
                    end += len(up)
            role, after = number_role(toks, i, end, unit, lex)
            med = _nearest_medication(occs, views, s, i, end, cfg)
            if role == "interval":  # "كل 6 ساعات": how often, not how much
                span = tuple(range(i - 1, end + after))
                details = {"category": "frequency", "frequency": "interval", "interval_value": _fmt(value),
                           "interval_unit": " ".join(toks[end + k].norm for k in range(after)),
                           "value_text": " ".join(dict.fromkeys(toks[k].raw for k in span)),
                           "medication": _term_ref(med, lex, lang, views[med.seg]) if med else None,
                           "medication_link": _med_link(med, s, i),
                           "related_segment_ids": [views[med.seg].seg["id"]] if med and med.seg != s else []}
                out.append((s, make_warning(v, "critical_value", "warning", span,
                                            "Medication frequency (dosing interval). Confirm against the audio.",
                                            details, key=f"freq|interval|{_fmt(value)}")))
            if role != "value":  # durations and clock times are neither doses nor measurements
                i = end + after
                continue
            kw = _vital_keyword(views, s, i, lex, cfg)
            value_text = " ".join(dict.fromkeys(toks[k].raw for k in range(i, i + n)))
            details = {"value_text": value_text, "parsed_value": _fmt(value),
                       "parsed_value_note": "Derived from the transcript wording; verify against the audio.",
                       "unit_text": unit_text, "unit": unit[0] if unit else None, "unit_stated": unit is not None,
                       "medication": _term_ref(med, lex, lang, views[med.seg]) if med else None,
                       "medication_link": _med_link(med, s, i),
                       "related_segment_ids": []}
            category = None
            if unit and unit[1] == "dosage":
                category, msg = "dosage", "Medication dose. Confirm value and unit."
            elif kw and kw[0] == "blood_pressure":
                category, msg = "blood_pressure", "Blood pressure reading. Confirm both values."
                k = end + (1 if end < len(toks) and toks[end].norm in ("على", "over", "על") else 0)
                second = parse_number(toks, k, lex) if k < len(toks) else None
                details["systolic"] = _fmt(value)
                if second:
                    details["diastolic"] = _fmt(second[0])
                    end = k + second[1]
                    details["value_text"] = " ".join(dict.fromkeys(toks[q].raw for q in range(i, end)))
            elif kw:
                category = kw[0]
                msg = {"temperature": "Temperature value.", "blood_glucose": "Blood glucose value.",
                       "pulse": "Pulse value.", "oxygen_saturation": "Oxygen saturation value."}[category]
                msg += " Confirm the value" + (" (no unit stated; unit not inferred)." if not unit else ".")
            elif med:
                category, msg = "dosage", "Number next to a medication without a unit. The unit is NOT inferred."
            if category is None:
                i = end
                continue
            if kw:
                details["keyword"] = kw[1]
                if kw[2] and s > 0:
                    details["related_segment_ids"].append(views[s - 1].seg["id"])
            if med and med.seg != s:
                details["related_segment_ids"].append(views[med.seg].seg["id"])
            rng = TYPICAL_RANGES.get("systolic" if category == "blood_pressure" else category)
            if rng:
                details["outside_typical_range"] = not (rng[0] <= value <= rng[1])
            details["category"] = category
            out.append((s, make_warning(v, "critical_value", "critical", tuple(range(i, end)), msg, details,
                                        key=f"value|{category}")))
            if category == "blood_pressure":  # only the keyword itself ("ضغطي 140") is not a hypertension mention
                covered_terms |= {(s, q) for q in kw[3]}
            i = end
    return out, covered_terms


ALLERGEN_LINKS = {"من", "to", "of", "for", "ל"}


def _allergen_window(toks: list[Token], i: int, lex: Lexicon) -> range:
    """Where the allergen of the allergy word at i can be: not beyond its own statement
    ("عندي حساسية | وباخد وارفارين" is not an allergy to warfarin)."""
    end = min(len(toks), i + 6)
    for k in range(i + 1, end):
        linked = toks[k].norm in ALLERGEN_LINKS
        if (toks[k - 1].ends_clause and not linked) or set(toks[k].conj) & lex.breakers:
            return range(i + 1, k)
        if _opens_statement(toks, k, lex) and toks[k - 1].norm not in lex.subordinators and not (
                k + 1 < len(toks) and toks[k + 1].norm in ALLERGEN_LINKS):
            return range(i + 1, k)
    return range(i + 1, end)


def _more_allergens(occs, view: SegmentView, first: "Occurrence", lex: Lexicon) -> list["Occurrence"]:
    """"حساسية من البنسلين والأسبرين": drugs joined directly to the allergen belong to the same statement."""
    out, at = [], first.positions[-1] + 1
    while True:
        k = at
        while k < len(view.tokens) and view.tokens[k].norm in lex.alternative | lex.additive | ALLERGEN_LINKS | {"ولا"}:
            k += 1
        nxt = next((o for o in occs if o.seg == view.index and o.category == "medication" and o.positions[0] == k), None)
        if nxt is None or (k == at and not _joined(view.tokens, k, lex)):
            return out
        out.append(nxt)
        at = nxt.positions[-1] + 1


def detect_allergies(views, occs, lex, cfg, lang) -> tuple[list, set]:
    """F: allergy statements and questions."""
    out, allergen_spans = [], set()
    for v in views:
        s, toks = v.index, v.tokens
        for i, t in enumerate(toks):
            if not set(t.cands) & lex.allergy_keywords:
                continue
            ctx = analyze_context(views, s, i, i + 1, lex, cfg)
            window = _allergen_window(toks, i, lex)
            generic = any(toks[k].norm in ("اي", "any", "שום") for k in window)
            allergen, cross = None, False
            meds = [o for o in occs if o.seg == s and o.category == "medication" and o.positions[0] in window]
            if meds:
                allergen = min(meds, key=lambda o: o.positions[0])
            else:
                for k in window:
                    hit = next((c for c in toks[k].cands if c in lex.allergen_index), None)
                    if hit:
                        eid = sorted(lex.allergen_index[hit])[0]
                        allergen = Occurrence(s, (k,), eid, "allergen", "exact", hit)
                        break
            if allergen is None and not generic and i >= len(toks) - 2 and s + 1 < len(views):
                nxt = [o for o in occs if o.seg == s + 1 and o.category == "medication" and o.positions[0] < 4
                       and not any(_opens_statement(views[s + 1].tokens, k, lex) for k in range(o.positions[0]))]
                if nxt:
                    allergen, cross = nxt[0], True
            if generic and ctx.statement_type == "statement" and ctx.polarity == "affirmed":
                ctx.statement_type = "possible_question"  # "allergic to ANY drug" without negation
            named = [allergen]
            if allergen and allergen.category == "medication" and allergen.seg == s:
                named += _more_allergens(occs, v, allergen, lex)
            for allergen in named:
                positions = (i,) + (allergen.positions if allergen and allergen.seg == s else ())
                positions = tuple(sorted(set(positions) | set(ctx.negation_positions)))
                a_ref = None
                if allergen:
                    a_ref = {"term_id": allergen.entry_id, "canonical": lex.canonical(allergen.entry_id, lang),
                             "category": allergen.category, "match": allergen.kind,
                             "segment_id": views[allergen.seg].seg["id"]}
                    allergen_spans.add((allergen.seg, allergen.positions))
                if ctx.statement_type != "statement":
                    sev, conf = "info", False
                    msg = "Allergy question (not a confirmed allergy)."
                elif ctx.polarity == "negated":
                    sev, conf = "warning", True
                    msg = "Patient denies allergy. Confirm (a 'no known allergies' statement is clinically relevant)."
                elif ctx.polarity == "uncertain":
                    sev, conf = "warning", True
                    msg = "Uncertain allergy statement. Confirm with the patient record."
                elif allergen and allergen.category == "medication":
                    sev, conf = "critical", True
                    msg = "Medication allergy stated. Clinician confirmation required."
                else:
                    sev, conf = "warning", True
                    msg = ("Allergy stated" + (" (non-drug allergen)." if allergen else
                                               " without an identifiable allergen.") + " Confirm.")
                if allergen and allergen.kind == "fuzzy":
                    msg += " The allergen name looks misrecognized; candidates are suggested, not applied."
                if ctx.experiencer == "other_person":
                    msg += (f" The allergy is attributed to another person ('{ctx.experiencer_cue}'), not the patient. "
                            "Confirm whose allergy it is.")
                details = {**ctx.to_dict(), "allergen": a_ref, "generic_any": generic}
                if cross:
                    details["cross_segment"] = True
                    details["related_segment_ids"] = [views[s + 1].seg["id"]]
                out.append((s, make_warning(
                    v, "allergy", sev, positions, msg, details,
                    key=f"allergy|{a_ref['term_id'] if a_ref else 'none'}",
                    suggestions=_suggestions(allergen, lex, lang, cfg) if allergen and allergen.kind == "fuzzy" else None,
                    requires_confirmation=conf)))
    return out, allergen_spans


def detect_non_speech(views) -> list[tuple[int, dict]]:
    """G: text recognized where no voice was measured. Whisper's own scores look normal in this case."""
    out = []
    for v in views:
        flag = next((w for w in v.seg.get("warnings", []) if w.get("source") != SOURCE
                     and w["type"] == "possible_hallucination"), None)
        if flag and v.tokens:
            out.append((v.index, make_warning(
                v, "possible_hallucination", "critical", tuple(t.pos for t in v.tokens),
                "Little or no human voice was found in the audio of this segment. Speech recognition can invent text "
                "for silence or noise. Listen, then confirm the words or mark the segment as not speech.",
                dict(flag.get("details") or {}), key="no_voice")))
    return out


REPEAT_LOOKBACK = 6        # earlier review units compared (a question/answer pair and its repeat)
REPEAT_MIN_TOKENS = 3      # "Yes." / "Any allergies?" alone are not flagged
REPEAT_LEADERS = {"and", "so", "ok", "okay", "right", "um", "uh", "ו", "אז", "טוב", "و", "طيب", "يعني"}
ZERO_DURATION_TEXT_S = 0.05
ZERO_DURATION_FILLERS = {"uh", "um", "er", "erm", "ah", "okay", "ok", "yeah", "so", "and", "i", "well", "right",
                         "אה", "אמ", "אממ", "טוב", "אוקיי", "יעני", "اه", "يعني", "طيب", "اوكي", "امم"}


def _shape(v: "SegmentView", lex: Lexicon) -> tuple[tuple, tuple]:
    """(word shape with numbers replaced, the numbers) of a review unit, leading connectors ignored."""
    toks = v.tokens
    k = 0
    while k < len(toks) and toks[k].norm in REPEAT_LEADERS:
        k += 1
    shape, values = [], []
    while k < len(toks):
        parsed = parse_number(toks, k, lex)
        if parsed:
            shape.append("#")
            values.append(_fmt(parsed[0]))
            k += parsed[1]
        else:
            shape.append(toks[k].norm)
            k += 1
    return tuple(shape), tuple(values)


def detect_repetitions(views, lex) -> list[tuple[int, dict]]:
    """G (0.5.0): ASR can write a sentence it already wrote, sometimes with another number ("Do you take it three
    times a day? Yes ... Do you take it four times a day? Yes" when one question was asked). A unit that repeats
    one of the previous units (same words, leading "and/so" ignored, numbers compared separately) AND carries
    medical content is flagged; with different numbers it is critical. Nothing is removed automatically."""
    out = []
    shapes = [_shape(v, lex) for v in views]
    for v in views:
        shape, values = shapes[v.index]
        if len([w for w in shape if w != "#"]) < REPEAT_MIN_TOKENS:
            continue
        medical = bool(v.findings) or bool(values) or any(
            phrase_at(v.tokens, k, set(lex.frequencies)) for k in range(len(v.tokens)))
        if not medical:
            continue
        earlier = next((w for w in reversed(views[max(0, v.index - REPEAT_LOOKBACK):v.index])
                        if shapes[w.index][0] == shape), None)
        if earlier is None:
            continue
        conflict = shapes[earlier.index][1] != values
        out.append((v.index, make_warning(
            v, "possible_hallucination", "critical" if conflict else "warning", tuple(t.pos for t in v.tokens),
            ("This segment repeats an earlier segment with DIFFERENT numbers. Speech recognition may have invented "
             "one of them. Listen and keep only what was said." if conflict else
             "This segment repeats an earlier segment word for word and contains medical content. Speech "
             "recognition sometimes repeats text that was said once. Listen: keep it if it was really said twice, "
             "otherwise mark it as not said."),
            {"reason": "repeated_text", "repeats_segment": earlier.seg["id"], "conflicting_numbers": conflict,
             "numbers": list(values), "earlier_numbers": list(shapes[earlier.index][1]),
             "related_segment_ids": [earlier.seg["id"]]},
            key=f"repeat|{earlier.seg['id']}", requires_confirmation=True)))
    return out


def detect_zero_duration_text(views) -> list[tuple[int, dict]]:
    """G (0.5.0): text whose segment has no duration. Never seen in beam-search output of the evaluation, frequent
    in greedy output next to invented text: there is no audio behind these words."""
    out = []
    for v in views:
        seg = v.seg
        if v.tokens and v.basis != "edited_text" and seg["end"] - seg["start"] < ZERO_DURATION_TEXT_S:
            filler = all(t.norm in ZERO_DURATION_FILLERS for t in v.tokens)  # "uh," / "Okay." carry no content
            out.append((v.index, make_warning(
                v, "possible_hallucination", "info" if filler else "warning", tuple(t.pos for t in v.tokens),
                "These words have no duration in the audio (start = end). Speech recognition may have invented "
                "them. Listen, then confirm the words or mark them as not said.",
                {"reason": "zero_duration_text", "start": seg["start"], "end": seg["end"], "filler_only": filler},
                key="zero_duration", requires_confirmation=not filler)))
    return out


HE_LO_BEFORE = {"יש", "אין"}
HE_LO_AFTER = {"כואב", "כואבת", "שכואב", "שכואבת"}


def detect_hebrew_lo_homophone(views) -> list[tuple[int, dict]]:
    """G (0.5.0): לא (not) and לו (to him / his) sound the same. "לא" or "שלא" directly before יש/אין, or right
    after כואב, is not normal Hebrew; ASR probably wrote לא for לו ("לאבא שלא יש אלרגיה", "שכואב לא באוזן").
    A wrong negation can flip a finding, so the clinician listens. The text is not changed."""
    out = []
    for v in views:
        toks = v.tokens
        for k, t in enumerate(toks):
            if t.norm not in ("לא", "שלא") or t.ends_clause:
                continue
            nxt = toks[k + 1].norm if k + 1 < len(toks) else None
            prev = toks[k - 1] if k > 0 else None
            if nxt in HE_LO_BEFORE or (prev is not None and not prev.ends_clause and prev.norm in HE_LO_AFTER):
                said = "שלו" if t.norm == "שלא" else "לו"
                out.append((v.index, make_warning(
                    v, "negation", "warning", (k,),
                    f"'{t.norm}' here is unusual Hebrew: it may be '{said}' (to him / his), which sounds the same. "
                    "A wrong negation changes the meaning. Listen and correct if needed.",
                    {"polarity": "uncertain", "statement_type": "statement", "negation_cue": t.norm,
                     "scope_note": f"possible homophone: '{t.norm}' / '{said}'", "reason": "hebrew_lo_homophone"},
                    key=f"lo_homophone|{k}")))
    return out


def detect_low_confidence(views, cfg, medical_words: set) -> list[tuple[int, dict]]:
    """A: word probabilities below the threshold (values preserved as given)."""
    out = []
    for v in views:
        if not v.seg["words"]:
            out.append((v.index, make_warning(
                v, "low_confidence", "info", (), "Word-level confidence is unavailable for this segment.",
                {"reason": "word_confidence_unavailable"}, key="missing", requires_confirmation=False)))
            continue
        for wi, raw, _, _, prob in v.units:
            if prob is None and v.basis == "edited_text":
                continue  # typed by the clinician: there is no ASR confidence, and none is invented
            if prob is None:
                pos = next(t.pos for t in v.tokens if t.word_index == wi) if any(
                    t.word_index == wi for t in v.tokens) else None
                out.append((v.index, make_warning(
                    v, "low_confidence", "info", (pos,) if pos is not None else (),
                    "Word confidence is missing.", {"probability": None, "reason": "missing"},
                    key=f"missing|{wi}", requires_confirmation=False)))
                continue
            if prob >= cfg.low_confidence_threshold:
                continue
            positions = tuple(t.pos for t in v.tokens if t.word_index == wi)
            medical = (v.index, wi) in medical_words
            out.append((v.index, make_warning(
                v, "low_confidence", "warning" if medical else "info", positions,
                "Low Whisper word confidence" + (" inside a medical span." if medical else "."),
                {"probability": prob, "threshold": cfg.low_confidence_threshold,
                 "overlaps_medical_span": medical,
                 "note": "Whisper word probability is a decoder score, not a calibrated probability of correctness."},
                key=f"lowconf|{wi}", requires_confirmation=medical)))
    return out


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
PROTECTED_SEGMENT_FIELDS = ("id", "start", "end", "text", "lang", "lang_source", "corrected", "original_text",
                            "confidence", "words")


def _assert_preserved(before: dict, after: dict) -> None:
    if (before["review_status"] != after["review_status"] or before["asr"] != after["asr"]
            or len(before["segments"]) != len(after["segments"])):
        raise RuntimeError("guardrails modified protected transcript fields")
    for a, b in zip(before["segments"], after["segments"]):
        if any(a.get(k) != b.get(k) for k in (*PROTECTED_SEGMENT_FIELDS, "source")):
            raise RuntimeError(f"guardrails modified protected fields of {a['id']}")
        if [w for w in a["warnings"] if w.get("source") != SOURCE] != \
                [w for w in b["warnings"] if w.get("source") != SOURCE]:
            raise RuntimeError(f"guardrails modified non-guardrail warnings of {a['id']}")


def run_detectors(t: dict, cfg: GuardrailConfig, lex: Lexicon) -> list[tuple[int, dict]]:
    lang = t["language"]["code"]
    views = [tokenize(i, s) for i, s in enumerate(t["segments"])]
    occs: list[Occurrence] = []
    for v in views:
        exact = find_exact(v, lex)
        covered = {p for o in exact for p in o.positions}
        occs += exact + find_fuzzy(v, covered, lex, cfg)
    for v in views:
        v.findings = {p for o in occs if o.seg == v.index for p in o.positions} | {
            t.pos for t in v.tokens if set(t.cands) & (lex.allergy_keywords | set(lex.allergen_index))
            or phrase_at(v.tokens, t.pos, lex.generic_medication)}
    for o in occs:
        o.context = analyze_context(views, o.seg, o.positions[0], o.positions[-1] + 1, lex, cfg)
    allergy, allergen_spans = detect_allergies(views, occs, lex, cfg, lang)
    values, bp_keyword_spans = detect_critical_values(views, occs, lex, cfg, lang)
    skip = set(allergen_spans)
    skip |= {(o.seg, o.positions) for o in occs if o.category == "condition"
             and any((o.seg, p) in bp_keyword_spans for p in o.positions)}
    found = allergy + values + detect_terms(views, occs, lex, cfg, lang, skip) + detect_answers(views, occs, lex)
    found += detect_medication_denials(views, occs, lex, cfg)
    if lang == "he":
        found += detect_hebrew_lo_homophone(views)
    medical_words = {(s, i) for s, w in found if w["type"] != "low_confidence" for i in _view_indices(w)}
    return (found + detect_non_speech(views) + detect_repetitions(views, lex) + detect_zero_duration_text(views)
            + detect_low_confidence(views, cfg, medical_words))


# --------------------------------------------------------------------------- #
# Warning identity
# --------------------------------------------------------------------------- #
LOCATION_DETAILS = ("token_basis", "text_token_indices", "timestamps")


def _view_indices(w: dict) -> list[int]:
    """Positions of a warning in the text it was detected in (original words or edited text)."""
    return w.get("details", {}).get("text_token_indices", w.get("word_indices", []))


def content_signature(w: dict) -> str:
    """What a warning says, without where it is: equal signatures = the same finding."""
    details = {k: v for k, v in w.get("details", {}).items() if k not in LOCATION_DETAILS}
    return json.dumps([w["type"], w["severity"], bool(w.get("requires_confirmation")), norm(w["text"]), details],
                      sort_keys=True, ensure_ascii=False)


def _is_blocking(w: dict) -> bool:
    return bool(w.get("requires_confirmation")) or w.get("severity") == "critical"


def _unique(warnings) -> list[dict]:
    return list({w["id"]: w for w in reversed(list(warnings))}.values())[::-1]


def _set_guardrail_warnings(seg: dict, guard: list[dict]) -> None:
    keep = [w for w in seg["warnings"] if w.get("source") != SOURCE]
    seg["warnings"] = keep + sorted(guard, key=lambda w: (w["start"], TYPE_ORDER.get(w["type"], 99), w["id"]))


def warning_summary(t: dict) -> dict:
    all_guard = [w for s in t["segments"] for w in s["warnings"] if w.get("source") == SOURCE]
    count = lambda key: {k: sum(1 for w in all_guard if w[key] == k)  # noqa: E731
                         for k in sorted({w[key] for w in all_guard})}
    return {"total": len(all_guard), "by_type": count("type"), "by_severity": count("severity"),
            "requires_confirmation": sum(w["requires_confirmation"] for w in all_guard),
            "open_critical": sum(w["severity"] == "critical" and w["review_status"] == "open" for w in all_guard)}


def analyze_transcript(transcript: dict, config: GuardrailConfig | None = None,
                       lexicon: Lexicon | None = None) -> dict:
    """Return a new, validated transcript with guardrail warnings (input untouched)."""
    validate_transcript(transcript)
    cfg = config or GuardrailConfig()
    lex = lexicon or Lexicon.load(cfg.lexicon_path)
    t = copy.deepcopy(transcript)
    found = run_detectors(t, cfg, lex)

    for idx, seg in enumerate(t["segments"]):
        existing = seg["warnings"]
        previous = {w["id"]: w for w in existing if w.get("source") == SOURCE and "id" in w}
        by_content: dict[str, list[dict]] = {}
        for w in previous.values():
            by_content.setdefault(content_signature(w), []).append(w)
        fresh: dict[str, dict] = {}
        for w in _unique(w for s, w in found if s == idx):
            same = by_content.get(content_signature(w))
            if same:  # re-analysis keeps the identity and the clinician's decision of the same finding
                old = next((o for o in same if o["id"] == w["id"]), same[0])
                same.remove(old)
                w["id"], w["review_status"] = old["id"], old.get("review_status", "open")
                if "resolution" in old:
                    w["resolution"] = copy.deepcopy(old["resolution"])
            fresh[w["id"]] = w
        carried = [w for wid, w in previous.items() if wid not in fresh and w.get("review_status", "open") != "open"]
        _set_guardrail_warnings(seg, [*fresh.values(), *carried])

    t["guardrails"] = {"version": GUARDRAILS_VERSION, "lexicon_version": lex.version, "config": cfg.to_dict(),
                       "summary": warning_summary(t)}
    validate_transcript(t)
    _assert_preserved(transcript, t)
    return t


# --------------------------------------------------------------------------- #
# Refresh after a clinician edit
# --------------------------------------------------------------------------- #
@dataclass
class WarningChanges:
    """Difference between the active warnings before and after an edit: (segment id, warning)."""
    added: list = field(default_factory=list)
    superseded: list = field(default_factory=list)  # no longer true for the current text (not resolved by it)
    reopened: list = field(default_factory=list)    # same finding, but its wording context changed


def _clause(view: SegmentView, w: dict, lex: Lexicon) -> str | None:
    """Normalized clause around a warning; None when its position in this text is unknown."""
    if (view.basis == "edited_text") != ("text_token_indices" in w.get("details", {})):
        return None
    wanted = set(_view_indices(w))
    pos = [t.pos for t in view.tokens if t.word_index in wanted]
    if not pos:
        return None
    lo, hi = clause_bounds(view.tokens, pos[0], pos[-1] + 1, lex)
    return " ".join(t.norm for t in view.tokens[lo:hi])


def is_applied_suggestion(w: dict) -> bool:
    """Record of a suggestion the clinician applied: its wording was replaced, so it is never re-detected."""
    return w.get("resolution", {}).get("action") == "accepted_suggestion"


def refresh_after_edit(t: dict, index: int, before: dict, *, keep_ids: frozenset = frozenset()) -> WarningChanges:
    """Update the guardrail warnings of `t` IN PLACE after the text of segment `index` changed.

    `before` is a copy of that segment before the edit. Findings can depend on the adjacent
    segments (split negation, "لا" answers, a dose after its drug), so those are refreshed too.
    An unchanged finding keeps its id and object. Its resolution is kept only if its clause is
    unchanged and no other segment it relies on was edited. Nothing is ever resolved here: the caller
    re-opens `reopened`, and logs `superseded` and `added`."""
    cfg = GuardrailConfig.from_transcript(t)
    lex = Lexicon.load(cfg.lexicon_path)
    segs, changes = t["segments"], WarningChanges()
    # 0.5.0: a repeated-text warning can sit up to REPEAT_LOOKBACK units after the edited one, and needs the
    # REPEAT_LOOKBACK units before itself: refresh that far, with the usual 3-unit context on both sides.
    first, last = max(0, index - 1), min(len(segs), index + 2 + REPEAT_LOOKBACK)
    lo, hi = max(0, first - REPEAT_LOOKBACK - 3), min(len(segs), last + 3)
    found = run_detectors({"language": t["language"], "segments": segs[lo:hi]}, cfg, lex)
    edited_id, old_view, new_view = before["id"], tokenize(0, before), tokenize(0, segs[index])
    fresh_lists: list[tuple[dict, list, list]] = []

    for i in range(first, last):
        seg = segs[i]
        current, kept = [w for w in seg["warnings"] if w.get("source") == SOURCE], []
        pool: dict[str, list[dict]] = {}
        for w in current:
            if w["id"] in keep_ids or (i != index and is_applied_suggestion(w)):
                kept.append(w)
            else:
                pool.setdefault(content_signature(w), []).append(w)
        new = []
        for f in _unique(w for s, w in found if s == i - lo):
            same = pool.get(content_signature(f))
            if not same:
                new.append(f)
                continue
            w = same.pop(0)
            if i == index:
                clause = _clause(old_view, w, lex)
                safe = clause is not None and clause == _clause(new_view, f, lex)
            else:
                safe = edited_id not in (w["details"].get("related_segment_ids") or [])
            w.update({k: f[k] for k in ("word_indices", "start", "end", "text", "message", "details")})
            if "suggestions" in f:
                w["suggestions"] = f["suggestions"]
            kept.append(w)
            if w.get("review_status", "open") != "open" and not safe:
                changes.reopened.append((seg["id"], w))
        changes.superseded += [(seg["id"], w) for group in pool.values() for w in group]
        fresh_lists.append((seg, kept, new))

    refreshed = {id(seg) for seg, _, _ in fresh_lists}
    taken = {w["id"] for s in segs if id(s) not in refreshed for w in s["warnings"] if "id" in w}
    taken |= {w["id"] for _, kept, _ in fresh_lists for w in kept} | {w["id"] for _, w in changes.superseded}
    for seg, kept, new in fresh_lists:
        for w in new:
            base, n = w["id"], 0
            while w["id"] in taken:
                n += 1
                w["id"] = f"gw_{hashlib.sha1(f'{base}|{n}'.encode()).hexdigest()[:12]}"
            taken.add(w["id"])
            changes.added.append((seg["id"], w))
        _set_guardrail_warnings(seg, kept + new)
    if "guardrails" in t:
        t["guardrails"].update(version=GUARDRAILS_VERSION, lexicon_version=lex.version)
    return changes


def missing_blocking_segments(t: dict) -> list[str]:
    """Segments whose CURRENT text has a mandatory or critical finding without a matching warning
    (resolved or not). Such a transcript was changed without re-analysis and must not be approved."""
    cfg = GuardrailConfig.from_transcript(t)
    found = run_detectors(t, cfg, Lexicon.load(cfg.lexicon_path))
    missing = []
    for i, seg in enumerate(t["segments"]):
        have = [content_signature(w) for w in seg["warnings"] if w.get("source") == SOURCE]
        for w in _unique(w for s, w in found if s == i):
            if not _is_blocking(w):
                continue
            sig = content_signature(w)
            if sig in have:
                have.remove(sig)
            else:
                missing.append(seg["id"])
                break
    return missing


def analyze_file(input_path: str | Path, output_path: str | Path, config: GuardrailConfig | None = None) -> dict:
    src, dst = Path(input_path), Path(output_path)
    if src.resolve() == dst.resolve():
        raise ValueError("output must differ from input (the original transcript is never modified)")
    if dst.exists():
        raise FileExistsError(f"Refusing to overwrite existing file: {dst}")
    result = analyze_transcript(json.loads(src.read_text(encoding="utf-8")), config)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--low-confidence-threshold", type=float, default=GuardrailConfig.low_confidence_threshold)
    p.add_argument("--fuzzy-min-score", type=float, default=GuardrailConfig.fuzzy_min_score)
    a = p.parse_args(argv)
    cfg = GuardrailConfig(low_confidence_threshold=a.low_confidence_threshold, fuzzy_min_score=a.fuzzy_min_score)
    result = analyze_file(a.input, a.output, cfg)
    print(json.dumps(result["guardrails"]["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
