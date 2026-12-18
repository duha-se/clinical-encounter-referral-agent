# Integration handoff: Services Guide ↔ core (P3 → P4)

**Update:** the schema draft in section 4 is superseded by `schemas/referral.schema.json` v1.2 and `services_guide/referral.py` now exists; see [NOTE_FOR_DUHA.md](NOTE_FOR_DUHA.md). The decisions and D1-D5 below still stand; D1-D5 are not implemented yet.

**Status (original):** the integration *decisions* below were confirmed with P4 (Duha).
The shared files are still unchanged:
* `core/`, `app.py`, `ui/`, `schemas/referral.schema.json`,
  `tests/fixtures.py` and `core/demo_modules.py` are P4's;
* `services_guide/referral.py` (the adapter) is created only after explicit
  coordination with P4.

The schema in section 4 is P3's draft of the agreed v1.1 principles. Its final
text belongs to P4.

## 1. Agreed decisions

| Topic | Decision |
|---|---|
| Flow | **Option A, three stages:** (1) `build_referral(note, transcript)` returns **suggestions only**; (2) the doctor selects a service and the orchestrator stores it as **pending**; (3) the orchestrator performs final **confirmation** and records the audit event |
| Audit | Events `referral_selected` and `referral_confirmed`. They record `encounter_id`, `statement_id`, `service_id`, `code`, `authority`, `decided_by`, `decided_at`. **Never** note or patient text |
| Schema v1.1 | `doctor_approved` → `selection_status` + `confirmation`; multiple referrals; code `authority` and `verification_status`; `needs_review` / `not_found`; `statement_id` only (no `statement_text`); `needs_form17`, `copay` and `handoff_type` optional and **not populated** until reliable sources are researched |
| Confirmation | Orchestrator only |
| Guardrails | Three checkpoints: before displaying suggestions, when the doctor selects, before final confirmation. P4 registers them in `app.py` |

## 2. What the Services Guide provides (ready)

| Stage | Services Guide function | Notes |
|---|---|---|
| 1. Suggestions | `referral_agent.suggest_referrals(note)` | per plan `doctor_statement`: `found` / `needs_review` / `not_found`; `statement_id` kept, no statement text |
| 2. Selection | `referral_agent.select_referral(note, statement_id, service_id)`, `referral_agent.select_manual(query, service_id)` | returns `selection_status: "selected_pending_confirmation"`, `confirmed: false`; codes read from the catalog |
| 3. Confirmation | none (orchestrator) | the Services Guide never confirms |
| Manual search | `referral_agent.manual_search(query)` | same catalog and engine |
| Guardrail checkpoint 1 | `guardrails.check_suggestions(note, suggestions)` | |
| Guardrail checkpoint 2 | `guardrails.check_selection(selection, note)` | `note` may be `None` for manual selections |
| Guardrail checkpoint 3 | `guardrails.check_before_confirmation(selection, note)` | re-checks the stored pending selection against the note and catalog *now* |

The guardrail functions return a sorted list of static reason codes (`[]` = no
objection). They never raise: bad input gives a reason (fail closed). They
contain no text or ids, so they can be wrapped directly:

```python
from core.orchestrator import Violation          # P4's code, shown for illustration
from services_guide.guardrails import check_selection

def g_services_guide_selection(ctx):              # checkpoint name and context are P4's to define
    return [Violation("services_guide", reason) for reason in check_selection(ctx.referral, ctx.note)]
```

Reason codes:

| Reason | Meaning |
|---|---|
| `not_referral_suggestions`, `not_a_selection`, `malformed_suggestions` | the object is not this module's output |
| `note_invalid`, `note_not_approved`, `note_required` | the note fails `note.schema.json`, is not approved, or was not passed |
| `encounter_mismatch`, `unknown_statement` | suggestions for another encounter or statement |
| `invalid_statement_id` | a `statement_id` that is not a real integer (`true`, `11.0`, `"11"`, `null` from the plan) |
| `code_in_not_found`, `code_in_needs_review` | a code where none is allowed |
| `code_not_in_catalog` | an invented, changed or relabelled code (e.g. MOH shown as CLALIT) |
| `suggestions_differ_from_catalog`, `selection_differs_from_catalog` | any other field inconsistent with what the supplied note and the trusted catalog give |
| `selection_not_allowed` | not suggested for that statement, or under `needs_review` |
| `selection_not_pending` | already marked confirmed, or carries a `confirmation` |
| `manual_selection_linked_to_statement`, `unknown_service`, `unknown_origin`, `check_failed` | other invalid selections |

**Scope of these checks.** They detect alterations that make the output
inconsistent with the supplied note and catalog. The catalog is always the
trusted, read-only one (the public functions take no `catalog` argument).
They do **not** guarantee authenticity, doctor identity, that the note is the
approved one, immutability, or integrity after validation. A forgery that
stays consistent passes, e.g. another valid suggestion for the same
statement, or a manual selection the doctor never made. See section 3a.

### Audit field mapping (pending selection → audit event)

| Audit field | Source |
|---|---|
| `encounter_id` | `selection["encounter_id"]` (plan) or the orchestrator's encounter (manual) |
| `statement_id` | `selection["statement_id"]` (`null` for manual search) |
| `service_id` | `selection["service"]["service_id"]` |
| `code`, `authority` | `selection["codes"][i]["code"]`, `["authority"]` (currently one MOH code) |
| `decided_by`, `decided_at` | orchestrator (never from this module) |

## 3. Remaining tasks for P4

1. Create `services_guide/referral.py` as a thin adapter (sketch below), only
   once the orchestrator can handle suggestions-only output.
2. Orchestrator: a selection step (stores the pending selection, audits
   `referral_selected`) and a confirmation step (writes `confirmation`, audits
   `referral_confirmed`). Update the state machine (`REFERRAL_READY` or new
   states) and `refer()`. It currently sets `doctor_approved` and audits
   `handoff_type` / `needs_form17`.
3. Publish `schemas/referral.schema.json` v1.1, and update
   `core/validate_schemas.py`, `tests/fixtures.py` and
   `core/demo_modules.py` (per `docs/TEAM_INTEGRATION.md`).
4. Define the checkpoint names and register the three Services Guide checks
   (`extra_guardrails=` in `app.py`).
5. `ui/referral_screen.py`: show suggestions (statement text read from the note
   by `statement_id`), `needs_review` items without a select button, manual
   search, and the doctor's selection. Add the `referral` i18n namespace.
6. Pre-existing, not urgent:
   * `tests/test_e2e.py:144` leaves a SQLite connection open, so
     `test_hostile_text_is_inert_everywhere` fails on Windows (`WinError 32`);
   * `data/audit.db` is tracked by git;
   * `.env.example` is missing.

## 3a. Security recommendations for P4 (D1–D5, documentation only)

These are **recommendations for the orchestrator**. They are not implemented
in the Services Guide, and the Services Guide does not depend on them. They
close gaps that the consistency checks cannot close on their own
(`SecurityLimitationTests` in `tests/test_services_guide.py` documents each
gap). They reduce risk; they do not make the system tamper-proof.

| # | Recommendation | Gap it addresses |
|---|---|---|
| D1 | Pass the orchestrator's **own stored approved note** to every check (never one from the UI or request). Optionally record a `sha256` fingerprint of the canonical note JSON at approval and verify it before each check. | an edited note passed with a matching selection |
| D2 | From the doctor's action, accept only `(statement_id, service_id)` or `(query, service_id)`, and call `select_referral` / `select_manual` **in the orchestrator**. Never accept a whole selection object from the client. | a swap to another valid suggestion or statement; a forged selection object |
| D3 | At `referral_selected`, store a `sha256` of the canonical pending selection; at confirmation, recompute and compare before `check_before_confirmation`. | changes to the pending selection while stored |
| D4 | Run the check on a **deep copy** and confirm or store that same copy, so nothing can change between check and use. | change after validation (time-of-check / time-of-use) |
| D5 | Record a manual selection as an explicit **doctor action** (`decided_by`, `decided_at`, origin `manual_search`), without storing the query text. | a manual selection the doctor never made |

Not recommended now: HMAC or signing inside the Services Guide (a key in the
same process adds little), and doctor authentication. Authentication belongs
to the application, and is out of scope for this module.

### Adapter sketch (NOT created)

```python
# services_guide/referral.py  (create only after coordination with P4)
from services_guide.referral_agent import suggest_referrals

def build_referral(note: dict, transcript: dict) -> dict:
    suggestions = suggest_referrals(note)            # transcript is not needed
    return {
        "schema_version": "1.1",
        "encounter_id": suggestions["encounter_id"],
        "suggestions": {"status": suggestions["status"], "items": [...]},  # mapped to the v1.1 item shape
        "referrals": [],                              # stage 1 never selects or confirms
    }
```

The exact mapping depends on the final v1.1 text. The draft below expects
`service {service_id, name, category}`, `suggested_codes`, and
`needs_review {service, reason_code}`.

## 4. Draft `referral.schema.json` v1.1 (agreed principles; final text by P4)

The draft was checked locally with `jsonschema`, against documents built from
the module's real outputs. It accepts:
* a pending plan selection;
* a manual selection;
* `needs_review` and `not_found` items;
* an empty plan;
* a confirmed referral.

It rejects:
* a confirmed referral without `confirmation`, or a pending one that has it;
* a `verified` code without a URL;
* a hospital code without an issuer, or an MOH code with one;
* a plan referral without `statement_id`, or a manual one with it;
* an unverified code with a date;
* `statement_text`;
* a referral without codes.

It is not part of the test suite because the shared schema is P4's file.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://rafiq.local/schemas/referral.schema.json",
  "title": "Referral (proposed v1.1)",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "encounter_id", "suggestions", "referrals"],
  "properties": {
    "schema_version": {"const": "1.1"},
    "encounter_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,64}(?![\\s\\S])"},
    "suggestions": {
      "type": "object",
      "additionalProperties": false,
      "required": ["status", "items"],
      "properties": {
        "status": {"enum": ["found", "needs_review", "not_found", "no_explicit_services"]},
        "items": {"type": "array", "maxItems": 200, "items": {"$ref": "#/$defs/suggestion_item"}}
      }
    },
    "referrals": {"type": "array", "maxItems": 20, "items": {"$ref": "#/$defs/referral"}}
  },
  "$defs": {
    "service_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,32}(?![\\s\\S])"},
    "names": {
      "type": "object",
      "additionalProperties": false,
      "required": ["ar", "he", "en"],
      "properties": {
        "ar": {"type": "string", "maxLength": 200, "pattern": "\\S"},
        "he": {"type": "string", "maxLength": 200, "pattern": "\\S"},
        "en": {"type": "string", "maxLength": 200, "pattern": "\\S"}
      }
    },
    "service": {
      "type": "object",
      "additionalProperties": false,
      "required": ["service_id", "name", "category"],
      "properties": {
        "service_id": {"$ref": "#/$defs/service_id"},
        "name": {"$ref": "#/$defs/names"},
        "category": {"enum": ["imaging", "lab", "specialist", "procedure"]}
      }
    },
    "code": {
      "type": "object",
      "additionalProperties": false,
      "required": ["authority", "code", "verification_status", "source_name", "source_url", "verified_on"],
      "properties": {
        "authority": {"enum": ["MOH", "CLALIT", "HOSPITAL"]},
        "issuer": {"type": "string", "maxLength": 200, "pattern": "\\S"},
        "code": {"type": "string", "pattern": "^[A-Za-z0-9._-]{1,32}(?![\\s\\S])"},
        "verification_status": {"enum": ["verified", "illustrative", "unverified"]},
        "source_name": {"type": "string", "maxLength": 300, "pattern": "\\S"},
        "source_url": {"type": ["string", "null"], "pattern": "^https://[^\\s]{1,500}(?![\\s\\S])"},
        "verified_on": {"type": ["string", "null"], "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}(?![\\s\\S])"}
      },
      "allOf": [
        {"if": {"properties": {"authority": {"const": "HOSPITAL"}}},
         "then": {"required": ["issuer"]}, "else": {"not": {"required": ["issuer"]}}},
        {"if": {"properties": {"verification_status": {"const": "verified"}}},
         "then": {"properties": {"source_url": {"type": "string"}, "verified_on": {"type": "string"}}},
         "else": {"properties": {"verified_on": {"type": "null"}}}}
      ]
    },
    "suggestion_item": {
      "type": "object",
      "additionalProperties": false,
      "required": ["statement_id", "status", "suggestions", "needs_review"],
      "properties": {
        "statement_id": {"type": "integer", "minimum": 0},
        "status": {"enum": ["found", "needs_review", "not_found"]},
        "suggestions": {
          "type": "array", "maxItems": 20,
          "items": {
            "type": "object",
            "additionalProperties": false,
            "required": ["service", "suggested_codes"],
            "properties": {
              "service": {"$ref": "#/$defs/service"},
              "suggested_codes": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"$ref": "#/$defs/code"}}
            }
          }
        },
        "needs_review": {
          "type": "array", "maxItems": 20,
          "items": {
            "type": "object",
            "additionalProperties": false,
            "required": ["service", "reason_code"],
            "properties": {
              "service": {"$ref": "#/$defs/service"},
              "reason_code": {"type": "string", "pattern": "^[a-z_]{1,64}(?![\\s\\S])"}
            }
          }
        }
      }
    },
    "referral": {
      "type": "object",
      "additionalProperties": false,
      "required": ["origin", "statement_id", "service", "codes", "selection_status"],
      "properties": {
        "origin": {"enum": ["plan", "manual_search"]},
        "statement_id": {"type": ["integer", "null"], "minimum": 0},
        "service": {"$ref": "#/$defs/service"},
        "codes": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"$ref": "#/$defs/code"}},
        "selection_status": {"enum": ["selected_pending_confirmation", "confirmed"]},
        "confirmation": {
          "type": "object",
          "additionalProperties": false,
          "required": ["decided_by", "decided_at"],
          "properties": {
            "decided_by": {"type": "string", "pattern": "^[A-Za-z0-9_.@-]{1,64}(?![\\s\\S])"},
            "decided_at": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]{1,6})?Z(?![\\s\\S])"}
          }
        },
        "needs_form17": {"type": "boolean"},
        "copay": {
          "type": "object", "additionalProperties": false, "required": ["amount", "currency", "exempt"],
          "properties": {"amount": {"type": ["number", "null"], "minimum": 0},
                         "currency": {"const": "ILS"}, "exempt": {"type": "boolean"}}
        },
        "handoff_type": {"enum": [1, 2, 3]},
        "booking_contact": {
          "type": "object", "additionalProperties": false, "minProperties": 1,
          "properties": {"phone": {"type": "string", "pattern": "^\\+?[0-9][0-9 \\-]{5,20}(?![\\s\\S])"},
                         "url": {"type": "string", "pattern": "^https://[^\\s]{1,500}(?![\\s\\S])"}}
        },
        "required_actions": {"type": "array", "minItems": 1, "maxItems": 10,
                             "items": {"type": "string", "maxLength": 300, "pattern": "\\S"}},
        "patient_instructions_ar": {"type": "string", "maxLength": 4000, "pattern": "\\S"}
      },
      "allOf": [
        {"if": {"properties": {"origin": {"const": "plan"}}},
         "then": {"properties": {"statement_id": {"type": "integer"}}},
         "else": {"properties": {"statement_id": {"type": "null"}}}},
        {"if": {"properties": {"selection_status": {"const": "confirmed"}}},
         "then": {"required": ["confirmation"]}, "else": {"not": {"required": ["confirmation"]}}},
        {"if": {"properties": {"handoff_type": {"const": 2}}, "required": ["handoff_type"]},
         "then": {"required": ["booking_contact"]}},
        {"if": {"properties": {"handoff_type": {"const": 3}}, "required": ["handoff_type"]},
         "then": {"required": ["required_actions"]}}
      ]
    }
  }
}
```

### Example: one pending selection from the plan

```json
{
  "schema_version": "1.1",
  "encounter_id": "enc_demo_01",
  "suggestions": {
    "status": "needs_review",
    "items": [
      {"statement_id": 10, "status": "needs_review",
       "suggestions": [{"service": {"service_id": "svc_ecg", "name": {"ar": "…", "he": "…", "en": "…"},
                                    "category": "procedure"},
                        "suggested_codes": [{"authority": "MOH", "code": "93000",
                                             "verification_status": "unverified",
                                             "source_name": "Ministry of Health Price List …",
                                             "source_url": null, "verified_on": null}]}],
       "needs_review": [{"service": {"service_id": "svc_echo_tte_adult", "name": {"…": "…"},
                                     "category": "imaging"}, "reason_code": "pediatric_echo"}]},
      {"statement_id": 11, "status": "not_found", "suggestions": [], "needs_review": []}
    ]
  },
  "referrals": [
    {"origin": "plan", "statement_id": 10,
     "service": {"service_id": "svc_ecg", "name": {"…": "…"}, "category": "procedure"},
     "codes": [{"authority": "MOH", "code": "93000", "verification_status": "unverified",
                "source_name": "Ministry of Health Price List …", "source_url": null, "verified_on": null}],
     "selection_status": "selected_pending_confirmation"}
  ]
}
```

After confirmation, the orchestrator (only) sets `"selection_status":
"confirmed"` and adds `"confirmation": {"decided_by": "…", "decided_at": "…"}`.
