"""Hebrew evaluation normalization (WER / CER and critical-term matching).

Rules, in order (see transcription/HEBREW_EVALUATION_PLAN.md):
  1. Unicode NFC; maqaf (U+05BE) and hyphens become spaces; niqqud / cantillation (U+0591-U+05C7) removed.
  2. Geresh / gershayim (׳ ״ ' ") inside a word are removed: מ״ג -> מג, אק״ג -> אקג, ג׳רדיאנס -> גרדיאנס.
  3. Text is split into comma / sentence chunks; each chunk is normalized on its own, so a spoken list such as
     "פעמיים, שלוש" or "שתיים, שלוש" is never merged into one number (the English "two, three" -> "23" lesson).
  4. Punctuation removed (a decimal point between digits is kept); Latin letters lower-cased.
  5. A one- or two-letter prefix attached to digits is separated: ל170 / ל-170 -> "ל 170".
  6. Spoken numbers to digits: masculine / feminine / construct forms, teens, tens with ו, hundreds, thousands,
     decimals with נקודה (שמונה נקודה שתיים -> 8.2), halves (שתיים וחצי -> 2.5); a prefix on the first number
     word is kept as a separate token (למאה שבעים -> "ל 170").
  7. Units: מג -> מיליגרם, מל -> מיליליטר, קג / קילוגרם -> קילו.
  8. Fillers removed: אה, אהה, אמ, אממ, אממם, הממ, המממ.
Final letters, spelling (full / defective) and prefixes on words are kept: they are real orthographic choices and
folding them would hide errors; critical terms list meaning-preserving variants instead.
Negation words (לא, אין, בלי, ללא, אף, שום, מעולם, אינו, אינה, אינני) are never removed.
"""
from __future__ import annotations

import re
import unicodedata

HEBREW_NORMALIZER = "project Hebrew normalizer (transcription/hebrew_normalization.py): niqqud, geresh, " \
                    "punctuation, spoken numbers to digits per clause, units, fillers"

_MAQAF = re.compile("[־‐-―-]")
_POINTS = re.compile("[֑-ֽֿ-ׇ]")
_INWORD_QUOTE = re.compile("(?<=[א-ת])[׳״'\"](?=[א-ת])")
_CHUNK = re.compile(r"[,;!?،]|\.(?=\s|$)")
_DECIMAL_PROTECT = re.compile(r"(?<=\d)\.(?=\d)")
_PREFIX_DIGITS = re.compile(r"(?<![א-ת])([ובלמהכש]{1,2})(?=\d)")
_HEBREW_PREFIXES = "ובלמהכש"

UNITS = {"מג": "מיליגרם", "מל": "מיליליטר", "קג": "קילו", "קילוגרם": "קילו"}
FILLERS = {"אה", "אהה", "אמ", "אממ", "אממם", "הממ", "המממ"}
NEGATION_WORDS = ["לא", "אין", "בלי", "ללא", "אף", "שום", "מעולם", "אינו", "אינה", "אינני", "ולא", "ואין", "ובלי"]

_UNITS = {"אחד": 1, "אחת": 1, "שתיים": 2, "שתים": 2, "שניים": 2, "שנים": 2, "שני": 2, "שתי": 2,
          "שלוש": 3, "שלושה": 3, "שלושת": 3, "ארבע": 4, "ארבעה": 4, "ארבעת": 4, "חמש": 5, "חמישה": 5, "חמשת": 5,
          "שש": 6, "שישה": 6, "ששה": 6, "ששת": 6, "שבע": 7, "שבעה": 7, "שבעת": 7, "שמונה": 8, "שמונת": 8,
          "תשע": 9, "תשעה": 9, "תשעת": 9}
_TEN = {"עשר", "עשרה", "עשרת"}
_TENS = {"עשרים": 20, "שלושים": 30, "ארבעים": 40, "חמישים": 50, "שישים": 60, "שבעים": 70, "שמונים": 80, "תשעים": 90}
_HUNDREDS = {"מאה": 100, "מאתיים": 200}
_THOUSANDS = {"אלף": 1000, "אלפיים": 2000}


def _word_value(w: str):
    """Value and kind of a single number word, or None."""
    if w in _UNITS:
        return _UNITS[w], "unit"
    if w in _TEN:
        return 10, "ten"
    if w in _TENS:
        return _TENS[w], "tens"
    if w in _HUNDREDS:
        return _HUNDREDS[w], "hundreds"
    if w in _THOUSANDS:
        return _THOUSANDS[w], "thousands"
    return None


def _strip_prefix(tok: str, allow: str) -> tuple[str, str]:
    """('ל', 'מאה') for 'למאה' when the rest is a number word; ('', tok) otherwise."""
    if _word_value(tok):
        return "", tok
    for n in (1, 2):
        if len(tok) > n + 1 and all(c in allow for c in tok[:n]) and _word_value(tok[n:]):
            return tok[:n], tok[n:]
    return "", tok


def _parse_integer(toks: list[str], i: int, first: bool) -> tuple[int, int, str] | None:
    """Parse an integer starting at toks[i]. Returns (value, next index, prefix of the first token)."""
    total, last_mag, j, prefix = 0, 10 ** 9, i, ""
    while j < len(toks):
        tok = toks[j]
        if j == i:
            prefix, word = _strip_prefix(tok, _HEBREW_PREFIXES if first else "")
        else:
            prefix_j, word = _strip_prefix(tok, "ו")  # later parts may carry the conjunction ו
            if prefix_j not in ("", "ו"):
                break
        wv = _word_value(word)
        if not wv:
            break
        value, kind = wv
        k = j + 1
        if kind == "unit" and k < len(toks) and toks[k] in _TEN:            # שלוש עשרה -> 13
            value, kind, k = value + 10, "teen", k + 1
        elif kind == "unit" and k < len(toks) and toks[k] == "מאות":      # שמונה מאות -> 800
            value, kind, k = value * 100, "hundreds", k + 1
        elif kind == "unit" and k < len(toks) and toks[k] in ("אלפים", "אלף"):
            value, kind, k = value * 1000, "thousands", k + 1
        mag = {"unit": 1, "ten": 10, "teen": 10, "tens": 10, "hundreds": 100, "thousands": 1000}[kind]
        if mag >= last_mag or (mag == 1 and last_mag == 10 and total % 100 in range(10, 20)):
            break  # "שתיים שלוש" are two numbers; a unit after a teen starts a new number
        total += value
        last_mag = mag
        j = k
    if j == i:
        return None
    return total, j, prefix


def _numbers_to_digits(tokens: list[str]) -> list[str]:
    out, i = [], 0
    while i < len(tokens):
        parsed = _parse_integer(tokens, i, first=True)
        if not parsed:
            out.append(tokens[i])
            i += 1
            continue
        value, j, prefix = parsed
        text = str(value)
        if j + 1 < len(tokens) and tokens[j] == "נקודה":                    # decimals: שמונה נקודה שתיים
            frac = _parse_integer(tokens, j + 1, first=False)
            if frac:
                text, j = f"{value}.{frac[0]}", frac[1]
        elif j < len(tokens) and tokens[j] == "וחצי":                       # שתיים וחצי -> 2.5
            text, j = f"{value}.5", j + 1
        if prefix:
            out.append(prefix)
        out.append(text)
        i = j
    return out


def _normalize_chunk(chunk: str) -> list[str]:
    chunk = _DECIMAL_PROTECT.sub("\u0000", chunk)
    chunk = "".join(" " if unicodedata.category(c).startswith("P") else c for c in chunk).replace("\u0000", ".")
    chunk = _PREFIX_DIGITS.sub(r"\1 ", chunk.lower())
    toks = [t for t in chunk.split() if t not in FILLERS]
    toks = _numbers_to_digits(toks)
    return [UNITS.get(t, t) for t in toks]


def normalize_hebrew(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = _MAQAF.sub(" ", text)
    text = _POINTS.sub("", text)
    text = _INWORD_QUOTE.sub("", text)
    out: list[str] = []
    for chunk in _CHUNK.split(text):
        if chunk and chunk.strip():
            out.extend(_normalize_chunk(chunk))
    return " ".join(out)
