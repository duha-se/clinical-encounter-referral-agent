"""First documentation slices. Local, deterministic, and for synthetic inputs only."""

import copy
import os
from typing import Any, Callable, Iterable

from core.validate_schemas import check_consistency, validate

from .claims import ClinicianOrder, ImagingExam, KneePain
from .recognizers import (
    AllergyDenial, is_clinician_allergy_assertion, is_foreign_clinician_allergy_assertion,
    is_potential_conflict,
    mentions_allergy, mentions_knee_pain,
    recognize_clinician_order, recognize_denial, recognize_knee_pain, withdrawn_exam,
)
from .render import allergy_statement, order_statement, symptom_statement
from .schema_version import note_schema_version
from .verify import verifies_order, verifies_symptom


class NoSupportedStatements(ValueError):
    """The transcript did not contain a supported claim."""


class UnverifiedCriticalFact(ValueError):
    """A possible allergy claim could not be verified."""


class ConflictingSafetyFacts(ValueError):
    """An allergy denial coexists with possible conflicting evidence."""


class UnverifiedSymptom(ValueError):
    """Potential knee pain could not be attributed or verified."""


class UnresolvedOrder(ValueError):
    """A supported imaging request conflicts with a withdrawal or denial."""


class UnverifiedProposal(ValueError):
    """The candidate source failed, or a candidate claim did not match its source."""


Candidate = AllergyDenial | KneePain | ClinicianOrder
_Proposer = Callable[[dict], Iterable[Any]]
_RECOGNIZE = {
    AllergyDenial: recognize_denial,
    KneePain: recognize_knee_pain,
    ClinicianOrder: recognize_clinician_order,
}


def _verified_orders(segments: list[dict], sources: dict[int, dict]) -> list[ClinicianOrder]:
    orders: list[ClinicianOrder] = []
    withdrawn: set[ImagingExam] = set()
    for segment in segments:
        speaker = segment.get("speaker")
        if segment["lang"] != "ar" or speaker == "patient":
            continue
        # A withdrawal by the doctor, or by an unknown or unlabeled speaker, is a hold
        # signal only: it is never trusted as a cancellation and never becomes an order.
        exam = withdrawn_exam(segment["text"])
        if exam is not None:
            withdrawn.add(exam)
        if speaker != "doctor":
            continue
        proposal = recognize_clinician_order(segment["text"], segment["id"])
        if proposal is not None:
            if not verifies_order(proposal, sources):
                raise UnresolvedOrder("imaging request needs review")
            orders.append(proposal)
    # Do not resolve competing statements by assuming a later one necessarily
    # supersedes the other. Either way, a clinician must resolve the conflict.
    if any(order.exam in withdrawn for order in orders):
        raise UnresolvedOrder("imaging request needs review")
    return orders


def _check_holds(segments: list[dict], sources: dict[int, dict]) -> None:
    """Transcript-level refusals. They never consult a proposer, so omitting
    contradictory evidence from a proposal cannot bypass them."""
    denials: list[AllergyDenial] = []
    unverified = False
    potential_conflict = False
    clinician_assertion = False

    for segment in segments:
        speaker = segment.get("speaker")
        if speaker == "doctor":
            # A doctor's statement is never patient evidence, but it can contradict
            # a denial, and on its own it is an allergy fact nobody has verified.
            text, lang = segment["text"], segment["lang"]
            clinician_assertion |= (
                is_clinician_allergy_assertion(text) if lang == "ar"
                else is_foreign_clinician_allergy_assertion(text, lang)
            )
            continue
        if not mentions_allergy(segment["text"]):
            continue
        supported_speaker = speaker == "patient"
        denial = (
            recognize_denial(segment["text"], segment["id"])
            if supported_speaker and segment["lang"] == "ar"
            else None
        )
        if denial is not None:
            denials.append(denial)
        else:
            unverified = True
            potential_conflict |= supported_speaker and is_potential_conflict(segment["text"])

    if denials and (potential_conflict or clinician_assertion):
        raise ConflictingSafetyFacts("conflicting allergy statements")
    if unverified or clinician_assertion:
        raise UnverifiedCriticalFact("allergy information needs review")
    symptoms: list[KneePain] = []
    for segment in segments:
        if segment.get("speaker") == "doctor" or not mentions_knee_pain(segment["text"]):
            continue
        claim = recognize_knee_pain(segment["text"], segment["id"])
        if claim is None or not verifies_symptom(claim, sources):
            raise UnverifiedSymptom("knee pain information needs review")
        symptoms.append(claim)
    if len({claim.duration for claim in symptoms if claim.duration is not None}) > 1:
        raise UnverifiedSymptom("knee pain duration needs review")
    # Left in one segment and right in another: never pick one. Unsided reports
    # stay unsided statements of their own and do not count as a conflict.
    if len({claim.side for claim in symptoms if claim.side is not None}) > 1:
        raise UnverifiedSymptom("knee pain side needs review")
    _verified_orders(segments, sources)


def _propose(transcript: dict) -> list[Candidate]:
    """The shipped deterministic candidate source: the local recognizers."""
    candidates: list[Candidate] = []
    for segment in transcript["segments"]:
        speaker, text, sid = segment.get("speaker"), segment["text"], segment["id"]
        arabic = segment["lang"] == "ar"
        found = (
            recognize_denial(text, sid) if speaker == "patient" and arabic else None,
            recognize_knee_pain(text, sid) if speaker != "doctor" else None,
            recognize_clinician_order(text, sid) if speaker == "doctor" and arabic else None,
        )
        candidates.extend(claim for claim in found if claim is not None)
    return candidates


def _verifies_denial(claim: AllergyDenial, sources: dict[int, dict]) -> bool:
    segment = sources.get(claim.segment_id)
    if (
        segment is None
        or segment["id"] != claim.segment_id
        or segment.get("speaker") != "patient"
        or segment["lang"] != "ar"
    ):
        return False
    return recognize_denial(segment["text"], segment["id"]) == claim


def _verified(candidate: Any, sources: dict[int, dict]) -> Candidate | None:
    """Return the claim re-derived from its source, or None. Only exact claim types
    are accepted, and what is rendered is the re-derived claim, never the candidate."""
    kind = type(candidate)
    if kind not in _RECOGNIZE or type(candidate.segment_id) is not int:
        return None
    if kind is KneePain:
        ok = verifies_symptom(candidate, sources)
    elif kind is ClinicianOrder:
        ok = verifies_order(candidate, sources)
    else:
        ok = _verifies_denial(candidate, sources)
    if not ok:
        return None
    segment = sources[candidate.segment_id]
    return _RECOGNIZE[kind](segment["text"], segment["id"])


def draft_note(transcript: dict) -> dict:
    """Return a new unapproved note, or fail closed without exposing input text."""
    return _draft(transcript, _propose)


def _draft(transcript: dict, propose: _Proposer) -> dict:
    """The one drafting path: holds, then candidates, then verification, then fixed wording."""
    language = os.environ.get("RAFIQ_NOTE_LANGUAGE", "en")
    if language not in {"en", "he"}:
        raise ValueError("unsupported note language")
    schema_version = note_schema_version()  # fails closed on an unknown contract
    if validate("transcript", transcript):
        raise ValueError("invalid transcript")

    segments = transcript["segments"]
    sources = {segment["id"]: segment for segment in segments}
    _check_holds(segments, sources)

    try:
        candidates = list(propose(copy.deepcopy(transcript)))
    except Exception:  # the message may hold source text: never chain or expose it
        raise UnverifiedProposal("candidate proposal failed") from None
    claims: list[Candidate] = []
    for candidate in candidates:
        try:
            claim = _verified(candidate, sources)
        except Exception:
            claim = None
        if claim is None:
            raise UnverifiedProposal("candidate claim could not be verified")
        claims.append(claim)
    if len(set(claims)) != len(claims):
        raise UnverifiedProposal("candidate claim could not be verified")
    if not claims:
        raise NoSupportedStatements("no supported statements")

    position = {segment["id"]: index for index, segment in enumerate(segments)}
    claims.sort(key=lambda claim: position[claim.segment_id])
    symptoms = [claim for claim in claims if type(claim) is KneePain]
    denials = [claim for claim in claims if type(claim) is AllergyDenial]
    orders = [claim for claim in claims if type(claim) is ClinicianOrder]

    sections = []
    if symptoms:
        sections.append({"name": "chief_complaint", "statements": [
            symptom_statement(claim, language, i) for i, claim in enumerate(symptoms, 1)
        ]})
    if denials:
        sections.append({"name": "history", "statements": [
            allergy_statement(denial, language, i)
            for i, denial in enumerate(denials, len(symptoms) + 1)
        ]})

    if orders:
        sections.append({"name": "plan", "statements": [
            order_statement(order, language, i)
            for i, order in enumerate(orders, len(symptoms) + len(denials) + 1)
        ]})

    note = {
        "schema_version": schema_version,
        "encounter_id": transcript["encounter_id"],
        "language": language,
        "status": "draft",
        "sections": sections,
    }
    if check_consistency(transcript, note=note):
        raise ValueError("draft exceeds or violates note contract")
    return note
