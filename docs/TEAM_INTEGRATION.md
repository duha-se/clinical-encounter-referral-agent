# Team integration guide (Persons 1-3)

Person 4's part (orchestrator, validation, audit log, app shell, i18n loader, tests) is done and tested.
Your job is to plug your module, screen and translations into it. Nothing in `core/` needs to change for that.

## 0. What changed in contract v1.1 (read this first)

| Who | Change |
|---|---|
| **Everyone (screens)** | `start()` needs `consent=True, recorded_by=ctx.doctor_id`; show a consent checkbox (`consent.label`). New doctor actions: `review_suggestion`, `edit_statement`. |
| **P2: note** | `schema_version` is now `"1.1"`. Every statement of kind `suggestion` **must** have `references` (1-10 short citations) and should return `review_status: "pending"`. Never return `review_status` or `references` on patient or doctor statements, and never set `edited`. A note with a pre-reviewed suggestion is blocked. |
| **P3: referral** | `schema_version` is now `"1.1"`. `service.code` became `service.codes[{authority, code}]` (one code per authority: clalit, meuhedet, moh, hospital, ...). New: `service.locations[{name, languages}]`, `support[]` (national insurance, associations, equipment, accessible transport, with the documents needed), and `patient_card{where_to_book, what_to_bring[], how_much, coverage_confirmed_by, appointment_confirmed_by}` (Arabic text) which **replaces** `patient_instructions_ar`. |
| **P1: transcript** | No change. |

The reference payloads are `tests/fixtures.py` (`valid_note`, `valid_referral`) and `core/demo_modules.py`.

## 1. Set up (once)

```bash
git pull                                  # get the latest main
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 -m pytest                         # everything should pass before you start
mkdir -p data/sample_audio && touch data/sample_audio/visit.wav    # placeholder audio for the demo
RAFIQ_DEMO=1 streamlit run app.py         # the shell opens directly (no sign-in); screens show placeholders
```

Until your module exists the app uses synthetic demo stubs (`RAFIQ_DEMO=1`). Real and demo modules can be mixed:
each module is picked up independently the moment its file exists.

## 2. What each person delivers

| | Module (exact path and function) | Screen | Schema | Translation namespace |
|---|---|---|---|---|
| P1 | `transcription/transcribe.py` → `transcribe(encounter_id, audio_path) -> dict` | `ui/review_screen.py` → `render(ctx)` | `schemas/transcript.schema.json` | `review` |
| P2 | `documentation_agent/draft_note.py` → `draft_note(transcript) -> dict` | `ui/note_screen.py` → `render(ctx)` | `schemas/note.schema.json` | `note` |
| P3 | `services_guide/referral.py` → `build_referral(note, transcript) -> dict` | `ui/referral_screen.py` → `render(ctx)` | `schemas/referral.schema.json` | `referral` |

Also yours: unit tests for your module in `tests/`, optional guardrails, and a short README in your folder.

### Rules for modules
- Return a **new dict** that passes your schema. Unknown fields are rejected. Check with
  `from core.validate_schemas import validate; assert validate("note", doc) == []`.
- Never put patient text in logs or exception messages. The orchestrator logs only the exception type.
- Calls are limited to 30 seconds and run in a worker thread. Raise `core.orchestrator.TransientModuleError` only for
  failures worth one retry (rate limit, brief outage). Anything else fails the step cleanly and the doctor can retry.
- Do not keep references to inputs or outputs; the orchestrator passes copies.
- Secrets (API keys) come from environment variables (see `.env.example`), never from code.

### Rules for screens
- `render(ctx)` receives a `ScreenContext`: `ctx.tr` (translator), `ctx.orchestrator`, `ctx.audit`, `ctx.state`,
  `ctx.doctor_id` (the label from the sidebar), `ctx.encounter`, `ctx.set_encounter(enc)`.
- **Consent first.** `start(encounter_id, audio_ref, consent=True, recorded_by=ctx.doctor_id)`. Without `consent=True`
  nothing is read or sent to any module (`consent_required`). Show a checkbox with the text `consent.label`.
- **Decisions take the doctor's label** (`decided_by`): `decide_note(enc, "approved", ctx.doctor_id)`,
  `correct_segment(enc, segment_id, text, ctx.doctor_id)`, `complete_without_referral(enc, ctx.doctor_id)`,
  `edit_statement(enc, statement_id, text, ctx.doctor_id)` (the doctor rewrites a sentence of the draft; an edited
  suggestion goes back to pending) and `review_suggestion(enc, statement_id, "accepted" | "rejected", ctx.doctor_id)`.
  **Approval is blocked until every suggestion has been accepted or rejected** (`suggestions_unreviewed`).
  The label is stored in the audit log. It is not authentication (there are no accounts). A malformed label is
  rejected with `invalid_decided_by`; always pass `ctx.doctor_id`, which is already sanitized.
- Every step returns `StepResult(ok, reasons, encounter)`. When `ok` is false nothing changed; show
  `ui.layout.blocked_message(ctx.tr, result.reasons)`.
- Render model output as text (`st.text`, or `st.markdown` with `i18n.loader.escape_markdown`). Never use
  `unsafe_allow_html` with anything that came from a transcript, note or referral.

Sketch of a screen (not tested, adapt freely):

```python
# ui/review_screen.py
from ui.layout import ScreenContext, blocked_message

def render(ctx: ScreenContext) -> None:
    import secrets
    import streamlit as st
    tr, enc = ctx.tr, ctx.encounter
    if enc is None:
        audio_name = st.text_input("audio file name")        # a file inside RAFIQ_AUDIO_ROOT
        consent = st.checkbox(tr.t("consent.label"))
        if st.button(tr.t("common.start")):
            result = ctx.orchestrator.start("enc_" + secrets.token_hex(6), audio_name,
                                            consent=consent, recorded_by=ctx.doctor_id)
            if result.ok:
                ctx.set_encounter(result.encounter)
                st.rerun()
            else:
                st.error(blocked_message(tr, result.reasons))
        return
    for seg in enc.transcript["segments"]:
        st.text(seg["text"])
```

Audio must live inside `RAFIQ_AUDIO_ROOT` (default `data/sample_audio`). If your recorder or uploader saves files,
generate the file name yourself (for example `secrets.token_hex(8) + ".wav"`); never use a name supplied by the user.

### Translations
Add every key to `i18n/ar.json`, `i18n/en.json` **and** `i18n/he.json`, inside your own namespace (`review`, `note`,
`referral`), with the same `{placeholders}`. `tests/test_i18n.py` fails if the three files differ. Text is plain: no `<` or `>`.

### Guardrails (optional)
A function `(GuardrailContext) -> list[Violation]`. Register it by passing `extra_guardrails=(my_rule,)` to
`Orchestrator(...)` in `app.py` (a one-line change in `get_services`; mention it in your pull request).
A guardrail that raises counts as a block. Add a localized message for any new reason code under `reason.<code>` in all three catalogs.

### Schema changes
Schemas are the contracts. If you must change yours, change the schema, update `tests/fixtures.py` and the demo stubs
in `core/demo_modules.py`, bump `schema_version`, run all tests, and tell Person 4 in the pull request.

### A working reference
Run `RAFIQ_DEMO=1 streamlit run app.py` and open the demo page: it walks one visit through every step, including the two
that must be blocked. Its code (`core/demo_flow.py`, `ui/demo_screen.py`) shows how to call each step and render the result.

## 3. Switching from the demo to your real module
1. Add your file with the exact path and function name from the table.
2. Run `python3 -m pytest`, then `RAFIQ_DEMO=1 streamlit run app.py`. Your module is used and the other two stay on the demo.
3. When all three exist, run without `RAFIQ_DEMO=1`. If one is missing the app stops at startup with a clear message.

## 4. Git workflow
- Never commit to `main` directly. One branch per task: `feature/p1-transcription`, `feature/p2-note-agent`,
  `feature/p3-services-guide`. Open a pull request and get one review.
- Work only inside your own files. `core/`, `app.py`, `ui/layout.py`, `i18n/loader.py` belong to Person 4:
  open an issue or ask in the pull request instead of editing them.
- The three translation files are shared. Keep your keys inside your namespace block and run `git pull --rebase`
  often; if a conflict appears in a `.json` file, keep both sides' keys and re-run the tests.
- Before every pull request: `python3 -m pytest` passes and `git status` shows no `.env`,
  `data/audit.db` or other generated files (they are git-ignored; do not force-add them).
- Synthetic data only. Never commit real patient data, audio or credentials.

## 5. Troubleshooting
| Symptom | Fix |
|---|---|
| `WiringError: ... is not available` | The module file or function name differs from the table, or `RAFIQ_DEMO=1` is missing |
| Step returns `module_failed` | Your function raised or took over 30 s. Check the exception type in the audit log page |
| Step returns `consent_required` | `start()` was called without `consent=True` |
| Step returns `suggestions_unreviewed` | Accept or reject every suggestion first (`review_suggestion`) |
| Step returns `schema_consistency` | Your output does not match the schema; run `validate(...)` on it |
| Step returns `invalid_decided_by` | You passed your own string; use `ctx.doctor_id` |
