"""Deterministic sentence-like review units from raw Whisper output (Arabic, Hebrew, English).

Whisper's segments are decoding units: a sentence is often cut into pieces ("باخد أملوديبين" |
"خمسة مليغرام كل يوم") and a segment can hold several sentences. This module only decides WHERE the
review units start and end. It never changes, drops, adds or reorders a word.

How a boundary is decided (no model, no randomness, no speaker guess):

1. Every Whisper boundary is kept unless there is wording evidence that the sentence goes on:
   * the first part is incomplete (ends with a preposition, article, conjunction or negation word, or
     with a number whose unit comes next), or
   * the second part can not stand alone (a dose or frequency after its medication, "من البنسلين",
     "عشان الضغط", "على حسب علمي", "or ...").
   It is never removed after sentence punctuation, after a question, before a question or a short
   answer ("لا", "yes"), or across a pause, because the speaker may have changed there.
2. A new boundary is added inside a segment after sentence punctuation or a clear pause between
   word timestamps; a very long segment is also cut before "and/but" + a new statement.
3. Never inside: a lexicon term, a number with its parts and unit, a medication with its dose, a
   frequency, a negation with the word it negates, an abbreviation ("Dr.") or a decimal ("37" + ".5").
4. No evidence: Whisper's boundary stays. The unit is a review segment, not a claimed sentence.

Times come from the first and last word of a unit when Whisper's word times are usable, otherwise
from the original segment bounds (then the segment is never cut). Nothing is interpolated.

Each unit records its source: which Whisper segments and words, why it starts and ends there, and
which timing was used. `asr.raw_text`, the words and `segmentation.whisper_segments` keep the
original output, and transcript_validation.py re-checks that no word was lost.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

ALGORITHM_VERSION = "1.0"
MODES = ("whisper", "sentence")

PAUSE_SECONDS = 0.6            # between word timestamps. Whisper often reports no gaps at all.
MAX_MERGED_SECONDS = 15.0
MAX_MERGED_WORDS = 35
LONG_SEGMENT_WORDS = 30        # only longer units are cut without punctuation or a pause
MIN_PART_WORDS = 4
WORD_DRIFT_SECONDS = 0.5       # a word further outside its segment makes the word times unusable
AUDIO_END_TOLERANCE = 0.05

TERMINAL = (".", "!", "?", "؟", "…")
QUESTION = ("?", "؟")
ABBREVIATIONS = {"dr", "mr", "mrs", "ms", "prof", "mg", "mcg", "ml", "kg", "vs", "approx", "e.g", "i.e",
                 "a.m", "p.m", "د", "أ", "ד\"ר", "פרופ"}
# Words a sentence can not end with: the next words complete it.
INCOMPLETE_END = {
    "ar": {"من", "في", "على", "عن", "مع", "الى", "او", "و", "ما", "بدون", "اي", "لما", "انه", "اني", "عشان", "اذا", "اسمه",
           "اسمها", "كل", "بس"},
    "he": {"של", "את", "עם", "בלי", "או", "על", "כל", "אם", "כי", "לפני", "אחרי", "אין", "אבל", "בגלל"},
    "en": {"of", "to", "for", "the", "a", "an", "and", "or", "with", "without", "from", "in", "on", "my", "not", "any",
           "neither", "nor", "because", "if", "every", "but", "called", "have", "take", "don't"},
}
# Words that make the following part depend on what was said before.
DEPENDENT_START = {
    "ar": {"من", "عشان", "لانه", "لاني", "او", "ولا", "لما", "اللي"},
    "he": {"של", "כי", "בגלל", "או", "כאשר"},
    "en": {"of", "because", "or", "nor", "which", "since", "from"},
}


def default_mode() -> str:
    """Mode for NEW encounters: `RAFIQ_SEGMENTATION` (sentence | whisper), default sentence.
    "whisper" keeps one review segment per Whisper segment. Unknown values fail loudly."""
    return check_mode(os.environ.get("RAFIQ_SEGMENTATION") or "sentence")


def check_mode(mode: str) -> str:
    if mode not in MODES:
        raise ValueError(f"segmentation must be one of {MODES}")
    return mode


@dataclass
class Unit:
    """One review unit: ranges of words (or one whole segment) of the raw Whisper output."""

    parts: list[tuple[int, int, int]]   # (Whisper segment index, first word, last word); -1, -1 = no words
    start_reason: str
    end_reason: str = "whisper_boundary"
    timing: str = "word_timestamps"     # word_timestamps | segment_bounds
    merged: list[str] = field(default_factory=list)  # why boundaries inside this unit were removed


def words_usable(seg: dict, duration: float | None = None) -> bool:
    """The word list reproduces the segment text and its times are ordered, near the segment and in the audio."""
    words = seg.get("words") or []
    if any(w.get("start") is None or w.get("end") is None for w in words):
        return False
    if duration is not None and any(w["start"] < 0 or w["end"] > duration + AUDIO_END_TOLERANCE for w in words):
        return False
    if not words or "".join("".join(w["word"].split()) for w in words) != "".join(seg["text"].split()):
        return False
    last = None
    for w in words:
        if w["end"] < w["start"] or (last is not None and w["start"] < last):
            return False
        if w["start"] < seg["start"] - WORD_DRIFT_SECONDS or w["end"] > seg["end"] + WORD_DRIFT_SECONDS:
            return False
        last = w["start"]
    return True


class _Text:
    """Language knowledge about one piece of text, from the guardrails' lexicon."""

    def __init__(self, pieces: list[str], lang: str, lex) -> None:
        import guardrails as g

        self.g, self.lex, self.lang, self.raw = g, lex, lang, [p.strip() for p in pieces]
        text = " ".join(self.raw)
        view = g.tokenize(0, {"id": "", "text": text, "original_text": text, "start": 0, "end": 0,
                              "words": [{"text": p, "start": 0, "end": 0, "probability": None} for p in self.raw]})
        self.tokens = view.tokens
        self.terms = g.find_exact(view, lex)

    def first(self) -> str:
        return self.tokens[0].norm if self.tokens else ""

    def last(self) -> str:
        return self.tokens[-1].norm if self.tokens else ""

    def ends_sentence(self, i: int | None = None) -> bool:
        word = self.raw[-1 if i is None else i].rstrip("\"'”»)")
        if not word.endswith(TERMINAL):
            return False
        bare = word.rstrip(".").lower()
        if word.endswith(".") and (bare in ABBREVIATIONS or (len(bare) == 1 and bare.isalpha())):
            return False
        following = self.raw[i + 1] if i is not None and i + 1 < len(self.raw) else ""
        return not (re.search(r"\d\.$", word) and re.match(r"\d", following))  # "37." + "5"

    def is_question(self) -> bool:
        if any(p.rstrip("\"'”»)").endswith(QUESTION) for p in self.raw):
            return True
        end = len(self.tokens)
        negated = bool(end) and self.g._last_negation(self.tokens, 0, end, self.lex) is not None
        return bool(end) and self.g._statement_type(self.tokens, 0, end, end, negated, self.lex) != "statement"

    def starts_with(self, phrases) -> tuple | None:
        return self.g.phrase_at(self.tokens, 0, phrases) if self.tokens else None

    def starts_with_amount(self) -> str | None:
        """"dose" / "frequency" / "unit" when the text opens with one."""
        if not self.tokens:
            return None
        if self.starts_with(set(self.lex.frequencies)):
            return "frequency"
        if self.starts_with(set(self.lex.units)):
            return "unit"
        number = self.g.parse_number(self.tokens, 0, self.lex)
        if number and number[1] < len(self.tokens) and self.g.phrase_at(self.tokens, number[1], set(self.lex.units)):
            return "dose"
        return None

    def ends_with_number(self) -> bool:
        return any(i + n == len(self.tokens) for i in range(max(0, len(self.tokens) - 4), len(self.tokens))
                   for n in [(self.g.parse_number(self.tokens, i, self.lex) or (0, -99))[1]])

    def recent_medication(self) -> bool:
        return any(o.category == "medication" and len(self.tokens) - o.positions[-1] <= 4 for o in self.terms)

    def protected(self) -> set[int]:
        """Word indices i where no boundary may fall between word i and word i + 1."""
        g, lex, toks, spans = self.g, self.lex, self.tokens, []
        spans += [(o.positions[0], o.positions[-1]) for o in self.terms]
        for i in range(len(toks)):
            for phrases in (set(lex.frequencies), lex.uncertainty, lex.trailing_hedges):
                p = g.phrase_at(toks, i, phrases)
                if p:
                    spans.append((i, i + len(p) - 1))
            number = g.parse_number(toks, i, lex)
            if number:
                end = i + number[1]
                unit = g.phrase_at(toks, end, set(lex.units)) if end < len(toks) else None
                first = i - 1 if any(o.category == "medication" and o.positions[-1] == i - 1 for o in self.terms) else i
                spans.append((first, end - 1 + (len(unit) if unit else 0)))
            cue = g.phrase_at(toks, i, lex.negation)
            if cue and not toks[i + len(cue) - 1].raw.rstrip().endswith((*TERMINAL, ",", "،")):
                spans.append((i, min(len(toks) - 1, i + len(cue))))
        out = set()
        for a, b in spans:
            out |= set(range(toks[a].word_index, toks[b].word_index))
        return out


def continuation(before: _Text, after: _Text, gap: float) -> str | None:
    """Why the sentence goes on across this Whisper boundary; None = keep the boundary."""
    if not before.tokens or not after.tokens or before.ends_sentence():
        return None
    lex, words = before.lex, INCOMPLETE_END.get(before.lang, set())
    answers = lex.answer_negative | lex.answer_positive
    if after.first() in answers or (before.is_question() != after.is_question() and after.is_question()):
        return None
    amount = after.starts_with_amount()
    if before.last() in words and before.last() not in answers:
        return "incomplete_end"
    if before.ends_with_number() and amount == "unit":
        return "number_and_unit"
    if gap >= PAUSE_SECONDS or before.is_question():
        return None  # the next words may be somebody else's answer
    if amount in ("dose", "unit") and before.recent_medication():
        return "dose_of_medication"
    if amount == "frequency" and (before.recent_medication() or before.ends_with_unit_or_number()):
        return "frequency_of_medication"
    if after.starts_with(lex.trailing_hedges):
        return "trailing_hedge"
    if after.first() in DEPENDENT_START.get(after.lang, set()):
        return "dependent_start"
    return None


def _ends_with_unit_or_number(self: _Text) -> bool:
    toks = self.tokens
    return self.ends_with_number() or any(
        (p := self.g.phrase_at(toks, i, set(self.lex.units))) and i + len(p) == len(toks)
        for i in range(max(0, len(toks) - 3), len(toks)))


_Text.ends_with_unit_or_number = _ends_with_unit_or_number


def _split_points(text: _Text, words: list[dict]) -> list[tuple[int, str]]:
    """(last word of a part, reason) for new boundaries inside one Whisper segment."""
    g, lex, protected, n = text.g, text.lex, text.protected(), len(words)
    out = []
    for i in range(n - 1):
        if i in protected:
            continue
        if text.ends_sentence(i):
            out.append((i, "sentence_punctuation"))
        elif words[i + 1]["start"] - words[i]["end"] >= PAUSE_SECONDS:
            out.append((i, "pause"))
    first_token = {t.word_index: t.pos for t in reversed(text.tokens)}
    edges = [-1, *(i for i, _ in out), n - 1]
    for a, b in zip(edges, edges[1:]):
        while b - a > LONG_SEGMENT_WORDS:
            options = []
            for i in range(a + MIN_PART_WORDS, b - MIN_PART_WORDS + 1):
                pos = first_token.get(i + 1)
                if i in protected or pos is None:
                    continue
                opened = g._opens_statement(text.tokens, pos, lex)
                if set(text.tokens[pos].conj) & lex.breakers or (opened and opened[1] and opened[2]):
                    options.append(i)
            if not options:
                break
            middle = (a + b) / 2
            cut = min(options, key=lambda i: (abs(i - middle), i))
            out.append((cut, "long_segment_new_statement"))
            if cut - a > b - cut:
                b = cut
            else:
                a = cut
    return sorted(out)


def segment_sentences(raw_segments: list[dict], lang: str) -> list[Unit]:
    """Group the words of raw Whisper segments into review units. Pure; the input is not modified."""
    from guardrails import GuardrailConfig, Lexicon

    lex = Lexicon.load(GuardrailConfig().lexicon_path)
    units: list[Unit] = []
    for index, seg in enumerate(raw_segments):
        if not words_usable(seg):
            count = len(seg.get("words") or [])
            units.append(Unit([(index, 0, count - 1) if count else (index, -1, -1)], "whisper_boundary",
                              timing="segment_bounds"))
            continue
        words = seg["words"]
        first, reason = 0, "whisper_boundary"
        for cut, why in _split_points(_Text([w["word"] for w in words], lang, lex), words):
            units.append(Unit([(index, first, cut)], reason, why))
            first, reason = cut + 1, why
        units.append(Unit([(index, first, len(words) - 1)], reason))

    out: list[Unit] = []
    for unit in units:
        prev = out[-1] if out else None
        if prev and unit.start_reason == "whisper_boundary" and prev.timing == unit.timing == "word_timestamps":
            a, b = unit_words(raw_segments, prev), unit_words(raw_segments, unit)
            short = len(a) + len(b) <= MAX_MERGED_WORDS and b[-1]["end"] - a[0]["start"] <= MAX_MERGED_SECONDS
            why = continuation(_Text([w["word"] for w in a], lang, lex), _Text([w["word"] for w in b], lang, lex),
                               b[0]["start"] - a[-1]["end"]) if short and a and b else None
            if why:
                prev.parts += unit.parts
                prev.end_reason = unit.end_reason
                prev.merged.append(why)
                continue
        out.append(unit)
    return out


def unit_words(raw_segments: list[dict], unit: Unit) -> list[dict]:
    return [w for s, a, b in unit.parts if a >= 0 for w in raw_segments[s]["words"][a:b + 1]]


def unit_text(raw_segments: list[dict], unit: Unit) -> str:
    """Whisper's own characters for this unit (only the outer whitespace is trimmed)."""
    pieces = []
    for s, a, b in unit.parts:
        seg = raw_segments[s]
        whole = a < 0 or (a == 0 and b == len(seg["words"]) - 1)
        pieces.append(seg["text"] if whole else "".join(w["word"] for w in seg["words"][a:b + 1]))
    return " ".join(p.strip() for p in pieces if p.strip())


def unit_bounds(raw_segments: list[dict], units: list[Unit], duration: float | None = None) -> list[tuple[float, float]]:
    """(start, end) per unit from real ASR times, limited to the audio. Where Whisper's own times overlap, the earlier unit is
    shortened to the start of the next one; times are never moved to a place Whisper did not report."""
    bounds = []
    for u in units:
        words = unit_words(raw_segments, u)
        if u.timing == "word_timestamps" and words:
            bounds.append([words[0]["start"], max(w["end"] for w in words)])
        else:
            bounds.append([raw_segments[u.parts[0][0]]["start"], raw_segments[u.parts[-1][0]]["end"]])
    for a, b in zip(bounds, bounds[1:]):
        if a[1] > b[0] >= a[0]:
            a[1] = b[0]
    if duration is not None:  # Whisper can report an end inside the padding after the recording
        for a in bounds:
            if a[0] < duration < a[1]:
                a[1] = duration
    return [(a, b) for a, b in bounds]


def merged_signals(raw_segments: list[dict], unit: Unit) -> dict:
    """Whisper's segment-level signals for a unit. They describe decoding windows and can not be recomputed
    for part of one, so a unit carries the values of its source; with several sources, the worst value."""
    src = [raw_segments[s] for s, _, _ in unit.parts]
    return {"avg_logprob": min(s["avg_logprob"] for s in src),
            "no_speech_prob": max(s["no_speech_prob"] for s in src),
            "compression_ratio": max(s["compression_ratio"] for s in src),
            "temperature": max(s.get("temperature", 0.0) for s in src)}


def build_units(raw_segments: list[dict], lang: str, duration: float | None = None) -> tuple[list[dict], dict]:
    """(Whisper-shaped segments with a `source` block, `segmentation` block for the transcript).

    Word lists with unusable times are not attached to a unit (nothing may be derived from them); they are
    kept as Whisper reported them in `whisper_segments[].unusable_words`."""
    original = raw_segments
    raw_segments = [s if words_usable(s, duration) else {**s, "words": []} for s in original]
    units = segment_sentences(raw_segments, lang)
    segments = []
    for unit, (start, end) in zip(units, unit_bounds(raw_segments, units, duration)):
        segments.append({
            "start": start, "end": end, "text": unit_text(raw_segments, unit), **merged_signals(raw_segments, unit),
            "words": unit_words(raw_segments, unit),
            "source": {"whisper": [{"segment": s, "first_word": a, "last_word": b} if a >= 0 else {"segment": s}
                                   for s, a, b in unit.parts],
                       "starts_after": unit.start_reason, "ends_with": unit.end_reason,
                       "joined_because": unit.merged, "timing": unit.timing}})
    block = {"mode": "sentence", "algorithm_version": ALGORITHM_VERSION, "language": lang,
             "parameters": {"pause_seconds": PAUSE_SECONDS, "max_merged_seconds": MAX_MERGED_SECONDS,
                            "max_merged_words": MAX_MERGED_WORDS, "long_segment_words": LONG_SEGMENT_WORDS},
             "whisper_segments": [{"start": round(s["start"], 3), "end": round(s["end"], 3), "text": s["text"],
                                   "word_count": len(s["words"]),
                                   **({"unusable_words": [
                                       {"text": w["word"].strip(), **{k: w.get(k) for k in ("start", "end", "probability")}}
                                       for w in o["words"]]} if o.get("words") and not s["words"] else {})}
                                  for s, o in zip(raw_segments, original)]}
    return segments, block
