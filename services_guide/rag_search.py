"""Manual search over the 12 curated services **and** the MoH price list.

The curated search (``search_tool.search_services``) runs first and unchanged.
The price-list index only adds to its answer:

* Everything it adds is a **candidate**: no ``codes``, never ``found``, never
  selected. The doctor picks. (A whole code typed by the doctor is a match, as
  before.)
* Order: the curated matches and candidates first (their boost), then the price
  list by score.
* Similarity of meaning adds entries only when no entry holds the typed words;
  otherwise it only orders the entries that do.
* A weak similarity is not shown. No strong result gives an empty list and a
  message, never "the nearest thing".
* Contrast and negation: a service that says the opposite of what was typed
  goes to ``excluded`` without its code, and the status is ``needs_review``.
  Asking *for* contrast is always ``needs_review``: many names do not say.

The word lists are team-made safety rules, not clinically validated.
"""
from __future__ import annotations

from typing import Any

from services_guide import search_tool
from services_guide.moh_catalog import MACHINE_TRANSLATED, MohService
from services_guide.moh_index import MohIndex, default_index
from services_guide.search_tool import Catalog, default_catalog

MAX_RESULTS = 10          # matches + candidates
MAX_EXCLUDED = 5          # price-list entries listed for review
# e5 similarities are compressed: unrelated texts already score about 0.80.
# Calibrated on this price list (see tests); not a clinical measure.
SEMANTIC_THRESHOLD = 0.875
SEMANTIC_MARGIN = 0.03    # similarity-only results must also be close to the best one
MIN_SEMANTIC_LETTERS = 4  # while a word is still being typed, similarity says nothing

CURATED_BOOST = 1.0       # added to the score of the 12 curated services
MANUAL_NAMES = "team_manual"
NO_RESULT_MESSAGE = "لا توجد نتيجة قوية. جرّب اسمًا آخر أو اكتب الرمز كاملًا."

_prepare, _phrase = search_tool._prepare, search_tool._Phrase.of

_CONTRAST_WORDS = tuple(map(_phrase, (
    "contrast", "gadolinium", "חומר ניגוד", "ניגוד", "صبغة", "بالصبغة", "مادة تباين", "تباين",
    "مادة ظليلة", "ظليلة",
)))
_WITHOUT = tuple(map(_phrase, search_tool._NO_CONTRAST))
_WITH_NAME = tuple(map(_phrase, (
    "with contrast", "contrast material follow-through", "עם חומר ניגוד", "بمادة ظليلة", "مع مادة تباين",
    "بالصبغة", "مع صبغة",
)))
# Words that carry no service: they must not be required from a name.
_STOPWORDS = frozenset(w for text in (
    "of the a an for and or to in on with without non no material "
    "של את עם בלי ללא או "
    "على عن من في مع بدون بلا دون او و الى لل مادة "
    "فحص بدي بدنا بده"
).split() for w in search_tool.tokenize(text))


def contrast_of_query(query: Any) -> str | None:
    """``"with"``, ``"without"``, ``"both"`` or ``None``: what the typed text asks about contrast."""
    without = [s for p in _WITHOUT for s in p.spans(query.variants)]
    with_ = any(not search_tool._inside(span, without)
                for p in _CONTRAST_WORDS for span in p.spans(query.variants, typos=True))
    if without and with_:
        return "both"
    return "without" if without else "with" if with_ else None


def contrast_of_service(service: MohService) -> str | None:
    """What the official names say: ``"with"``, ``"without"``, or ``None`` when they do not say."""
    text = _prepare(" . ".join(service.name.values())[:search_tool.MAX_QUERY_LENGTH])
    if any(p.spans(text.variants) for p in _WITHOUT):
        return "without"
    return "with" if any(p.spans(text.variants) for p in _WITH_NAME) else None


def _content_words(query: Any, negated: set[int]) -> list[frozenset[str]]:
    skip = set(negated)
    for phrase in _WITHOUT + _CONTRAST_WORDS:
        for start, end in phrase.spans(query.variants, typos=True):
            skip.update(range(start, end))
    return [v for i, v in enumerate(query.variants) if i not in skip and query.words[i] not in _STOPWORDS]


def _fields(name: dict[str, str], code: str, source: str, score: float) -> dict[str, Any]:
    """The flat fields every result carries, next to the older nested ones."""
    return {"code": code, "name_ar": name["ar"], "name_en": name["en"], "name_he": name["he"],
            "name_ar_source": source, "score": round(float(score), 4)}


def _curated_code(catalog: Catalog, service_id: str) -> str:
    codes = search_tool.select_service(service_id, catalog)["codes"]
    return next((c["code"] for c in codes if c["authority"] == "MOH"), codes[0]["code"] if codes else "")


def _highlighted(service: MohService, words: list[frozenset[str]], lexical: bool) -> tuple[str, str, list]:
    """(language, name, pieces): the name in which most typed words are found."""
    best = None
    for lang in ("ar", "he", "en"):
        name = service.name[lang]
        pieces = search_tool._highlight({"matched_term": name}, tuple(words)) if lexical else [[name, False]]
        marked = sum(len(text) for text, on in pieces if on)
        if best is None or marked > best[0]:
            best = (marked, lang, name, pieces)
    return best[1], best[2], best[3]


def _candidate(service: MohService, score: float, words: list[frozenset[str]], lexical: bool) -> dict[str, Any]:
    lang, name, pieces = _highlighted(service, words, lexical)
    return {
        "service_id": service.service_id,
        "name": dict(service.name),
        "category": "",                      # the price list has no category
        "match_type": "words" if lexical else "semantic",
        "matched_field": "name",
        "matched_lang": lang,
        "matched_term": name,
        "matched_parts": pieces,
        "reason": ("the typed words are in the price-list entry" if lexical
                   else "similar meaning to a price-list entry"),
        "requires_doctor_selection": True,
        **_fields(dict(service.name), service.code, service.name_ar_source or MACHINE_TRANSLATED, score),
    }


def _excluded(service_id: str, name: dict[str, str], source: str, reason_code: str, reason: str,
              term: str) -> dict[str, Any]:
    # No code, like every excluded entry.
    return {"service_id": service_id, "name": dict(name), "category": "", "reason_code": reason_code,
            "reason": reason, "conflict_term": term, "name_ar_source": source}


def _ranked(index: MohIndex, query: str, words: list[frozenset[str]],
            add_similar: bool) -> list[tuple[int, float, bool]]:
    """(position, score, found by words) for every strong entry, best first."""
    lexical = index.lexical.lookup(words) if words else {}
    letters = sum(ch.isalpha() for ch in query)
    similar = index.similarities(query) if letters >= MIN_SEMANTIC_LETTERS else None
    scores: dict[int, tuple[float, bool]] = {}
    if similar is None:
        scores = {i: (0.5 * quality, True) for i, quality in lexical.items()}
    else:
        for i, quality in lexical.items():
            scores[i] = (float(similar[i]) + 0.05 * quality, True)
        if add_similar and not lexical:
            floor = max(SEMANTIC_THRESHOLD, float(similar.max()) - SEMANTIC_MARGIN)
            for i in (similar >= floor).nonzero()[0]:
                scores[int(i)] = (float(similar[i]), False)
    # Equal scores: the shorter, more general name first.
    return sorted(((i, s, lex) for i, (s, lex) in scores.items()),
                  key=lambda r: (-r[1], len(index.table.services[r[0]].name["en"]), r[0]))


def search(query: str, catalog: Catalog | None = None, index: MohIndex | None = None) -> dict[str, Any]:
    """Curated results first, then price-list candidates. Nothing is ever selected here."""
    catalog = catalog or default_catalog()
    base = search_tool.search_services(query, catalog)
    index = index if index is not None else default_index()
    prepared = _prepare(query)

    matches, candidates, excluded = list(base["matches"]), list(base["candidates"]), list(base["excluded"])
    for entry in matches + candidates:
        code = _curated_code(catalog, entry["service_id"])
        entry.update(_fields(entry["name"], code, MANUAL_NAMES, entry["score"] + CURATED_BOOST))
    for entry in excluded:
        entry["name_ar_source"] = MANUAL_NAMES

    intent = contrast_of_query(prepared)
    negated, negation = search_tool._negation_words(prepared)

    if index is not None:
        _add_price_list(query, prepared, catalog, index, intent, negated, negation, matches, candidates, excluded)

    matches = matches[:MAX_RESULTS]
    candidates = candidates[:MAX_RESULTS - len(matches)]
    conflicting = any(e.get("reason_code") for e in excluded)
    if conflicting or (intent in ("with", "both") and (matches or candidates)):
        status = "needs_review"
    elif matches:
        status = "found"
    else:
        status = "candidates" if candidates else "not_found"
    result = {"status": status, "matches": matches, "candidates": candidates, "excluded": excluded,
              "semantic": index.state if index is not None else "off"}
    if not (matches or candidates or excluded):
        result["message"] = NO_RESULT_MESSAGE
    return result


def _add_price_list(query: str, prepared: Any, catalog: Catalog, index: MohIndex, intent: str | None,
                    negated: set[int], negation: Any, matches: list, candidates: list, excluded: list) -> None:
    table = index.table
    curated_ids = {c["code"]: s.service_id for s in catalog.services for c in s.codes if c["authority"] == "MOH"}

    # A whole code typed by the doctor: that code only.
    wanted = query.strip().translate(search_tool._DIGITS).casefold()
    typed_code = next((s for s in table.services if s.code.casefold() == wanted), None)
    if typed_code is not None:
        if typed_code.code not in curated_ids:
            entry = _candidate(typed_code, 1.0, [], False)
            entry.pop("requires_doctor_selection")
            entry.update({"match_type": "code", "matched_field": "code", "matched_lang": None,
                          "matched_term": typed_code.code, "matched_parts": [[typed_code.code, True]],
                          "codes": [typed_code.code_entry()], "reason": f"code '{typed_code.code}' matched the text"})
            matches.append(entry)
        return
    if any(m.get("match_type") == "code" for m in matches):
        return
    words = _content_words(prepared, negated)
    if not words:
        return
    # The curated engine found the service and did not treat the text as negating it: its reading stands.
    if negation is not None and matches:
        return

    shown = {e["service_id"] for e in matches + candidates + excluded}
    cleaned = " ".join(prepared.words[i] for i, v in enumerate(prepared.variants) if v in words) or query
    ranked = _ranked(index, cleaned if (intent or negation) else query, words, not (matches or candidates))

    compatible, opposite = [], []
    for position, score, lexical in ranked:
        service = table.services[position]
        says = contrast_of_service(service) if intent else None
        clash = (intent == "with" and says == "without") or (intent == "without" and says == "with") \
            or (intent == "both" and says is not None)
        (opposite if clash else compatible).append((service, score, lexical))
    if intent:  # entries whose name says what was asked come first
        compatible.sort(key=lambda r: contrast_of_service(r[0]) != intent)

    if negation is not None:
        for service, _, _ in (compatible + opposite)[:MAX_EXCLUDED]:
            service_id = curated_ids.get(service.code, service.service_id)
            if service_id not in shown:
                excluded.append(_excluded(service_id, service.name, service.name_ar_source, "negated_statement",
                                          "The search text negates this service; the doctor must confirm.",
                                          negation.text))
        return

    # "without contrast" simply drops the "with" entries, unless they are all there is.
    if opposite and (intent != "without" or not (compatible or matches)):
        listed = 0
        for service, _, _ in opposite:
            service_id = curated_ids.get(service.code, service.service_id)
            if service_id in shown or listed >= MAX_EXCLUDED:
                continue
            excluded.append(_excluded(
                service_id, service.name, service.name_ar_source, "contrast_conflict",
                "The service name says the opposite about contrast; the doctor must confirm.", "contrast"))
            shown.add(service_id)
            listed += 1

    extra_curated, extra_moh = [], []
    for service, score, lexical in compatible:
        service_id = curated_ids.get(service.code)
        if service_id is None:
            if service.service_id not in shown:
                extra_moh.append(_candidate(service, score, words, lexical))
        elif service_id not in shown and search_tool._conflict(service_id, prepared) is None:
            # Found by the index only: shown under its manual names.
            chosen = search_tool.select_service(service_id, catalog)
            entry = _candidate(service, score, words, lexical)
            entry.update({"service_id": service_id, "name": chosen["name"], "category": chosen["category"],
                          **_fields(chosen["name"], service.code, MANUAL_NAMES, score + CURATED_BOOST)})
            entry["matched_parts"] = [[chosen["name"]["ar"], False]]
            entry["matched_term"], entry["matched_lang"] = chosen["name"]["ar"], "ar"
            extra_curated.append(entry)
    candidates.extend(extra_curated + extra_moh)
