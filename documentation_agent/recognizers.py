"""Phase 1 recognizes only complete Arabic first-person allergy denials."""

import re
from dataclasses import dataclass

from .claims import ClinicianOrder, Duration, ImagingExam, KneePain, Side
from .normalize import is_arabic_mark, normalize

# No substring match: modifiers, another clause, questions or quotes do not
# turn into a blanket denial. A leading conversational "no," is allowed.
_DENIAL = re.compile(
    r"(?:لا[،,] *)?(?P<clause>(?:انا )?"
    r"(?:ما عندي|ما في عندي|ليس لدي|ليس عندي|لا يوجد عندي|ما عنديش)"
    r" (?:اي )?حساسيه(?: (?P<known>معروفه))?(?: ابدا)?)[.!؟?]?"
)
_ALLERGY_MENTION = re.compile(r"حساس|\ballerg\w*|אלרג|רגישות", re.IGNORECASE)
_POSITIVE_OR_QUALIFIED = re.compile(
    r"(?:انا )?(?:عندي|لدي) (?:اي )?حساسي[هة](?: +\S.*)?[.!]?|"
    r"(?:انا )?(?:ما عندي|ليس لدي) حساسي[هة] (?:من|لـ?) \S.*"
)


@dataclass(frozen=True)
class AllergyDenial:
    segment_id: int
    start: int  # Python character offsets in the original text
    end: int    # exclusive
    known: bool


def recognize_denial(text: str, segment_id: int) -> AllergyDenial | None:
    normalized, offsets = normalize(text)
    if "؟" in normalized or "?" in normalized:
        return None
    match = _DENIAL.fullmatch(normalized)
    if match is None:
        return None
    start, end = match.span("clause")
    original_end = offsets[end - 1] + 1
    # Keep any trailing diacritics on the last character of the evidence.
    while original_end < len(text) and is_arabic_mark(text[original_end]):
        original_end += 1
    return AllergyDenial(segment_id, offsets[start], original_end, match["known"] is not None)


def mentions_allergy(text: str) -> bool:
    normalized, _ = normalize(text)
    return _ALLERGY_MENTION.search(normalized) is not None


def is_potential_conflict(text: str) -> bool:
    normalized, _ = normalize(text)
    return _POSITIVE_OR_QUALIFIED.fullmatch(normalized) is not None


# A doctor telling the patient "you have an allergy (to X)". Used only to hold a
# draft that also holds a patient denial; it never becomes an allergy claim.
_CLINICIAN_ALLERGY_ASSERTION = re.compile(
    r"(?:انت |انتي )?عندك (?:اي )?حساسي[هة](?: +\S.*)?[.!]?"
)
_QUESTION_OPENER = re.compile(r"(?:هل|شو|ايش|في|فيه|اذا) ")


def is_clinician_allergy_assertion(text: str) -> bool:
    normalized, _ = normalize(text)
    if "؟" in normalized or "?" in normalized or _QUESTION_OPENER.match(normalized):
        return False
    return _CLINICIAN_ALLERGY_ASSERTION.fullmatch(normalized) is not None


# English / Hebrew doctor assertions: "You have a penicillin allergy.",
# "יש לך אלרגיה לפניצילין." Whole clause, at most one allergen word. Hold signal only.
_EN_WORD = r"[a-z][a-z-]*"
_EN_CLINICIAN_ASSERTION = re.compile(
    rf"(?:(?:you have|you've got|you have got) (?:an? )?(?:{_EN_WORD} )?allerg(?:y|ies)"
    rf"(?: to {_EN_WORD})?|(?:you are|you're) allergic to {_EN_WORD})[.!]?",
    re.IGNORECASE,
)
_HE_WORD = r"[א-ת]+"
_HE_CLINICIAN_ASSERTION = re.compile(
    rf"(?:(?:(?:אתה|את) )?יש לך (?:אלרגיה|אלרגיות)(?: ל{_HE_WORD})?"
    rf"|(?:אתה אלרגי|את אלרגית) ל{_HE_WORD})[.!]?"
)
# Negation, uncertainty, "any"/"something" (unpunctuated questions) and other people.
_NOT_AN_ASSERTION = frozenset({
    "no", "not", "never", "none", "without", "any", "anything", "some", "something",
    "maybe", "perhaps", "might", "may", "could", "possible", "possibly", "probable",
    "probably", "likely", "suspected", "think", "family", "history", "mother", "father",
    "לא", "אין", "אולי", "ייתכן", "יתכן", "כנראה", "חושד", "חושדת", "משהו", "למשהו",
    "כלשהי", "כלשהו", "כלשהן", "משפחה", "משפחתית", "משפחתי", "אמא", "אבא", "האם", "נכון",
})


def is_foreign_clinician_allergy_assertion(text: str, lang: str) -> bool:
    """True only for an explicit, unqualified English or Hebrew positive assertion."""
    if lang not in {"en", "he"}:
        return False
    normalized = normalize(text)[0].replace("’", "'")
    if "?" in normalized or "؟" in normalized:
        return False
    words = {word.lower() for word in re.findall(r"[\w']+", normalized)}
    if words & _NOT_AN_ASSERTION or any(word.endswith("n't") for word in words):
        return False
    return (_EN_CLINICIAN_ASSERTION.fullmatch(normalized) is not None
            or _HE_CLINICIAN_ASSERTION.fullmatch(normalized) is not None)


# Scope of this slice: only directly reported, unqualified knee pain.
_DURATION: dict[str, Duration] = {"يومين": "two_days", "اسبوعين": "two_weeks", "شهر": "month"}
# Exactly one explicit side, directly after the knee (normalize folds ى to ي).
# Two sides, "both", or "the knees" fail the full match and are held.
_SIDE: dict[str, Side] = {
    "اليسري": "left", "اليسار": "left", "الشمال": "left",
    "اليمني": "right", "اليمين": "right",
}
_KNEE_PAIN = re.compile(
    r"(?P<clause>(?:انا )?عندي (?:وجع|الم) (?:بالركبه|بركبتي|في ركبتي)"
    r"(?: (?P<side>اليسري|اليسار|الشمال|اليمني|اليمين))?"
    r"(?: من (?P<duration>يومين|اسبوعين|شهر))?)[.!]?"
)
_KNEE_MENTION = re.compile(r"(?:ركب[هة]|ركبتي|\bknee\b|ברך)")
_PAIN_MENTION = re.compile(r"(?:وجع|\bالم\b|\bpain\b|כאב)")


def mentions_knee_pain(text: str) -> bool:
    """This is an abstention trigger only; a keyword match creates no claim."""
    normalized, _ = normalize(text)
    return _KNEE_MENTION.search(normalized) is not None and _PAIN_MENTION.search(normalized) is not None


def recognize_knee_pain(text: str, segment_id: int) -> KneePain | None:
    normalized, offsets = normalize(text)
    match = _KNEE_PAIN.fullmatch(normalized)
    if match is None:
        return None
    start, end = match.span("clause")
    original_end = offsets[end - 1] + 1
    while original_end < len(text) and is_arabic_mark(text[original_end]):
        original_end += 1
    duration, side = match["duration"], match["side"]
    return KneePain(segment_id, offsets[start], original_end,
                    _DURATION[duration] if duration is not None else None,
                    _SIDE[side] if side is not None else None)


_MRI = r"(?:تصوير رنين مغناطيسي|(?:صوره|تصوير) mri) للركبه"
_XRAY = r"(?:صوره اشعه|تصوير بالاشعه السينيه) للركبه"
_ORDER = re.compile(
    rf"(?P<clause>(?:انا )?(?:بطلب|رح اطلب|ساطلب|بدي اطلب) "
    rf"(?:(?P<mri>{_MRI})|(?P<xray>{_XRAY})))[.!]?", re.IGNORECASE
)
# "شطبنا الرنين." and "خلص، ما في داعي للـMRI." (tatweel is dropped by normalize).
_WITHDRAWAL_LEAD = (
    r"(?:خلص[،,] *)?"
    r"(?:(?:الغيت (?:ال)?طلب|ما بنحتاج|ما رح اطلب|لا تطلب|شطبنا) |ما في داعي لل?)"
)
_WITHDRAWAL = re.compile(
    rf"{_WITHDRAWAL_LEAD}(?:(?P<mri>{_MRI})|(?P<xray>{_XRAY}))[.!]?", re.IGNORECASE
)
# Same modality, site omitted (or the knee): "ألغيت طلب الـMRI." Any other site
# fails the full match, so it cannot hold a knee order.
_BARE_WITHDRAWAL = re.compile(
    rf"{_WITHDRAWAL_LEAD}"
    r"(?:(?P<mri>(?:ال)?mri|(?:ال)?رنين(?: (?:ال)?مغناطيسي)?)|(?P<xray>(?:ال)?اشعه))"
    r"(?: للركبه)?[.!]?", re.IGNORECASE
)


def recognize_clinician_order(text: str, segment_id: int) -> ClinicianOrder | None:
    """Whole-clause match: no questions, hedges, extra clauses, or missing site."""
    normalized, offsets = normalize(text)
    match = _ORDER.fullmatch(normalized)
    if match is None:
        return None
    start, end = match.span("clause")
    original_end = offsets[end - 1] + 1
    while original_end < len(text) and is_arabic_mark(text[original_end]):
        original_end += 1
    return ClinicianOrder(segment_id, offsets[start], original_end,
                          "knee_mri" if match["mri"] is not None else "knee_xray")


def withdrawn_exam(text: str) -> ImagingExam | None:
    """Conservative hold signal, never an order or a referral."""
    normalized, _ = normalize(text)
    match = _WITHDRAWAL.fullmatch(normalized) or _BARE_WITHDRAWAL.fullmatch(normalized)
    if match is None:
        return None
    return "knee_mri" if match["mri"] is not None else "knee_xray"
