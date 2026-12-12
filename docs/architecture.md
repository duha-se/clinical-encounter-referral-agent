# Architecture

## 1. Principle: models propose, code decides

The transcriber, note drafter and referral service are **untrusted callables**. Their output is deep-copied,
validated against a JSON Schema and checked by deterministic guardrails before it can change an encounter.
Approval is written only by `Orchestrator.decide_note`, and only for a verified signed-in doctor; no module can approve its own output.

```mermaid
flowchart LR
    A[Audio file] --> T[Transcriber]
    T --> O{{Orchestrator<br/>schema + guardrails}}
    O --> D[Note drafter]
    D --> O
    O --> R[Referral service]
    R --> O
    DR[Doctor in UI] -- sign in --> AU[Doctor registry<br/>scrypt + signed principal]
    AU -- principal --> DR
    DR -- correct / approve / reject --> O
    O -- verify principal --> AU
    O --> L[(Audit log<br/>hash-chained SQLite)]
    O --> U[Streamlit UI<br/>ar / en / he, RTL]
```

## 2. Encounter state machine

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> TRANSCRIBED: start
    TRANSCRIBED --> NOTE_DRAFTED: draft_note
    NOTE_DRAFTED --> NOTE_APPROVED: decide_note(approved)
    NOTE_DRAFTED --> NOTE_REJECTED: decide_note(rejected)
    NOTE_REJECTED --> NOTE_DRAFTED: draft_note
    NOTE_DRAFTED --> TRANSCRIBED: correct_segment (draft discarded)
    NOTE_REJECTED --> TRANSCRIBED: correct_segment (draft discarded)
    NOTE_APPROVED --> REFERRAL_READY: refer
    NOTE_APPROVED --> COMPLETED: complete_without_referral
```

* A blocked or failed step changes **nothing** and returns `StepResult(ok=False, reasons=...)`.
* Reasons are static codes (never patient text); `ui.layout.explain_reasons` localizes them.
* An approved note is frozen: corrections are rejected afterwards.
* `correct_segment`, `decide_note` and `complete_without_referral` need a verified `Principal`; otherwise the step is
  rejected with `unauthenticated`. Start, draft and refer are system steps and need no principal.

## 3. Guardrails

`schema_consistency` always runs first and cannot be removed. Others run only if it passes.

| Guardrail | Checkpoint | Rule |
|---|---|---|
| `schema_consistency` | all | Documents match their schema; unique ids; `end >= start`; note `source_ids` exist in the transcript; one `encounter_id` everywhere; required documents present |
| `draft_is_unapproved` | after draft | A drafted note must be a plain draft (no status or approval set by a module) |
| `speaker_attribution` | any note | A `patient_statement` may not cite only doctor segments, nor a `doctor_statement` only patient segments |
| `low_confidence_uncorrected` | before approval | Block approval while a cited segment has `confidence < 0.6` and `corrected = false`. Segments without a confidence value are not flagged |
| `referral_requires_approved_note` | before referral | The note must be approved with an approval record. `doctor_approved` in the referral is set by code, the module's value is discarded |

## 4. Contracts

Schemas in `schemas/` are strict (`additionalProperties: false`). Patterns end with `(?![\s\S])` rather than `$`
so a trailing newline never matches. `validate_schemas.py` adds rules a schema cannot express and never echoes
input values in its messages.

| File | Owner | Key fields |
|---|---|---|
| `transcript.schema.json` | Person 1 | `segments[]`: `id`, `start`, `end`, `text`, `lang`, `corrected`, optional `speaker`, `confidence` |
| `note.schema.json` | Person 2 | `language` (`he`/`en`), `status`, optional `approval{decided_by, decided_at}`, `sections[].statements[]` with `kind` and `source_ids` |
| `referral.schema.json` | Person 3 | `service`, `needs_form17`, `copay`, `handoff_type` 1/2/3 (2 needs `booking_contact`, 3 needs `required_actions`), `patient_instructions_ar` |

## 5. Audit log

SQLite table `audit_events`, one global hash chain: `entry_hash = SHA-256(prev_hash, ts, encounter_id, stage,
event_type, actor, details, source_ids)`. Triggers reject `UPDATE` and `DELETE`; `verify_chain()` detects edits,
removals and reordering even if a trigger is bypassed. Writers use `BEGIN IMMEDIATE`, all statements are
parameterized, and `details` holds ids, counts, codes and hashes only.

Events: `transcript_created`, `segment_corrected`, `note_invalidated`, `note_drafted`, `note_approved`,
`note_rejected`, `referral_created`, `completed_without_referral`, `guardrail_blocked`, `step_rejected`,
`module_failed`. **Every step produces at least one event, and a step whose audit write fails does not happen.**

## 6. Authentication and sessions

* `core/auth.py`: passwords are stored as salted **scrypt** hashes (accounts file `data/doctors.json`, owner-only
  permissions, written atomically). Passwords are 10 to 256 characters. Manage accounts with `python3 -m core.auth`.
* A successful login returns a `Principal` (doctor id, expiry, HMAC token). The orchestrator accepts only principals its
  verifier approves, so approval cannot be done with a plain string, a forged or expired token, a token from another
  server secret, or a revoked doctor. Tokens last 8 hours.
* Login failures are identical for unknown id and wrong password, and unknown ids still cost a hash. After 5 failures a
  doctor is locked out for 5 minutes (unknown ids share one bucket, so random ids cannot grow memory).
* `ui/login.py`: nothing patient-related renders before sign-in. Sessions expire after 30 idle minutes; sign-out and
  expiry remove the encounter from the session. Sign-in, failures, lockouts, sign-out and expiry are audited under the
  pseudo encounter `_auth`. Failed attempts log only a hash of the id. A sign-in whose audit record cannot be written is refused.

## 7. Module timeouts

Each module call runs in a daemon worker thread and the orchestrator waits at most `module_timeout_seconds` (default 30).
On timeout the call is abandoned (Python cannot kill a thread), not retried, and logged as `module_failed` with error
`ModuleTimeout`. An abandoned call keeps its slot until it really returns; with `max_inflight_calls` (default 16) slots
taken, further calls fail immediately with `ModuleBusy` instead of piling up threads.

## 8. Languages and RTL

`i18n/loader.py` loads `ar`/`en`/`he` catalogs by whitelisted code, validates them strictly, falls back to English
and then to the key, and escapes parameters for Markdown. `ui/layout.py` injects direction CSS from a whitelist
(`rtl`/`ltr`); paragraphs use `unicode-bidi: plaintext` so mixed Arabic/Hebrew/English lines render correctly, and
code and tables stay left-to-right.

## 9. Security notes

* Audio references must resolve (after symlinks) to an existing file with an allowed extension inside `RAFIQ_AUDIO_ROOT`.
* Session values (`lang`, `page`, `encounter`, `auth`) and URL parameters are re-sanitized on every run; the referral
  page cannot be opened before approval.
* No secrets in code. Configuration comes from environment variables (`.env.example`).
* Module exceptions are contained; only the exception type is logged.

## 10. Testing

* **Unit:** schemas, audit log, auth (hashing, throttling, tokens, accounts file, CLI), login sessions, i18n, layout, wiring.
* **Integration:** every orchestrator step with mock modules, including malformed output, retries, timeouts and the busy cap, forged or expired principals, mutation of inputs and outputs, and fail-closed auditing.
* **End to end:** full flows, block-then-recover, outage-then-retry, hostile text, parallel encounters, tamper detection.
* **Randomized:** seeded operation sequences with injected module faults; after every step the safety invariants must hold and every step must be audited. A second test checks the fuzzer reaches every state.
* **UI smoke:** `tests/test_app_smoke.py` drives `app.py` through sign-in, language switching, navigation and sign-out (skipped when Streamlit is not installed).
* The safety rules were mutation-checked once by deliberately breaking each (approval guardrail, stale-note discard, approval flag, low-confidence block, audit ordering, principal verification, token check, throttling, login audit, idle expiry, timeout); the suite failed every time.

## 11. Known limitations

* **Serve over HTTPS.** The app itself does not provide TLS.
* No multi-factor sign-in and no self-service password reset (use the CLI). Lockout state lives in memory: it resets on
  restart, and someone who knows a doctor id can lock that doctor out for 5 minutes.
* Sign-out discards the session copy; an already issued token is only invalidated by expiry or `registry.revoke()` (until restart).
* A hung module cannot be killed, only abandoned; the busy cap bounds the damage but a restart is needed to reclaim threads.
* Deleting the *last* audit rows cannot be detected without an external anchor of the latest hash.
* `Encounter` objects live in the Streamlit session; persistence is not implemented.
* The sidebar is not mirrored in RTL; only text direction changes.
* Confidence-based blocking needs the ASR to provide `confidence`.
