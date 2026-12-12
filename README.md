# Doctor & Patient Companion (`rafiq`)

Assists a doctor during a clinical encounter: transcribes the visit (Arabic, English, Hebrew),
drafts an attributed medical note, and turns an approved note into a referral with coverage
steps. **The doctor always decides.** Modules propose; the orchestrator's code enforces the rules.

Design details: [`docs/architecture.md`](docs/architecture.md).

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 -m pytest                          # all tests (Streamlit tests run if streamlit is installed)
python3 -m core.auth add dr_demo           # create a doctor account (asks for a password, 10+ characters)
RAFIQ_DEMO=1 streamlit run app.py          # synthetic modules until the real ones are wired
```

Environment variables are listed in `.env.example`. Use synthetic data only; never real patient data.
Manage accounts with `python3 -m core.auth add|remove|list` (`add` on an existing id resets the password).

## Who plugs in what

| Owner | Entry point (exact name) | Also provides |
|---|---|---|
| Person 1 | `transcription/transcribe.py` → `transcribe(encounter_id, audio_path) -> dict` | `ui/review_screen.py` → `render(ctx)` |
| Person 2 | `documentation_agent/draft_note.py` → `draft_note(transcript) -> dict` | `ui/note_screen.py` → `render(ctx)` |
| Person 3 | `services_guide/referral.py` → `build_referral(note, transcript) -> dict` | `ui/referral_screen.py` → `render(ctx)` |
| Person 4 | `core/` (orchestrator, auth, validation, audit), `app.py` | `ui/layout.py`, `ui/login.py`, `i18n/loader.py` |

Rules for everyone:

1. **Outputs must match the schema** in `schemas/` (unknown fields are rejected). Return a new dict; never keep a reference.
2. **Never put patient text in logs or exceptions.** The orchestrator logs only exception *types*.
3. **Be fast or raise.** Every module call has a timeout (30 s by default) and is abandoned when it expires, without a retry.
   Raise `core.orchestrator.TransientModuleError` for failures that are worth one retry (rate limits, brief outages).
4. **Screens** receive `ctx` (`ScreenContext`). Keep the encounter with `ctx.set_encounter(...)`.
   Decisions take the signed-in doctor: `ctx.orchestrator.decide_note(enc, "approved", ctx.principal)`,
   likewise `correct_segment(enc, id, text, ctx.principal)` and `complete_without_referral(enc, ctx.principal)`.
   Never pass a string; it is refused. Show failures with `ui.layout.blocked_message(ctx.tr, result.reasons)`.
5. **Translations:** add every new key to `ar.json`, `en.json` **and** `he.json` under your own namespace
   (`review`, `note`, `referral`). `tests/test_i18n.py` fails if the three files drift.
6. **Guardrails** for your module: a function `(GuardrailContext) -> list[Violation]`, registered with
   `extra_guardrails=` in `app.py`. A guardrail that raises counts as a block.

## Layout

```
app.py            Streamlit entry point          core/        orchestrator, auth, schema validation, audit log, wiring
schemas/          JSON Schemas (the contracts)   ui/          layout, login, RTL, navigation, screens
i18n/             loader + ar/en/he catalogs     tests/       unit, integration, E2E, randomized, UI smoke
docs/             architecture
```

## Before any real use

- Serve the app over **HTTPS** (a reverse proxy such as nginx or Caddy); passwords travel through the browser.
- Keep `data/doctors.json`, `data/audit.db` and `.env` out of git and readable by the app user only.
- Review the limitations in `docs/architecture.md` (section 11).
