"""Arabic (and, since Phase 7, English) text normalization for speech-to-text evaluation.

The same normalization is applied to the reference and to every model's
hypothesis, so that metrics measure recognition errors rather than
orthographic noise (diacritics, punctuation, Alef spelling variants...).

Design rules:
- Normalization must never delete words. Negation particles (لا، ما، مش),
  medication names, numbers and units are kept untouched.
- Every rule is explicit and can be toggled through ``NormalizationConfig``,
  so a report can state exactly which rules were used.
- Raw model outputs on disk are never modified; normalization happens only
  in memory at evaluation time.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from functools import lru_cache

# Harakat and other combining marks: fathatan..sukun (U+064B-U+0652),
# maddah/hamza above/below and other marks (U+0653-U+065F),
# superscript Alef (U+0670), Quranic annotation marks.
_DIACRITICS_RE = re.compile(
    "[ؐ-ًؚ-ٰٟۖ-ۜ۟-۪ۨ-ۭ]"
)
_TATWEEL = "ـ"
# Hamza-carrying / decorated Alef forms -> bare Alef (ا).
_ALEF_VARIANTS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})
# Optional (off by default) orthographic folds.
_ALEF_MAQSURA = str.maketrans({"ى": "ي"})
_TEH_MARBUTA = str.maketrans({"ة": "ه"})
# Arabic-Indic and Extended (Persian) digits -> ASCII digits. Meaning-preserving.
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
# A decimal/thousands separator between two digits must survive
# punctuation removal ("2.5" must not become "2 5").
_NUMERIC_SEPARATOR_RE = re.compile(r"(?<=\d)[.,٫٬](?=\d)")
_PROTECTED_SEPARATOR = ""  # private-use placeholder


@dataclass(frozen=True)
class NormalizationConfig:
    """Switches for every normalization rule (defaults = project standard)."""

    unicode_form: str | None = "NFKC"
    remove_diacritics: bool = True
    remove_tatweel: bool = True
    remove_punctuation: bool = True
    normalize_alef: bool = True
    normalize_digits: bool = True
    # Off by default: these merge letters that can distinguish words.
    normalize_alef_maqsura: bool = False
    normalize_teh_marbuta: bool = False
    lowercase_latin: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


DEFAULT_CONFIG = NormalizationConfig()


def _remove_punctuation(text: str) -> str:
    """Replace every Unicode punctuation character with a space.

    Uses Unicode categories (P*), which covers ASCII punctuation as well as
    Arabic comma (،), semicolon (؛) and question mark (؟). Symbols such as
    '%' (category Po) are punctuation too; '+', '<' etc. (category S*) are
    kept because they may carry meaning. Separators between digits are
    protected first.
    """
    text = _NUMERIC_SEPARATOR_RE.sub(_PROTECTED_SEPARATOR, text)
    text = "".join(
        " " if unicodedata.category(ch).startswith("P") else ch for ch in text
    )
    return text.replace(_PROTECTED_SEPARATOR, ".")


def normalize_whitespace(text: str) -> str:
    """Collapse all runs of whitespace into single spaces and trim."""
    return " ".join(text.split())


def normalize_arabic(text: str, config: NormalizationConfig = DEFAULT_CONFIG) -> str:
    """Apply the configured normalization rules, in a fixed order."""
    if config.unicode_form:
        text = unicodedata.normalize(config.unicode_form, text)
    if config.remove_diacritics:
        text = _DIACRITICS_RE.sub("", text)
    if config.remove_tatweel:
        text = text.replace(_TATWEEL, "")
    if config.normalize_digits:
        text = text.translate(_DIGITS)
    if config.remove_punctuation:
        text = _remove_punctuation(text)
    if config.normalize_alef:
        text = text.translate(_ALEF_VARIANTS)
    if config.normalize_alef_maqsura:
        text = text.translate(_ALEF_MAQSURA)
    if config.normalize_teh_marbuta:
        text = text.translate(_TEH_MARBUTA)
    if config.lowercase_latin:
        text = text.lower()
    return normalize_whitespace(text)


# --------------------------------------------------------------------------- #
# English (Phase 7)
# --------------------------------------------------------------------------- #
ENGLISH_NORMALIZER = "openai-whisper EnglishTextNormalizer, applied per comma / sentence chunk"
_ENGLISH_CHUNK_RE = re.compile(r"[,;!?]|\.(?=\s|$)")


@lru_cache(maxsize=1)
def _english_normalizer():
    from whisper.normalizers import EnglishTextNormalizer  # already a project dependency (openai-whisper)
    return EnglishTextNormalizer()


def normalize_english(text: str) -> str:
    """English evaluation normalization: the standard openai-whisper EnglishTextNormalizer.

    Lower case; punctuation removed; contractions expanded ("don't" -> "do not", "can't" -> "can not"); spoken
    numbers to digits ("seventy five" -> "75", "thirty seven" -> "37"; a lone "one" stays a word); British to
    American spelling for its built-in list ("diarrhoea" -> "diarrhea"); fillers removed ("uh", "um", "mm-hmm").
    Negation words (no, not, never, nothing, none, nor, without) are never removed (tested).

    Each comma / sentence chunk is normalized on its own: the Whisper normalizer would otherwise join spoken
    numbers across punctuation ("two, three days" -> "23 days", a wrong clinical value). Decimals ("37.5") are kept."""
    chunks = _ENGLISH_CHUNK_RE.split(text)
    return normalize_whitespace(" ".join(_english_normalizer()(c) for c in chunks if c and c.strip()))


def normalize_hebrew(text: str) -> str:
    """Hebrew evaluation normalization (Hebrew phase): see hebrew_normalization.py."""
    from hebrew_normalization import normalize_hebrew as _normalize_hebrew
    return _normalize_hebrew(text)


def normalize_text(text: str, language: str = "ar", config: NormalizationConfig = DEFAULT_CONFIG) -> str:
    """Language-appropriate evaluation normalization (Arabic and English behaviour unchanged)."""
    if language == "en":
        return normalize_english(text)
    if language == "he":
        return normalize_hebrew(text)
    return normalize_arabic(text, config)
