# Doctor & Patient Companion (`rafiq`)

Assists a doctor during a clinical encounter: transcribes the visit (Arabic, English, Hebrew),
drafts an attributed medical note, and turns an approved note into a referral with coverage
steps. **The doctor always decides.** Modules propose; the orchestrator's code enforces the rules.

Design details: [`docs/architecture.md`](docs/architecture.md). **Teammates start here: [`docs/TEAM_INTEGRATION.md`](docs/TEAM_INTEGRATION.md).** Demo walkthrough: [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md). Measured results: [`docs/evaluation.md`](docs/evaluation.md).

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 -m pytest                          # all tests (Streamlit tests run if streamlit is installed)
RAFIQ_DEMO=1 streamlit run app.py          # synthetic modules; opens on a step-by-step demo visit
python3 scripts/evaluate_e2e.py --runs 100 --write   # fault-injection report into docs/evaluation.md
```

Environment variables are listed in `.env.example`. Use synthetic data only; never real patient data.
There are no accounts or sign-in. The sidebar has a **Doctor ID** field; what you type is saved as `decided_by` in the audit log (a label, not a login).

## Who plugs in what

| Owner | Entry point (exact name) | Also provides |
|---|---|---|
| Person 1 | `transcription/transcribe.py` → `transcribe(encounter_id, audio_path) -> dict` | `ui/review_screen.py` → `render(ctx)` |
| Person 2 | `documentation_agent/draft_note.py` → `draft_note(transcript) -> dict` | `ui/note_screen.py` → `render(ctx)` |
| Person 3 | `services_guide/referral.py` → `build_referral(note, transcript) -> dict` | `ui/referral_screen.py` → `render(ctx)` |
| Person 4 | `core/` (orchestrator, validation, audit, wiring), `app.py` | `ui/layout.py`, `ui/audit_screen.py`, `i18n/loader.py` |

Rules for everyone:

1. **Outputs must match the schema** in `schemas/` (unknown fields are rejected). Return a new dict; never keep a reference.
2. **Never put patient text in logs or exceptions.** The orchestrator logs only exception *types*.
3. **Be fast or raise.** Every module call has a timeout (30 s by default) and is abandoned when it expires, without a retry.
   Raise `core.orchestrator.TransientModuleError` for failures that are worth one retry (rate limits, brief outages).
4. **Screens** receive `ctx` (`ScreenContext`). Keep the encounter with `ctx.set_encounter(...)`.
   A visit starts with the patient's consent: `ctx.orchestrator.start(eid, audio, consent=True, recorded_by=ctx.doctor_id)` (the screen must show a consent checkbox, text key `consent.label`).
   Decisions take the doctor's label: `decide_note(enc, "approved", ctx.doctor_id)`, likewise `correct_segment`, `edit_statement`,
   `review_suggestion(enc, statement_id, "accepted"|"rejected", ctx.doctor_id)` and `complete_without_referral`.
   The doctor must accept or reject **every suggestion** before a note can be approved. Show failures with `ui.layout.blocked_message(ctx.tr, result.reasons)`.
5. **Translations:** add every new key to `ar.json`, `en.json` **and** `he.json` under your own namespace
   (`review`, `note`, `referral`). `tests/test_i18n.py` fails if the three files drift.
6. **Guardrails** for your module: a function `(GuardrailContext) -> list[Violation]`, registered with
   `extra_guardrails=` in `app.py`. A guardrail that raises counts as a block.

## Layout

```
app.py            Streamlit entry point          core/        orchestrator, schema validation, audit log, wiring
schemas/          JSON Schemas (the contracts)   ui/          layout, RTL, navigation, screens
i18n/             loader + ar/en/he catalogs     tests/       unit, integration, E2E, randomized, UI smoke
docs/             architecture
```

## Before any real use

- **There is no authentication.** Add sign-in, and serve the app over HTTPS, before it touches real patients.
- Keep `data/audit.db` and `.env` out of git (they are git-ignored).
- Review the limitations in `docs/architecture.md` (section 10).
