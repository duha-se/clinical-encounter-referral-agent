"""Search the Services Guide catalog (``services_guide/services.db``).

Two entry points, both pure functions over an in-memory, read-only catalog:

* ``search_services(query)``: manual search typed by the doctor (Arabic,
  Hebrew or English), over service names and team keywords.
* ``match_plan(note)``: finds services the doctor explicitly wrote in the
  ``plan`` section of an *approved* note. Only ``doctor_statement`` items are
  read; AI ``suggestion`` items and patient statements are ignored, and no
  service is ever inferred from symptoms or diagnoses.

Safety rules ("models propose, code decides"; the doctor decides last):

* The database is opened read-only (``mode=ro`` and ``PRAGMA query_only``),
  read once, and closed. Searching never touches the database.
* A result carries only codes that exist in the database, each with the
  authority recorded there (an MoH code is never shown as a Clalit code).
* Conflict rules: when the text contains a detail that belongs to a different
  code (e.g. "with contrast" for brain MRI without contrast, "CTA" for the
  general CT code), the service is not matched. It is returned under
  ``excluded`` with a reason and **without any code**, and the overall status
  becomes ``needs_review``.
* Manual search suggests while the doctor types: part of a word, anywhere in a
  name or keyword, and small typos (rapidfuzz). These are ``candidates`` only:
  never ``found``, and without codes. The doctor must pick one explicitly with
  ``select_service()``, which is the only way a candidate gets its codes.
  Ranking: exact > prefix > substring > fuzzy, at most ``MAX_RESULTS`` results.
* In manual search a typed code (e.g. "73721") matches that code only, exactly.
* A negated or conflicting query goes to ``excluded`` in manual search too.
* Conflict and negation words are also recognised with one typo ("contrst"),
  in manual search and in the plan. The "without contrast" exemption is not:
  it must be typed correctly, so a doubtful text goes to the doctor.
* Plan matching handles each mentioned service on its own: matched services
  are kept, services needing review stay visible under ``excluded`` (never
  hidden, never given a code), and a negation affects only the service it is
  attached to ("ECG, not urgent" is not a negation of ECG; "לא נדרש CT" is).
* Nothing matched: status ``not_found``. No code is ever invented.
* Queries are never logged or stored.

The conflict and negation word lists are conservative, team-made safety rules
(when in doubt, ask the doctor). They are NOT clinically validated rules and
need review by a clinician before any production use.

Result shape (plain dicts, JSON-serializable)::

    {"status": "found" | "candidates" | "needs_review" | "not_found",
     "matches":    [ {service_id, name{ar,he,en}, category, codes[{authority, code,
                      verification_status, source_name, source_url, verified_on}],
                      score, match_type, matched_field, matched_lang, matched_term,
                      reason, ...} ],
     "candidates": [ {service_id, name{ar,he,en}, category, score, match_type,
                      matched_field, matched_lang, matched_term, reason,
                      requires_doctor_selection} ],          # manual search only
     "excluded":   [ {service_id, name{ar,he,en}, category, reason_code, reason,
                      conflict_term, ...} ]}

Manual search adds ``matched_parts`` to matches and candidates: ``matched_term``
cut into ``[text, is_matched]`` pieces, for highlighting.

Status priority: ``needs_review`` (anything excluded) > ``found`` (confirmed
exact matches) > ``candidates`` (partial or fuzzy only) > ``not_found``.
"""
from __future__ import annotations

import functools
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from rapidfuzz import fuzz
from rapidfuzz.distance import OSA

from services_guide import moh_catalog
from services_guide.normalization import normalize
from services_guide.seed_services import DEFAULT_DB_PATH, SCHEMA_VERSION, check_sqlite_version

MAX_QUERY_LENGTH = 2000  # same limit as a note statement (note.schema.json)
MIN_PARTIAL_LENGTH = 3   # manual search: shortest typed text that gives suggestions
MIN_FUZZY_LENGTH = 4     # shorter words are never typo-matched ("CTA" is not "CT")
FUZZY_THRESHOLD = 80     # rapidfuzz ratio (0-100); 75 would accept "hand" for "head"
MAX_RESULTS = 8          # manual search: matches + candidates

SCORE_EXACT_FULL = 1.0     # the whole query is a service name or keyword
SCORE_EXACT_PART = 0.8     # a name or keyword appears inside a longer text
SCORE_PARTIAL = 0.5        # manual search only: every typed word starts a word of a term
SCORE_SUBSTRING = 0.4      # manual search only: a typed word is inside a word of a term
SCORE_FUZZY = 0.3          # manual search only: a typo; multiplied by the similarity


class CatalogError(RuntimeError):
    """The catalog database is missing, unreadable or of an unexpected version."""


class NoteNotApprovedError(ValueError):
    """Plan matching was asked for a note the doctor has not approved."""


# --------------------------------------------------------------------------
# Tokenizing
# --------------------------------------------------------------------------
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
# Latin runs and non-Latin runs are separate tokens, so "בMRI" -> ["ב", "mri"].
_TOKEN_RE = re.compile(r"[a-z0-9]+|[^\W_a-z0-9]+")

# One-word prefixes that attach to the next word (after normalization: alef forms -> ا).
_ARABIC_PREFIXES = ("وال", "بال", "فال", "كال", "لل", "ال", "و", "ب", "ل", "ف", "ك")
_HEBREW_PREFIXES = ("וכש", "וש", "וה", "וב", "ול", "ומ", "שה", "שב", "של", "מה", "לה", "בה", "כש",
                    "ה", "ו", "ב", "ל", "מ", "ש", "כ")
_MIN_STEM = 3  # a prefix is stripped only if at least 3 letters remain


def tokenize(text: str) -> tuple[str, ...]:
    """Normalize ``text`` and split it into word tokens."""
    return tuple(_TOKEN_RE.findall(normalize(text).translate(_DIGITS)))


def _variants(token: str) -> frozenset[str]:
    """The token itself plus the token without a leading Arabic/Hebrew prefix."""
    forms = {token}
    for prefix in _ARABIC_PREFIXES + _HEBREW_PREFIXES:
        if token.startswith(prefix) and len(token) - len(prefix) >= _MIN_STEM:
            forms.add(token[len(prefix):])
    return frozenset(forms)


# Correct words that are one letter away from a conflict or negation word.
_NOT_TYPOS = frozenset({"cancer",   # cancel
                        "done"})    # dont


def _is_typo(typed: str, word: str) -> bool:
    """``typed`` is ``word`` with one typo. Used only to send a text to the doctor, never to match a service."""
    if typed in _NOT_TYPOS or typed.isdigit() or word.isdigit():
        return False
    if len(word) >= 4:          # one letter missing, extra, wrong, or two swapped
        return OSA.distance(typed, word, score_cutoff=1) <= 1
    # Short words: any edit would turn "no" into "on", so only a doubled letter or a swap in a 3-letter word.
    if len(typed) == len(word) + 1:
        return any(typed == word[:i + 1] + word[i:] for i in range(len(word)))
    return len(word) == 3 and len(typed) == 3 and sorted(typed) == sorted(word) and OSA.distance(typed, word) == 1


@dataclass(frozen=True)
class _Phrase:
    text: str                       # original wording (for reasons shown to the doctor)
    variants: tuple[frozenset[str], ...]

    @classmethod
    def of(cls, text: str) -> "_Phrase":
        return cls(text, tuple(_variants(t) for t in tokenize(text)))

    def spans(self, query: tuple[frozenset[str], ...], *, typos: bool = False) -> list[tuple[int, int]]:
        """Every (start, end) where this phrase occurs as consecutive query tokens.

        ``typos=True`` (conflict and negation words only) also accepts one typo per word.
        """
        n = len(self.variants)
        if n == 0:
            return []
        return [
            (i, i + n)
            for i in range(len(query) - n + 1)
            if all(self.variants[k] & query[i + k]
                   or (typos and any(_is_typo(a, b) for a in query[i + k] for b in self.variants[k]))
                   for k in range(n))
        ]


def _inside(span: tuple[int, int], others: Iterable[tuple[int, int]]) -> bool:
    return any(a <= span[0] and span[1] <= b for a, b in others)


def _overlaps(span: tuple[int, int], others: Iterable[tuple[int, int]]) -> bool:
    return any(span[0] < b and a < span[1] for a, b in others)


# --------------------------------------------------------------------------
# Conflict rules (decision 6): details that point to a different MoH code
#
# CONSERVATIVE, NOT CLINICALLY VALIDATED: these lists were written by the team
# to send doubtful requests to the doctor instead of matching them. A false
# alarm only costs a doctor review; a missed conflict could attach a wrong code.
# They are applied to the whole statement (not one clause), on purpose:
# "Brain MRI, with contrast" must stay blocked even though a comma separates
# the service from the detail.
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class _Rule:
    reason_code: str
    reason: str
    terms: tuple[_Phrase, ...]
    unless: tuple[_Phrase, ...] = ()   # a conflict term inside one of these is not a conflict


def _rule(reason_code: str, reason: str, terms: Iterable[str], unless: Iterable[str] = ()) -> _Rule:
    return _Rule(reason_code, reason, tuple(map(_Phrase.of, terms)), tuple(map(_Phrase.of, unless)))


# "without contrast" phrases: they confirm 70551 and are not negations of the request.
_NO_CONTRAST = (
    "without contrast", "without contrast material", "no contrast", "non contrast",
    "ללא חומר ניגוד", "בלי חומר ניגוד", "ללא ניגוד", "בלי ניגוד",
    "بدون صبغة", "بلا صبغة", "دون صبغة", "بدون مادة تباين", "دون مادة تباين", "بدون تباين", "دون تباين",
)

_EEG_VARIANTS = _rule(
    "eeg_variant",
    "Extended, 24-hour, video or telemetry EEG have their own MoH codes (e.g. 95813, 95950).",
    ("extended", "monitoring", "continuous", "telemetry", "24 hours", "24 hour", "24h", "video",
     "ambulatory", "sphenoidal",
     "רציף", "טלמטריה", "ניטור", "24 שעות", "וידאו",   # not bare "מעקב": it also means follow-up
     "متواصل", "مستمر", "مطول", "24 ساعة", "فيديو"),
)

CONFLICT_RULES: dict[str, tuple[_Rule, ...]] = {
    "svc_mri_brain": (
        _rule("contrast_requested",
              "70551 is brain MRI without contrast; MRI with contrast is a different code.",
              ("contrast", "gadolinium", "חומר ניגוד", "ניגוד", "صبغة", "مادة تباين", "تباين"),
              unless=_NO_CONTRAST),
    ),
    "svc_ct": (
        _rule("specific_ct_code",
              "L1039 covers only CT without a specific code; CTA, CT arthrography/urography "
              "(L1040), CT under general anesthesia (L1922) and virtual colonoscopy (L6375) differ.",
              ("cta", "angio", "angiography", "arthrography", "urography", "colonography",
               "virtual colonoscopy", "general anesthesia", "general anaesthesia", "coronary", "pet",
               "אנגיו", "אנגיוגרפיה", "ארתרוגרפיה", "אורוגרפיה", "קולונוסקופיה וירטואלית",
               "הרדמה כללית", "כלילי", "כליליים",
               "انجيو", "تصوير الاوعية", "تصوير المفاصل", "تصوير المسالك", "تنظير افتراضي",
               "تخدير عام", "تاجية")),
    ),
    "svc_colonoscopy_diag": (
        _rule("colonoscopy_variant",
              "L5378 is general diagnostic colonoscopy; 'population at risk' (45378), excision, "
              "stent and virtual colonoscopy have other codes.",
              ("population at risk", "at risk", "high risk", "risk group", "screening",
               "excision", "polypectomy", "stent", "virtual",
               "בסיכון", "סיכון גבוה", "אוכלוסיה בסיכון", "סקר", "כריתה", "כריתת פוליפ",
               "פוליפקטומיה", "סטנט", "תומכן", "וירטואלית",
               "خطر", "خطورة", "عالي الخطورة", "فئة خطر", "مسح", "استئصال", "ازالة سليلة",
               "دعامة", "افتراضي")),
    ),
    "svc_echo_tte_adult": (
        _rule("pediatric_echo",
              "93307 is adult TTE; child TTE has a different code (L3307).",
              ("child", "children", "pediatric", "paediatric", "infant", "baby", "newborn", "neonate",
               "ילד", "ילדה", "ילדים", "תינוק", "תינוקת", "פדיאטרי", "פדיאטרית", "יילוד",
               "طفل", "طفلة", "اطفال", "رضيع", "مولود")),
        _rule("other_echo_type",
              "93307 is transthoracic echo at rest; transesophageal, stress or fetal echo differ.",
              ("tee", "transesophageal", "transoesophageal", "stress", "fetal",
               "וושט", "מאמץ", "עובר", "عبر المريء", "جهد", "اجهاد", "جنين")),
    ),
    "svc_eeg": (
        _EEG_VARIANTS,
        _rule("eeg_sleep_requested",
              "Sleep EEG is a separate catalog service (95822).",
              ("sleep", "שינה", "نوم")),
    ),
    "svc_eeg_sleep": (_EEG_VARIANTS,),
    "svc_us_abdomen": (
        _rule("aortic_aneurysm_screening",
              "76700 excludes screening for aortic aneurysm.",
              ("aneurysm", "aortic", "aorta", "aaa",
               "מפרצת", "אאורטה", "אבי העורקים",
               "ابهر", "ام الدم", "تمدد الشريان")),
    ),
    "svc_duplex_neck_arteries": (
        _rule("unilateral_requested",
              "93880 is bilateral; the catalog has no unilateral neck-artery duplex.",
              ("unilateral", "one side", "חד צדדי", "חד צדדית", "جهة واحدة")),
    ),
    "svc_mammography_bilat": (
        _rule("mammography_variant",
              "77056 is bilateral diagnostic mammography; unilateral or guided/biopsy procedures differ.",
              ("unilateral", "one side", "biopsy", "guided", "guidance",
               "חד צדדי", "חד צדדית", "ביופסיה", "הכוונה",
               "جهة واحدة", "خزعة", "توجيه")),
    ),
    "svc_ecg": (
        _rule("ecg_variant",
              "93000 is a resting ECG; Holter (93224) and stress tests are different services.",
              ("holter", "stress", "הולטר", "מאמץ", "هولتر", "جهد", "اجهاد")),
    ),
    "svc_mri_knee": (
        _rule("contrast_requested",
              "73721 is lower-extremity joint MRI without contrast; MRI with contrast has no code here.",
              ("contrast", "gadolinium", "חומר ניגוד", "ניגוד", "صبغة", "مادة تباين", "تباين"),
              unless=_NO_CONTRAST),
        _rule("mri_variant",
              "MR angiography of the lower extremity is a different code (73725).",
              ("mra", "angiography", "angio", "אנגיו", "אנגיוגרפיה", "انجيو", "تصوير الاوعية")),
    ),
    "svc_xray_knee": (
        _rule("xray_variant",
              "73560 is up to two views per side; a third or further view (73562) and knee "
              "arthrography (73580) have other codes.",
              ("third view", "three views", "additional view", "additional views", "arthrography",
               "מבט שלישי", "שלושה מבטים", "מבט נוסף", "ארתרוגרפיה",
               "منظر ثالث", "ثلاث مناظر", "منظر اضافي", "تصوير المفصل بالصبغة")),
        _rule("other_modality",
              "The text names another imaging modality; the doctor must confirm which exam is meant.",
              ("mri", "תהודה", "رنين", "ct", "סי טי", "مقطعي", "طبقية",
               "ultrasound", "אולטרסאונד", "سونار", "الترا ساوند")),
    ),
}

# --------------------------------------------------------------------------
# Negation in plan statements (conservative, team-made; see the note above)
#
# A negation counts only when it is attached to the service mention, inside
# the same clause (clauses are split at , ; : ! ? and sentence-ending dots):
#
# * _NEGATION_BEFORE: a negating phrase anywhere before the mention
#   ("no need for CT", "לא נדרש CT", "لا داعي لتخطيط قلب").
# * _NEGATION_ADJACENT: a bare "no/not/לא/لا" only directly before the
#   mention ("not CT"). A bare "not" elsewhere proves nothing:
#   "ECG, not urgent" and "ECG not urgent" do not negate ECG.
# * _NEGATION_AFTER: a negating phrase after the mention ("CT not needed",
#   "CT בוטל", "تخطيط قلب غير ضروري").
# --------------------------------------------------------------------------
_NEGATION_BEFORE = tuple(map(_Phrase.of, (
    "no need", "no need for", "not needed", "not required", "not indicated", "do not", "dont",
    "don't", "cancel", "cancelled", "canceled", "refused", "refuses", "declined", "declines", "avoid",
    "לא נדרש", "לא נדרשת", "לא צריך", "אין צורך", "ללא צורך", "לא לבצע", "לא יבוצע", "לא להפנות",
    "בוטל", "בוטלה", "מבוטל", "סירב", "סירבה",
    "لا داعي", "لا حاجة", "لا يلزم", "لا نحتاج", "غير مطلوب", "غير ضروري", "الغاء", "ملغي",
    "رفض", "رفضت",
    "ما في داعي", "ما في حاجة", "ما في لزوم", "مش لازم", "مش ضروري", "بلاش",
)))
_NEGATION_ADJACENT = tuple(map(_Phrase.of, (
    "no", "not", "לא", "ולא", "אין", "ואין", "لا", "ولا", "ما", "وما",
)))
_NEGATION_AFTER = tuple(map(_Phrase.of, (
    "not needed", "not required", "not indicated", "cancelled", "canceled", "refused", "declined",
    "לא נדרש", "לא נדרשת", "לא צריך", "לא יבוצע", "בוטל", "בוטלה", "מבוטל",
    "غير مطلوب", "غير ضروري", "ملغي", "لا داعي له", "تم الغاؤه",
)))

# Clause boundaries. A dot splits only before whitespace or at the end, so "א.ק.ג" stays whole.
_CLAUSE_SPLIT_RE = re.compile(r"[,;:!?\n،؛]|\.(?=\s|$)")


# --------------------------------------------------------------------------
# Catalog (loaded read-only, then searched in memory)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class _Term:
    phrase: _Phrase
    field: str   # "name" or "keyword"
    lang: str    # "ar", "he" or "en"


@dataclass(frozen=True)
class CatalogService:
    """One catalog service, immutable all the way down.

    ``name`` and every entry of ``codes`` are read-only mappings
    (``MappingProxyType`` over private copies), so neither callers nor other
    code in the process can change the cached catalog. Use ``public()`` for a
    plain, independent ``dict`` copy.
    """

    service_id: str
    name: Mapping[str, str]
    category: str
    codes: tuple[Mapping[str, Any], ...]
    terms: tuple[_Term, ...]

    def __post_init__(self) -> None:
        # Copy first: wrapping the caller's own dict would leave a mutable reference outside.
        object.__setattr__(self, "name", MappingProxyType(dict(self.name)))
        object.__setattr__(self, "codes", tuple(MappingProxyType(dict(c)) for c in self.codes))
        object.__setattr__(self, "terms", tuple(self.terms))

    def public(self) -> dict[str, Any]:
        """A fresh, JSON-ready copy, so callers can never modify the catalog."""
        return {
            "service_id": self.service_id,
            "name": dict(self.name),
            "category": self.category,
            "codes": [dict(c) for c in self.codes],
        }


@dataclass(frozen=True)
class Catalog:
    services: tuple[CatalogService, ...]

    @classmethod
    def load(cls, path: str | Path = DEFAULT_DB_PATH) -> "Catalog":
        """Read the whole catalog through a read-only connection and close it."""
        check_sqlite_version()
        db = Path(path).resolve()
        if not db.is_file():
            raise CatalogError(f"catalog database not found: {db.name}")
        uri = db.as_uri() + "?mode=ro"  # as_uri() percent-encodes the Arabic folder name
        try:
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                conn.execute("PRAGMA query_only = ON")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    raise CatalogError(f"unexpected catalog schema version {version}")
                services = conn.execute(
                    "SELECT service_id, name_ar, name_he, name_en, category FROM services "
                    "ORDER BY service_id").fetchall()
                keywords = conn.execute(
                    "SELECT service_id, lang, keyword FROM service_keywords "
                    "ORDER BY service_id, keyword_id").fetchall()
                codes = conn.execute(
                    "SELECT service_id, authority, code, verification_status, source_name, "
                    "source_url, verified_on FROM service_codes "
                    "ORDER BY service_id, authority, code").fetchall()
        except sqlite3.Error as exc:
            raise CatalogError(f"cannot read the catalog database: {exc}") from exc

        kw_by_service: dict[str, list[tuple[str, str]]] = {}
        for service_id, lang, keyword in keywords:
            kw_by_service.setdefault(service_id, []).append((lang, keyword))
        codes_by_service: dict[str, list[dict[str, Any]]] = {}
        for service_id, authority, code, status, source_name, source_url, verified_on in codes:
            codes_by_service.setdefault(service_id, []).append({
                "authority": authority, "code": code, "verification_status": status,
                "source_name": source_name, "source_url": source_url, "verified_on": verified_on,
            })

        built = []
        for service_id, name_ar, name_he, name_en, category in services:
            names = {"ar": name_ar, "he": name_he, "en": name_en}
            terms = [_Term(_Phrase.of(text), "name", lang) for lang, text in names.items()]
            terms += [_Term(_Phrase.of(word), "keyword", lang) for lang, word in kw_by_service.get(service_id, [])]
            built.append(CatalogService(service_id, names, category,
                                        tuple(codes_by_service.get(service_id, [])), tuple(terms)))
        return cls(tuple(built))


@functools.lru_cache(maxsize=1)
def default_catalog() -> Catalog:
    """The committed catalog, loaded on first use (importing this module opens nothing)."""
    return Catalog.load(DEFAULT_DB_PATH)


# --------------------------------------------------------------------------
# Search
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class _Query:
    words: tuple[str, ...]                  # normalized tokens
    variants: tuple[frozenset[str], ...]    # each token with/without an Arabic/Hebrew prefix
    clause_of: tuple[int, ...]              # clause number of each token


def _prepare(text: Any) -> _Query:
    if not isinstance(text, str):
        raise TypeError("the query must be a str")
    if len(text) > MAX_QUERY_LENGTH:
        raise ValueError(f"the query is longer than {MAX_QUERY_LENGTH} characters")
    words: list[str] = []
    clause_of: list[int] = []
    for number, clause in enumerate(_CLAUSE_SPLIT_RE.split(text)):
        tokens = tokenize(clause)
        words.extend(tokens)
        clause_of.extend([number] * len(tokens))
    return _Query(tuple(words), tuple(_variants(w) for w in words), tuple(clause_of))


def _best_exact(service: CatalogService, query: _Query):
    """The best name/keyword occurrence: (score, length, term, span) or None."""
    best = None
    for term in service.terms:
        for span in term.phrase.spans(query.variants):
            full = span == (0, len(query.words))
            key = (SCORE_EXACT_FULL if full else SCORE_EXACT_PART, span[1] - span[0])
            if best is None or key > best[:2]:
                best = (*key, term, span)
    return best


# --------------------------------------------------------------------------
# Suggestions while typing (manual search only; plan matching never uses this)
# --------------------------------------------------------------------------
# Extra words for manual search only. They are not catalog keywords on purpose,
# so plan matching never reads them. Team-proposed; needs review.
SEARCH_ALIASES: Mapping[str, tuple[tuple[str, str], ...]] = MappingProxyType({
    "svc_mri_knee": (("ar", "برك"),),     # Hebrew "ברך" (knee) as typed in Arabic letters
    "svc_xray_knee": (("ar", "برك"),),
})

# Words that change the meaning of a request: typed in full or not at all, so
# "with contr..." is never completed into "without contrast".
_WHOLE_WORDS = frozenset(w for text in ("with", "without", "עם", "בלי", "ללא", "مع", "بدون", "بلا", "دون")
                         for w in tokenize(text))


def _word_match(typed: frozenset[str], word: str) -> tuple[int, float, str, int] | None:
    """How one typed word matches one word of a term: (tier, similarity, part, start) or None.

    Tier 0 = prefix, 1 = substring, 2 = fuzzy. ``part``/``start`` locate the matched letters in ``word``.
    """
    forms = sorted(typed, key=len, reverse=True)
    if typed & _WHOLE_WORDS:
        return (0, 1.0, word, 0) if word in typed else None
    stems = sorted(_variants(word), key=len, reverse=True)
    for form in forms:
        for stem in stems:
            if stem.startswith(form):
                return 0, 1.0, form, len(word) - len(stem)
    for form in forms:
        if len(form) >= MIN_PARTIAL_LENGTH and not form.isdigit() and form in word:
            return 1, 1.0, form, word.index(form)
    # Typos are compared without prefixes: a shared "ال" must not make "knee" (الركبة) look like "neck" (الرقبة).
    form, stem = min(forms, key=len), min(stems, key=len)
    if len(form) < MIN_FUZZY_LENGTH or form.isdigit():
        return None
    targets = [stem]
    if len(form) > MIN_FUZZY_LENGTH:   # a typo in a word that is still being typed
        targets += [stem[:len(form)], stem[:len(form) + 1]]
    best = max(fuzz.ratio(form, target) for target in targets)
    if best >= FUZZY_THRESHOLD:
        return 2, best / 100, word, 0
    return None


def _term_match(typed: tuple[frozenset[str], ...], term: _Term):
    """Every typed word must match a word of this one term: (tier, similarity, hits, words) or None."""
    words = tokenize(term.phrase.text)
    hits = []
    for variants in typed:
        options = [(m[0], -m[1], i, m) for i, word in enumerate(words) if (m := _word_match(variants, word))]
        if not options:
            return None
        _, _, index, match = min(options)
        hits.append((index, match))
    return max(m[0] for _, m in hits), min(m[1] for _, m in hits), hits, words


def _best_partial(service: CatalogService, typed: tuple[frozenset[str], ...]):
    """The best prefix, substring or fuzzy match of one service: (tier, similarity, term, hits, words)."""
    if not typed or len(" ".join(max(v, key=len) for v in typed)) < MIN_PARTIAL_LENGTH:
        return None
    aliases = tuple(_Term(_Phrase.of(word), "keyword", lang)
                    for lang, word in SEARCH_ALIASES.get(service.service_id, ()))
    best = None
    for term in service.terms + aliases:
        found = _term_match(typed, term)
        if found and (best is None or (found[0], -found[1]) < (best[0], -best[1])):
            best = (found[0], found[1], term, found[2], found[3])
    return best


def _parts(text: str, hits: Iterable[tuple[int, str, int]]) -> list[list[Any]]:
    """``text`` cut into [piece, is_matched] pairs. ``hits`` are (word index, matched letters, start in word).

    Matching works on the normalized text, so each normalized letter is traced back to its original one
    (diacritics and niqqud stay with their letter).
    """
    plain, origin = [], []
    for position, char in enumerate(text):
        for out in (normalize(char).translate(_DIGITS) or ("" if char.strip() else " ")):
            plain.append(out)
            origin.append(position)
    tokens = [m.start() for m in _TOKEN_RE.finditer("".join(plain))]
    marked: set[int] = set()
    for index, part, start in hits:
        if index < len(tokens):
            first = tokens[index] + start
            last = min(first + len(part), len(origin)) - 1
            if first <= last:
                end = origin[last] + 1
                while end < len(text) and not normalize(text[end]) and text[end].strip():
                    end += 1
                marked.update(range(origin[first], end))
    pieces: list[list[Any]] = []
    for position, char in enumerate(text):
        flag = position in marked
        if pieces and pieces[-1][1] is flag:
            pieces[-1][0] += char
        else:
            pieces.append([char, flag])
    return pieces


def _highlight(entry: dict[str, Any], typed: tuple[frozenset[str], ...]) -> list[list[Any]]:
    """``matched_parts`` of an exact match: the typed words found in its matched term."""
    words = tokenize(entry["matched_term"])
    hits = []
    for variants in typed:
        for index, word in enumerate(words):
            match = _word_match(variants, word)
            if match:
                hits.append((index, match[2], match[3]))
    return _parts(entry["matched_term"], hits)


def _negation_words(query: _Query) -> tuple[set[int], _Phrase | None]:
    """Positions of negating words in a search text ("without contrast" is not one), and the first phrase."""
    allowed = [s for p in map(_Phrase.of, _NO_CONTRAST) for s in p.spans(query.variants)]
    positions: set[int] = set()
    first = None
    for phrase in _NEGATION_BEFORE + _NEGATION_ADJACENT + _NEGATION_AFTER:
        for span in phrase.spans(query.variants, typos=True):
            if not _inside(span, allowed):
                positions.update(range(*span))
                first = first or phrase
    return positions, first


def _by_code(catalog: Catalog, text: str) -> list[dict[str, Any]]:
    """Services with a code equal to the whole query (case-insensitive). Never a partial code."""
    wanted = text.strip().translate(_DIGITS).casefold()
    found = []
    for service in catalog.services:
        for code in service.codes:
            if str(code["code"]).casefold() == wanted:
                value = str(code["code"])
                found.append({**service.public(), "score": SCORE_EXACT_FULL, "match_type": "code",
                              "matched_field": "code", "matched_lang": None, "matched_term": value,
                              "matched_parts": [[value, True]], "reason": f"code '{value}' matched the text"})
                break
    return found


def _conflict(service_id: str, query: _Query):
    """The first conflict rule triggered anywhere in the text: (rule, term) or None."""
    for rule in CONFLICT_RULES.get(service_id, ()):
        allowed = [s for p in rule.unless for s in p.spans(query.variants)]
        for term in rule.terms:
            if any(not _inside(span, allowed) for span in term.spans(query.variants, typos=True)):
                return rule, term
    return None


def _negation_of(mention: tuple[int, int], query: _Query) -> _Phrase | None:
    """The negation attached to one service mention, or None (see _NEGATION_* above)."""
    first, last = query.clause_of[mention[0]], query.clause_of[mention[1] - 1]

    def same_clause(span: tuple[int, int]) -> bool:
        return first <= query.clause_of[span[0]] and query.clause_of[span[1] - 1] <= last

    for phrase in _NEGATION_BEFORE:
        if any(same_clause(s) and s[1] <= mention[0] for s in phrase.spans(query.variants, typos=True)):
            return phrase
    for phrase in _NEGATION_ADJACENT:
        if any(same_clause(s) and s[1] == mention[0] for s in phrase.spans(query.variants, typos=True)):
            return phrase
    for phrase in _NEGATION_AFTER:
        if any(same_clause(s) and s[0] >= mention[1] for s in phrase.spans(query.variants, typos=True)):
            return phrase
    return None


def _describe(term: _Term, partial: bool) -> dict[str, Any]:
    return {
        "matched_field": term.field,
        "matched_lang": term.lang,
        "matched_term": term.phrase.text,
        "reason": (f"{'Part of ' if partial else ''}{term.field} '{term.phrase.text}' "
                   f"({term.lang}) matched the text"),
    }


def _match(service: CatalogService, score: float, term: _Term) -> dict[str, Any]:
    result = service.public()
    result.update({"score": score, "match_type": "exact", **_describe(term, partial=False)})
    return result


def _candidate(service: CatalogService, tier: int, similarity: float, term: _Term,
               hits: list, words: tuple[str, ...]) -> dict[str, Any]:
    # No codes: a candidate is only a suggestion until the doctor selects it (select_service).
    match_type, score = (("prefix", SCORE_PARTIAL), ("substring", SCORE_SUBSTRING),
                         ("fuzzy", round(SCORE_FUZZY * similarity, 3)))[tier]
    return {
        "service_id": service.service_id,
        "name": dict(service.name),
        "category": service.category,
        "score": score,
        "match_type": match_type,
        **_describe(term, partial=True),
        "reason": f"{match_type} match with {term.field} '{term.phrase.text}' ({term.lang})",
        "matched_parts": _parts(term.phrase.text, [(i, m[2], m[3]) for i, m in hits]),
        "requires_doctor_selection": True,
    }


def _excluded(service: CatalogService, reason_code: str, reason: str, conflict_term: str) -> dict[str, Any]:
    # No codes: an uncertain match must not carry a code into the referral.
    return {
        "service_id": service.service_id,
        "name": dict(service.name),
        "category": service.category,
        "reason_code": reason_code,
        "reason": reason,
        "conflict_term": conflict_term,
    }


@dataclass
class _Outcome:
    matches: list[tuple[dict[str, Any], tuple[int, int]]]   # (entry, span of the mention)
    candidates: list[dict[str, Any]]
    excluded: list[dict[str, Any]]


def _search(query: _Query, catalog: Catalog, *, allow_partial: bool) -> _Outcome:
    found: list[tuple[tuple, dict[str, Any], tuple[int, int]]] = []
    partial: list[tuple[tuple, dict[str, Any]]] = []
    blocked: list[tuple[dict[str, Any], tuple[int, int] | None]] = []

    negated, negation = _negation_words(query) if allow_partial else (set(), None)
    typed = tuple(v for i, v in enumerate(query.variants) if i not in negated)

    for service in catalog.services:
        exact = _best_exact(service, query) if query.words else None
        if exact is not None:
            score, length, term, span = exact
            conflict = _conflict(service.service_id, query)
            if conflict is None:
                found.append(((-score, -length, service.service_id), _match(service, score, term), span))
                continue
        elif allow_partial and (best := _best_partial(service, typed)) is not None:
            tier, similarity, term, hits, words = best
            span = None
            # Check the typed text and also what it was completed to ("contrst" -> "contrast").
            completed = " ".join(words[i] for i, _ in hits)
            conflict = _conflict(service.service_id, query) or _conflict(service.service_id, _prepare(completed))
            if conflict is None and negation is not None:
                blocked.append((_excluded(service, "negated_statement", _NEGATED_SEARCH, negation.text), span))
                continue
            if conflict is None:
                partial.append(((tier, -similarity, service.service_id),
                                _candidate(service, tier, similarity, term, hits, words)))
                continue
        else:
            continue
        rule, term_hit = conflict
        blocked.append((_excluded(service, rule.reason_code, rule.reason, term_hit.text), span))

    found.sort(key=lambda item: item[0])
    partial.sort(key=lambda item: item[0])
    matched_spans = [span for _, _, span in found]
    # A blocked service whose words were explained by a more specific match is dropped
    # (e.g. "sleep EEG": regular EEG is blocked, sleep EEG matched the same words).
    excluded = [entry for entry, span in blocked if span is None or not _overlaps(span, matched_spans)]
    return _Outcome([(entry, span) for _, entry, span in found], [entry for _, entry in partial], excluded)


_NEGATED_SEARCH = "The search text negates this service; the doctor must confirm."


def _status(matches: list, candidates: list, excluded: list) -> str:
    if excluded:
        return "needs_review"
    if matches:
        return "found"
    return "candidates" if candidates else "not_found"


def search_services(query: str, catalog: Catalog | None = None) -> dict[str, Any]:
    """Manual search: names, keywords and exact codes, any of the three languages.

    Exact matches go to ``matches``. Part of a word or a typo goes only to
    ``candidates``, without codes, for the doctor to choose from. Nothing is
    ever selected here.
    """
    catalog = catalog or default_catalog()
    prepared = _prepare(query)
    outcome = _search(prepared, catalog, allow_partial=True)
    excluded = list(outcome.excluded)
    matches = _by_code(catalog, query)
    candidates = outcome.candidates
    if matches:
        candidates = []
    for entry, span in outcome.matches:
        negation = _negation_of(span, prepared)
        if negation is None:
            entry["matched_parts"] = _highlight(entry, prepared.variants)
            matches.append(entry)
        else:
            excluded.append(_excluded(_service(catalog, entry["service_id"]), "negated_statement",
                                      _NEGATED_SEARCH, negation.text))
    matches = matches[:MAX_RESULTS]
    candidates = candidates[:MAX_RESULTS - len(matches)]
    return {
        "status": _status(matches, candidates, excluded),
        "matches": matches,
        "candidates": candidates,
        "excluded": excluded,
    }


def select_service(service_id: str, catalog: Catalog | None = None) -> dict[str, Any]:
    """The doctor explicitly picked a service (e.g. a manual-search candidate).

    Returns the catalog entry with its codes. ``moh_<code>`` is looked up in the
    loaded price list. An unknown ``service_id`` raises ``LookupError``: a
    service or code that is in neither is never created.
    """
    if not isinstance(service_id, str):
        raise TypeError("service_id must be a str")
    catalog = catalog or default_catalog()
    for service in catalog.services:
        if service.service_id == service_id:
            return dict(service.public(), match_type="doctor_selected")
    if service_id.startswith(moh_catalog.SERVICE_ID_PREFIX):
        entry = _from_price_list(service_id[len(moh_catalog.SERVICE_ID_PREFIX):], catalog)
        if entry is not None:
            return entry
    raise LookupError("service not found in catalog")


def _from_price_list(code: str, catalog: Catalog) -> dict[str, Any] | None:
    """A price-list service. A curated code is refused here: it is chosen under its own id and rules."""
    table = moh_catalog.available_table()
    service = table.get(code) if table else None
    if service is None or any(c["code"] == code for s in catalog.services for c in s.codes):
        return None
    return {"service_id": service.service_id, "name": dict(service.name), "category": "",
            "codes": [service.code_entry()], "name_ar_source": service.name_ar_source,
            "match_type": "doctor_selected"}


def match_plan(note: dict[str, Any], catalog: Catalog | None = None) -> dict[str, Any]:
    """Services the doctor explicitly wrote in the plan of an approved note.

    Only ``doctor_statement`` items of the ``plan`` section are read (exact
    names/keywords; no partial matching, nothing inferred from symptoms).
    Every service mentioned is handled on its own: a negation attached to its
    mention, or a conflict rule, moves only that service to ``excluded``
    (without codes); the other services of the same statement stay matched.
    """
    if not isinstance(note, dict) or note.get("status") != "approved" or not note.get("approval"):
        raise NoteNotApprovedError("plan matching needs a note approved by the doctor")
    catalog = catalog or default_catalog()

    matches: dict[str, dict[str, Any]] = {}
    excluded: list[dict[str, Any]] = []
    checked = 0
    for section in note.get("sections", []):
        if section.get("name") != "plan":
            continue
        for statement in section.get("statements", []):
            if statement.get("kind") != "doctor_statement":
                continue  # AI suggestions and patient statements are never a basis for a referral
            checked += 1
            sid = statement.get("id")
            query = _prepare(statement.get("text", ""))
            outcome = _search(query, catalog, allow_partial=False)
            for entry, span in outcome.matches:
                negation = _negation_of(span, query)
                if negation is not None:
                    excluded.append(dict(_excluded(
                        _service(catalog, entry["service_id"]), "negated_statement",
                        "The plan negates this service; the doctor must confirm.",
                        negation.text), statement_id=sid))
                elif entry["service_id"] in matches:
                    matches[entry["service_id"]]["statement_ids"].append(sid)
                else:
                    matches[entry["service_id"]] = dict(entry, statement_ids=[sid])
            excluded.extend(dict(e, statement_id=sid) for e in outcome.excluded)

    found = list(matches.values())
    return {"status": _status(found, [], excluded), "matches": found, "excluded": excluded,
            "statements_checked": checked}


def _service(catalog: Catalog, service_id: str) -> CatalogService:
    return next(s for s in catalog.services if s.service_id == service_id)
