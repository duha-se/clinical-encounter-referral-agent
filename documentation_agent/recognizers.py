"""Whole-clause recognizers: nothing is ever matched inside a longer statement."""

import re
from dataclasses import dataclass, replace

from .claims import AllergyReport, ClinicianOrder, Duration, ImagingExam, KneePain, Side
from .medications import HOLD_ONLY_SPELLINGS, MEDICATIONS
from .normalize import is_arabic_mark, normalize

# No substring match: modifiers, another clause, questions or quotes do not
# turn into a blanket denial. A leading conversational "no," is allowed.
_DENIAL = re.compile(
    r"(?:لا[،,] *)?(?P<clause>(?:انا )?"
    r"(?:ما عندي|ما في عندي|ليس لدي|ليس عندي|لا يوجد عندي|ما عنديش)"
    r" (?:اي )?حساسيه(?: (?P<known>معروفه))?(?: ابدا)?)[.!؟?]?"
)
_ALLERGY_MENTION = re.compile(r"حساس|تحسس|\ballerg\w*|אלרג|רגישות", re.IGNORECASE)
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


# Patient-reported medication allergy. The drug must come from the closed
# vocabulary and the segment must be the whole statement: no severity, reaction,
# doubt, negation, question, relative or second clause.
_NAMES = {normalize(name)[0]: row for row, names in enumerate(MEDICATIONS) for name in names}
_DRUG = "(?:ال)?(?:" + "|".join(map(re.escape, sorted(_NAMES, key=len, reverse=True))) + ")"


def _names(first: str, joiner: str) -> str:
    return f"{first}(?P<names>{_DRUG}(?:(?:{joiner}){_DRUG}){{0,9}})"


_AR_JOIN = r"(?: ?[،,] ?| )(?:و ?)?(?:من |علي )?|و"
_EN_JOIN = r" ?, ?(?:and )?| and "
_HE_JOIN = r" ?, ?(?:ו-?)?(?:ל[-־]?)?| ו-?(?:ל[-־]?)?"
# "I once took [a medicine with] X and got a rash [all over my body]". Arabic only.
# The sentence is quoted, never paraphrased, and no severity is derived from it.
_AR_REACTION = (
    rf"(?:مره )?اخدت (?:دوا فيه )?(?P<drug>{_DRUG}) و(?:طلع|صار) معي طفح(?: بكل جسمي)?"
)
_REPORT = {
    "ar": (
        re.compile(
            r"(?:(?:اه|ايوه|ايوا|ايه|نعم)[،,] ?)?و?(?:انا )?(?:عندي|لدي) حساسيه "
            + _names("(?:من|علي) ", _AR_JOIN)
            + rf"(?:[.!] (?P<reaction>{_AR_REACTION}))?[.!]?", re.IGNORECASE),
    ),
    "en": (
        re.compile(
            r"(?:yes, ?)?(?:i am|i'm) allergic to " + _names("", _EN_JOIN) + "[.!]?", re.IGNORECASE),
        re.compile(
            r"(?:yes, ?)?i have (?:an allergy|allergies) to " + _names("", _EN_JOIN) + "[.!]?", re.IGNORECASE),
        re.compile(
            rf"(?:yes, ?)?i have an? (?P<names>{_DRUG}) allergy[.!]?", re.IGNORECASE),
    ),
    "he": (
        re.compile(
            r"(?:כן, ?)?(?:יש לי אלרגיה|אני (?:אלרגי|אלרגית)) "
            + _names("ל[-־]?", _HE_JOIN) + "[.!]?", re.IGNORECASE),
    ),
}


def _original_end(text: str, offsets: tuple[int, ...], end: int) -> int:
    position = offsets[end - 1] + 1
    while position < len(text) and is_arabic_mark(text[position]):
        position += 1
    return position


def recognize_allergy_report(text: str, segment_id: int, lang: str) -> AllergyReport | None:
    report = _whole_report(text, segment_id, lang)
    if report is None and lang == "ar":
        pair = recognize_knee_and_allergy(text, segment_id)
        report = pair[1] if pair is not None else None
    return report


def _whole_report(text: str, segment_id: int, lang: str) -> AllergyReport | None:
    normalized, offsets = normalize(text)
    normalized = normalized.replace("’", "'")  # same length, so offsets still hold
    for pattern in _REPORT.get(lang, ()):
        match = pattern.fullmatch(normalized)
        if match is None:
            continue
        first, last = match.span("names")
        allergens = tuple(
            text[offsets[found.start()]:_original_end(text, offsets, found.end())]
            for found in re.compile(_DRUG, re.IGNORECASE).finditer(normalized, first, last)
        )
        reaction = None
        if match.groupdict().get("reaction") is not None:
            if not medications_mentioned(match["drug"]) <= medications_mentioned(match["names"]):
                return None  # a reaction to a drug that was not reported
            start, end = match.span("reaction")
            reaction = text[offsets[start]:_original_end(text, offsets, end)]
        return AllergyReport(segment_id, offsets[0], _original_end(text, offsets, len(normalized)),
                             allergens, reaction)
    return None


def recognize_reaction(text: str, drugs: frozenset[int]) -> str | None:
    """A whole reaction sentence naming one of ``drugs``, as spoken, or None."""
    normalized, offsets = normalize(text)
    match = re.fullmatch(rf"(?P<reaction>{_AR_REACTION})[.!]?", normalized, re.IGNORECASE)
    if match is None or not medications_mentioned(match["drug"]) <= drugs:
        return None
    end = match.end("reaction")
    return text[offsets[0]:_original_end(text, offsets, end)]


_REACTION_WORD = re.compile(r"طفح|\brash|פריחה", re.IGNORECASE)


def mentions_reaction(text: str) -> bool:
    """A hold signal only."""
    return _REACTION_WORD.search(normalize(text)[0]) is not None


def medications_mentioned(text: str) -> frozenset[int]:
    """Vocabulary rows named anywhere in the text. A hold signal only, never a claim."""
    normalized = normalize(text)[0].lower()
    return frozenset(
        row for name, row in _NAMES.items()
        if re.search(rf"\b{re.escape(name)}\b" if name.isascii() else re.escape(name), normalized)
    )


def possibly_misheard_medications(text: str) -> frozenset[int]:
    """Rows a spelling might have meant. Only ever a hold signal."""
    normalized = normalize(text)[0]
    return frozenset(
        _NAMES[normalize(meant)[0]] for heard, meant in HOLD_ONLY_SPELLINGS.items()
        if normalize(heard)[0] in normalized
    )


# What a doctor may say once a drug allergy is reported. Whole sentences only:
# a question that carries a statement, a tag ("صح؟") or a negation is not listed.
_ANY_DRUG = "(?:اي (?:دوا|دواء|ادويه))"
_EN_DRUG = rf"(?:any (?:medications?|medicines?|drugs?)|{_DRUG})"
_DOCTOR_QUESTION = re.compile(
    rf"(?:هل |في )?(?:عندك|عندكي) حساسيه(?: من (?:{_ANY_DRUG}|{_DRUG}))?[؟?]"
    rf"|هل (?:عندك|عندكي) حساسيه(?: من (?:{_ANY_DRUG}|{_DRUG}))?"
    rf"|و?غير {_DRUG}[؟?]"
    rf"|do you have (?:any allergies|an allergy)(?: to {_EN_DRUG})?\??"
    rf"|are you allergic to {_EN_DRUG}\??"
    rf"|(?:האם )?(?:יש לך )?(?:אלרגיה|אלרגיות|רגישות)(?: ל(?:תרופות|[-־]?{_DRUG}))?\?",
    re.IGNORECASE,
)
_ACKNOWLEDGMENT = re.compile(
    rf"(?:تمام[،,] )?(?:بسجلها|سجلتها) بالملف: حساسيه من (?P<drug>{_DRUG})[.!]?", re.IGNORECASE
)
# Wider than the accepted form: a clinician recording an allergy in the file.
_ACKNOWLEDGMENT_SIGNAL = re.compile(r"(?:بسجلها|سجلتها) بالملف[:،,]? ?حساسيه")
_FILLER = re.compile(r"(?:منيح|تمام|طيب)[.!]?")
_SENTENCE = re.compile(r"[^.!?؟]+[.!?؟]*")


def unbacked_acknowledgment(text: str, drugs: frozenset[int]) -> bool:
    """True if a clinician records an allergy that ``drugs`` (what the patient has
    reported so far) does not exactly cover. A hold signal only."""
    for sentence in _SENTENCE.findall(normalize(text)[0]):
        if _ACKNOWLEDGMENT_SIGNAL.search(sentence):
            ack = _ACKNOWLEDGMENT.fullmatch(sentence.strip())
            if ack is None or not medications_mentioned(ack["drug"]) <= drugs:
                return True
    return False


def is_safe_doctor_remark(text: str, drugs: frozenset[int]) -> bool:
    """Every sentence is a listed question, an acknowledgment of exactly a reported
    drug, a filler word, or a question about something else. Never evidence."""
    for sentence in _SENTENCE.findall(normalize(text)[0]):
        sentence = sentence.strip()
        if _DOCTOR_QUESTION.fullmatch(sentence) or _FILLER.fullmatch(sentence):
            continue
        ack = _ACKNOWLEDGMENT.fullmatch(sentence)
        if ack is not None and medications_mentioned(ack["drug"]) <= drugs:
            continue
        if (sentence.endswith(("?", "؟")) and not mentions_allergy(sentence)
                and not medications_mentioned(sentence) & drugs):
            continue
        return False
    return True


# A following remark that takes the report back without naming it.
_RETRACTION = re.compile(
    r"(?:(?:بس|لكن|but|אבל)[،,]? )?(?:actually[،,]? )?"
    r"(?:يمكن\b|مش متاكد|مش اكيد|ما بعرف|maybe\b|i think\b|i'm not sure|not sure|"
    r"אולי|אני לא בטוח|לא בטוח)", re.IGNORECASE
)


def is_retraction(text: str) -> bool:
    return _RETRACTION.match(normalize(text)[0].replace("’", "'")) is not None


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
    claim = _whole_knee_pain(text, segment_id)
    if claim is None:
        pair = recognize_knee_and_allergy(text, segment_id)
        claim = pair[0] if pair is not None else None
    return claim


def _whole_knee_pain(text: str, segment_id: int) -> KneePain | None:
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


# The one composition: a knee-pain clause and an allergy clause in one segment.
# The second clause must restate the first person and follow "و" or punctuation.
_CLAUSE_JOIN = re.compile(r"(?:[،,.] ?و?| و)(?=(?:انا )?(?:عندي|لدي) )")


def recognize_knee_and_allergy(text: str, segment_id: int) -> tuple[KneePain, AllergyReport] | None:
    """Both claims, each accepted by its own whole-clause recognizer, or None.
    Arabic only, either order, no reaction sentence, nothing else in the segment."""
    normalized, offsets = normalize(text)
    found = []
    for join in _CLAUSE_JOIN.finditer(normalized):
        shift = offsets[join.end()]
        clauses = ((text[:offsets[join.start()]], 0), (text[shift:], shift))
        for (knee_text, knee_at), (report_text, report_at) in (clauses, clauses[::-1]):
            knee = _whole_knee_pain(knee_text, segment_id)
            report = _whole_report(report_text, segment_id, "ar")
            if knee is not None and report is not None and report.reaction is None:
                found.append((
                    replace(knee, start=knee.start + knee_at, end=knee.end + knee_at),
                    replace(report, start=report.start + report_at, end=report.end + report_at),
                ))
    return found[0] if len(found) == 1 else None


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
