"""Price-list candidates for the plan of an approved note.

``referral_agent.suggest_referrals`` keeps its exact matching of the 12 curated
services and adds, per plan statement, what this module finds in the whole price
list. Everything here is a **candidate** for the doctor to choose; a code always
comes from the loaded list.

A statement is cut into requests ("ECG, chest X-ray and CBC"), the doctor's
words are translated into the list's words (``synonyms.json``), and entries are
ranked by similarity, matched words and how much of their name was asked for.
Weights and switches are in ``plan_search_config.json``.

Safety: a negated request gives nothing; contrast conflicts are hidden or go to
review, as in manual search. The word lists are team-made, not clinically
validated.
"""
from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services_guide import rag_search, search_tool
from services_guide.moh_index import MohIndex
from services_guide.search_tool import Catalog

_HERE = Path(__file__).resolve().parent
_phrase, _prepare, _tokens = search_tool._Phrase.of, search_tool._prepare, search_tool.tokenize

_CLAUSE_RE = re.compile(r"[,;:!?\n،؛+]|\.(?=\s|$)")
_AND = frozenset(_tokens("and plus also و كمان وكمان וגם ו"))
_AND_PREFIX = ("و", "ו")
_EXCLUDING_RE = re.compile(r"\bexcluding\b|\bexcept\b", re.IGNORECASE)
_MAX_SCORE = 0.79      # a candidate never outranks an exact curated match (0.8 and 1.0)
# The fixed opening of the documentation agent's order statements (documentation_agent/render.py): it says who asks,
# not what for, and no list entry holds its words.
_NOTE_OPENING_RE = re.compile(r"^\s*(?:clinician requests|הרופא מבקש)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Config:
    values: dict[str, Any]
    synonyms: tuple[tuple[Any, tuple[str, ...]], ...]   # (lay phrase, list words), longest first

    def __getitem__(self, key: str) -> Any:
        return self.values[key]


@functools.lru_cache(maxsize=1)
def load_config() -> Config:
    values = json.loads((_HERE / "plan_search_config.json").read_text(encoding="utf-8"))
    entries = json.loads((_HERE / "synonyms.json").read_text(encoding="utf-8"))["entries"]
    synonyms = [(_phrase(term), _tokens(entry["to"])) for entry in entries for term in entry["from"]]
    synonyms.sort(key=lambda pair: (-len(pair[0].variants), -len(pair[0].text)))
    return Config(values, tuple(synonyms))


def _has(query: Any, phrases: list[str]) -> list[tuple[int, int]]:
    return [span for text in phrases for span in _phrase(text).spans(query.variants)]


def _without(text_tokens: list[str], spans: list[tuple[int, int]]) -> list[str]:
    drop = {i for a, b in spans for i in range(a, b)}
    return [t for i, t in enumerate(text_tokens) if i not in drop]


# --------------------------------------------------------------------------
# Requests of one statement
# --------------------------------------------------------------------------
def _starts_request(token: str, config: Config) -> bool:
    """``token`` begins with "and" glued on ("وفحص", "ורופא") before a word that opens a request."""
    if not token.startswith(_AND_PREFIX) or len(token) < 4:
        return False
    rest = token[1:]
    openers = {min(p.variants[0], key=len) for p, _ in config.synonyms if p.variants}
    openers |= set(_tokens("فحص تحليل صورة تخطيط بدنا בדיקת בדיקה צילום רופא"))
    return bool(search_tool._variants(rest) & openers)


def requests_of(text: str, config: Config) -> list[list[str]]:
    """The statement as token lists, one per requested service."""
    if not config["split_phrases"]:
        return [list(_tokens(text))]
    parts: list[list[str]] = []
    for clause in _CLAUSE_RE.split(text):
        part: list[str] = []
        for token in _tokens(clause):
            if token in _AND or _starts_request(token, config):
                if part:
                    parts.append(part)
                part = [] if token in _AND else [token[1:]]
            else:
                part.append(token)
        if part:
            parts.append(part)
    # A piece that only says something about another one ("without contrast", "not needed") stays with it.
    merged: list[list[str]] = []
    for part in parts:
        query = _prepare(" ".join(part))
        rest = _without(part, _has(query, config["negation_phrases"]) + _has(query, config["urgency_phrases"]))
        words = rag_search._content_words(_prepare(" ".join(rest)), set()) if rest else []
        if merged and not [w for w in words if not w & _filler(config)]:
            merged[-1] = merged[-1] + part
        else:
            merged.append(part)
    return merged


@functools.lru_cache(maxsize=4)
def _words_set(text: str) -> frozenset[str]:
    return frozenset(_tokens(text))


def _filler(config: Config) -> frozenset[str]:
    return _words_set(config["filler_words"])


def _translate(tokens: list[str], config: Config) -> tuple[list[str], list[str]]:
    """(tokens with lay phrases replaced by the list's words, the lay phrases used)."""
    query = _prepare(" ".join(tokens))
    used: list[str] = []
    replaced: dict[int, tuple[int, tuple[str, ...]]] = {}
    taken: set[int] = set()
    for phrase, target in config.synonyms:
        for start, end in phrase.spans(query.variants):
            if not taken & set(range(start, end)):
                taken |= set(range(start, end))
                replaced[start] = (end, target)
                if target:
                    used.append(phrase.text)
    out: list[str] = []
    position = 0
    while position < len(query.words):
        if position in replaced:
            end, target = replaced[position]
            out.extend(target)
            position = end
        else:
            out.append(query.words[position])
            position += 1
    return list(dict.fromkeys(out)), used


# --------------------------------------------------------------------------
# Candidates of one request
# --------------------------------------------------------------------------
def _main_name(name: str) -> str:
    """The part of the official name that says what the service is, not what it leaves out."""
    return _EXCLUDING_RE.split(name)[0]


def _only_excluded(service: Any, words: list[frozenset[str]]) -> bool:
    """A typed word is found only in the "excluding ..." part of the English name."""
    name = service.name["en"]
    cut = name[len(_main_name(name)):]
    if not cut:
        return False
    kept, gone = set(_tokens(_main_name(name))), set(_tokens(cut))
    return any(w & gone and not w & kept for w in words)


def _rank(index: MohIndex, tokens: list[str], config: Config, curated: set[str]):
    """[(score, position, matched words, found by words)] for one request, best first, and its contrast intent."""
    raw = " ".join(tokens)
    translated, used = _translate(tokens, config) if config["synonyms"] else (tokens, [])
    query = _prepare(" ".join(translated))
    filler = _filler(config)
    words = [w for w in rag_search._content_words(query, set()) if not w & filler and max(map(len, w)) > 1]
    if not words:
        return [], False
    shown = [max(w, key=len) for w in words]
    lexical = index.lexical.lookup(words)
    similar = index.similarities(" ".join(shown) if used else raw)
    if similar is None and not lexical:
        return [], False
    floor, span, weights = config["similarity_floor"], config["similarity_span"], config["weights"]

    def similarity(i: int) -> float:
        return 0.0 if similar is None else min(max((float(similar[i]) - floor) / span, 0.0), 1.0)

    if lexical:
        positions, by_words = list(lexical), True
    elif config["semantic_only"] and similar is not None and sum(c.isalpha() for c in raw) >= 4:
        limit = max(rag_search.SEMANTIC_THRESHOLD, float(similar.max()) - rag_search.SEMANTIC_MARGIN)
        positions, by_words = [int(i) for i in (similar >= limit).nonzero()[0]], False
    else:
        return [], False

    ranked = []
    for i in positions:
        service = index.table.services[i]
        name = service.name["en"].lower()
        if any(bad in name for bad in config["never_suggest"]) or _only_excluded(service, words):
            continue
        if config["rerank"]:
            name_tokens = [t for t in _tokens(_main_name(service.name["en"])) if t not in filler]
            asked = sum(bool(search_tool._variants(t) & frozenset().union(*words)) for t in name_tokens)
            score = (weights["similarity"] * similarity(i) + weights["words"] * lexical.get(i, 0.0)
                     + weights["name"] * (asked / len(name_tokens) if name_tokens else 0.0))
        else:
            score = float(similar[i]) if similar is not None else 0.5 * lexical[i]
        if service.code in curated:
            score += weights["curated_boost"]
        matched = used + [w for w in shown if i in lexical] if by_words else []
        ranked.append((min(score, _MAX_SCORE), i, list(dict.fromkeys(matched)), by_words))
    ranked.sort(key=lambda r: (-r[0], len(index.table.services[r[1]].name["en"]), r[1]))
    if ranked and config["relative_cutoff"]:
        ranked = [r for r in ranked if r[0] >= ranked[0][0] - config["relative_delta"]]
    return ranked, True


def _negated(tokens: list[str], config: Config) -> str | None:
    query = _prepare(" ".join(tokens))
    rest = _without(list(query.words), _has(query, config["urgency_phrases"]))
    query = _prepare(" ".join(rest))
    for text in config["negation_phrases"]:
        if _phrase(text).spans(query.variants, typos=True):
            return text
    _, phrase = search_tool._negation_words(query)
    return phrase.text if phrase else None


def _covered(tokens: list[str], terms: tuple[str, ...], config: Config) -> bool:
    """An exact curated match accounts for every word of this request: look-alikes would only be noise."""
    def words(parts: list[str]) -> list[frozenset[str]]:
        translated = _translate(parts, config)[0] if config["synonyms"] else parts
        return [w for w in rag_search._content_words(_prepare(" ".join(translated)), set())
                if not w & _filler(config) and max(map(len, w)) > 1]

    asked = words(tokens)
    return any(asked and all(w & frozenset().union(*words(list(_tokens(term)))) for w in asked)
               for term in terms if words(list(_tokens(term))))


def candidates_for(text: str, catalog: Catalog, index: MohIndex, skip: frozenset[str] = frozenset(),
                   matched_terms: tuple[str, ...] = ()) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(candidates, review entries) for one plan statement.

    ``skip``: service ids already matched or already under review for this statement.
    ``matched_terms``: the curated names and keywords that matched it exactly.
    """
    config = load_config()
    text = _NOTE_OPENING_RE.sub("", text[:search_tool.MAX_QUERY_LENGTH])
    curated = {c["code"]: s.service_id for s in catalog.services for c in s.codes if c["authority"] == "MOH"}
    per_request: list[list[dict[str, Any]]] = []
    review: dict[str, dict[str, Any]] = {}

    for tokens in requests_of(text, config):
        query = _prepare(" ".join(tokens))
        if _has(query, config["not_requests"]) or _negated(tokens, config) or _covered(tokens, matched_terms, config):
            continue
        ranked, _ = _rank(index, tokens, config, set(curated))
        intent = rag_search.contrast_of_query(query)
        offered, opposite = [], []
        for score, position, matched, by_words in ranked:
            service = index.table.services[position]
            says = rag_search.contrast_of_service(service) if intent else None
            clash = (intent == "with" and says == "without") or (intent == "without" and says == "with") \
                or (intent == "both" and says is not None)
            service_id = curated.get(service.code, service.service_id)
            if clash:
                opposite.append((service_id, service))
                continue
            if service_id in skip:
                continue
            if service.code in curated and search_tool._conflict(service_id, query) is not None:
                continue
            offered.append(_candidate(catalog, service_id, service, score, matched, by_words))
        if intent:
            offered.sort(key=lambda c: rag_search.contrast_of_service(index.table.get(c["code"])) != intent)
        if opposite and (intent != "without" or not offered):
            for service_id, service in opposite[:rag_search.MAX_EXCLUDED]:
                if service_id not in skip:
                    review.setdefault(service_id, rag_search._excluded(
                        service_id, service.name, service.name_ar_source, "contrast_conflict",
                        "The service name says the opposite about contrast; the doctor must confirm.", "contrast"))
        per_request.append(offered)

    # At most max_candidates per statement, the best of every request first.
    chosen: dict[str, dict[str, Any]] = {}
    for depth in range(config["max_candidates"]):
        for offered in per_request:
            if depth < len(offered) and len(chosen) < config["max_candidates"]:
                chosen.setdefault(offered[depth]["service_id"], offered[depth])
    return list(chosen.values()), list(review.values())


def _candidate(catalog: Catalog, service_id: str, service: Any, score: float, matched: list[str],
               by_words: bool) -> dict[str, Any]:
    if service_id.startswith("moh_"):
        name, category, source = dict(service.name), "", service.name_ar_source
        codes = [service.code_entry()]
    else:
        entry = search_tool.select_service(service_id, catalog)
        name, category, source = entry["name"], entry["category"], rag_search.MANUAL_NAMES
        codes = entry["codes"]
    reason = ("matched words: " + ", ".join(matched)) if by_words else "similar meaning (no shared words)"
    return {"service_id": service_id, "name": name, "category": category, "suggested_codes": codes,
            "score": round(score, 4), "matched_term": ", ".join(matched), "matched_lang": None,
            "reason": reason, "candidate": True, "code": service.code, "name_ar": name["ar"],
            "name_en": name["en"], "name_he": name["he"], "name_ar_source": source}
