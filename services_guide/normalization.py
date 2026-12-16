"""Text normalization shared by catalog seeding and service search (Person 3).

The same :func:`normalize` must be used when ``seed_services.py`` fills
``service_keywords.keyword_norm`` and when ``search_tool.py`` normalizes a
doctor's query; otherwise stored keywords and queries drift apart and stop
matching. The function is pure and deterministic: no locale, no randomness,
no external data.

Steps, in order:

1. Unicode NFKC: folds compatibility forms into base letters, for example Arabic
   presentation forms copied from PDFs (``ﺭﻛﺒﺔ`` -> ``ركبة``) and full-width Latin.
2. Lowercase (affects Latin letters; Arabic and Hebrew have no case).
3. Remove Arabic diacritics (harakat, tanween, shadda, sukun, superscript alef,
   Quranic marks) and the tatweel stretching character ``ـ``. Remove Hebrew
   niqqud and cantillation marks (``בְּרֶךְ`` -> ``ברך``), keeping Hebrew
   punctuation such as maqaf ``־``.
4. Normalize Arabic letter variants: ``أ إ آ ٱ`` -> ``ا``, ``ة`` -> ``ه``, ``ى`` -> ``ي``.
5. Normalize Hebrew final letters: ``ך ם ן ף ץ`` -> ``כ מ נ פ צ``.
6. Trim leading/trailing whitespace and collapse inner whitespace runs to one space.
"""
from __future__ import annotations

import re
import unicodedata

__all__ = ["normalize"]

# Arabic combining marks: Quranic signs (U+0610-U+061A), harakat/tanween/shadda/sukun and
# related marks (U+064B-U+065F), superscript alef (U+0670), Quranic annotation marks
# (U+06D6-U+06ED, excluding the letter-like U+06E5/U+06E6 and U+06E9), plus tatweel (U+0640).
_ARABIC_MARKS_RE = re.compile(
    "[ؐ-ًؚ-ٰٟۖ-ۜ۟-۪ۤۧۨ-ۭـ]"
)

# Hebrew combining marks: cantillation (U+0591-U+05AF), niqqud vowels, dagesh, meteg,
# rafe and shin/sin dots (U+05B0-U+05BD, U+05BF, U+05C1-U+05C2, U+05C4-U+05C5, U+05C7).
# Excluded on purpose: maqaf U+05BE, paseq U+05C0, sof pasuq U+05C3, nun hafukha U+05C6,
# which are punctuation or letters, not marks.
_HEBREW_MARKS_RE = re.compile("[֑-ׇֽֿׁׂׅׄ]")

_LETTER_MAP = str.maketrans({
    # Arabic alef variants -> bare alef
    "أ": "ا",  # أ
    "إ": "ا",  # إ
    "آ": "ا",  # آ
    "ٱ": "ا",  # ٱ (alef wasla)
    "ة": "ه",  # ة -> ه
    "ى": "ي",  # ى -> ي
    # Hebrew final forms -> regular forms
    "ך": "כ",  # ך -> כ
    "ם": "מ",  # ם -> מ
    "ן": "נ",  # ן -> נ
    "ף": "פ",  # ף -> פ
    "ץ": "צ",  # ץ -> צ
})


def normalize(text: str) -> str:
    """Return the canonical search form of ``text`` (Arabic, Hebrew or English).

    >>> normalize("  MRI   رُكْبَة ")
    'mri ركبه'
    >>> normalize("MRI ברך")
    'mri ברכ'

    The result is idempotent: ``normalize(normalize(x)) == normalize(x)``.
    Raises ``TypeError`` for non-string input instead of guessing.
    """
    if not isinstance(text, str):
        raise TypeError("normalize() expects a str")
    value = unicodedata.normalize("NFKC", text)
    value = value.lower()
    # Decomposed hamza/madda forms (alef + U+0653/U+0654/U+0655) lose their mark here,
    # which gives the same result as mapping the precomposed letter below.
    value = _ARABIC_MARKS_RE.sub("", value)
    # Marks are removed before final letters are mapped, so a pointed final letter
    # (for example final kaf with dagesh) still becomes its regular form.
    value = _HEBREW_MARKS_RE.sub("", value)
    value = value.translate(_LETTER_MAP)
    return " ".join(value.split())
