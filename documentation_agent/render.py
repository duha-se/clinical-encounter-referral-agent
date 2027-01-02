"""Fixed wording for verified claims: reports and requests, never diagnoses."""

from .claims import AllergyReport, ClinicianOrder, KneePain
from .recognizers import AllergyDenial

_WORDING = {
    ("en", False): "Patient reports no allergies",
    ("en", True): "Patient reports no known allergies",
    ("he", False): "אין אלרגיות",
    ("he", True): "אין אלרגיות ידועות",
}


def allergy_statement(denial: AllergyDenial, language: str, statement_id: int) -> dict:
    return {
        "id": statement_id,
        "text": _WORDING[(language, denial.known)],
        "kind": "patient_statement",
        "source_ids": [denial.segment_id],
    }

# The drug names are the patient's own words, copied from the source segment.
_REPORT_TEXT = {
    "en": "Patient-reported medication allergy (not clinically verified): ",
    "he": "דיווח המטופל (לא אומת קלינית): אלרגיה לתרופה: ",
}


_REACTION_TEXT = {"en": "; reaction in the patient's own words: ", "he": "; התגובה במילות המטופל: "}


def report_statement(claim: AllergyReport, language: str, statement_id: int) -> dict:
    text = _REPORT_TEXT[language] + ", ".join(claim.allergens)
    if claim.reaction is not None:
        text += _REACTION_TEXT[language] + claim.reaction
    sources = [claim.segment_id]
    if claim.reaction_segment_id is not None:
        sources.append(claim.reaction_segment_id)
    return {"id": statement_id, "text": text, "kind": "patient_statement", "source_ids": sources}


_KNEE_PAIN_TEXT = {
    ("en", None): "Patient reports knee pain",
    ("en", "left"): "Patient reports left knee pain",
    ("en", "right"): "Patient reports right knee pain",
    ("he", None): "דיווח המטופל: כאב בברך",
    ("he", "left"): "דיווח המטופל: כאב בברך השמאלית",
    ("he", "right"): "דיווח המטופל: כאב בברך הימנית",
}
_DURATION_TEXT = {
    "en": {"two_days": " for two days", "two_weeks": " for two weeks", "month": " for one month"},
    "he": {"two_days": " מזה יומיים", "two_weeks": " מזה שבועיים", "month": " מזה חודש"},
}


def symptom_statement(claim: KneePain, language: str, statement_id: int) -> dict:
    duration = _DURATION_TEXT[language][claim.duration] if claim.duration is not None else ""
    return {
        "id": statement_id,
        "text": _KNEE_PAIN_TEXT[(language, claim.side)] + duration,
        "kind": "patient_statement",
        "source_ids": [claim.segment_id],
    }


_ORDER_TEXT = {
    "en": {
        "knee_mri": "Clinician requests an MRI of the knee",
        "knee_xray": "Clinician requests an X-ray of the knee",
    },
    "he": {
        "knee_mri": "הרופא מבקש בדיקת MRI של הברך",
        "knee_xray": "הרופא מבקש צילום רנטגן של הברך",
    },
}


def order_statement(claim: ClinicianOrder, language: str, statement_id: int) -> dict:
    return {
        "id": statement_id,
        "text": _ORDER_TEXT[language][claim.exam],
        "kind": "doctor_statement",
        "source_ids": [claim.segment_id],
    }
