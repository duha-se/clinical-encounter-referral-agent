# Rafiq — React UI prototype

A frontend-only preview of five screens: new visit (`#/new`), transcript review (`#/transcript`), documentation review
(`#/draft`, the default), referral (`#/referral`) and activity log (`#/audit`),, in Arabic, Hebrew and English.
It is separate from the Python app and the Streamlit UI, and does not call them.

## Run

Needs Node.js 20.19+ or 22.12+.

```bash
cd frontend
npm install
npm run dev     # local preview
npm test        # languages, routes, consent and review gates, referral lock, demo events
npm run build   # type check and production build
```

## What it is not

- All content is synthetic and held in memory. A reload resets it.
- Nothing is approved, referred, saved or logged. Disabled buttons are **display rules, not safety gates**.
- No audio is attached, so there is no playback.
- Corrections do not produce a new note. The draft is a fixed sample; changing a line it cites blocks its demo approval.
- The doctor ID is a label, not a login.
- The note schema supports Hebrew and English only. The Arabic draft is a translated sample.
- It is not integrated with the backend and has no authentication.
- The other screens open with the sample visit preloaded, without the consent step. The real flow cannot start without it.
- The referral screen shows the structure only: the sample names no service, and Person 3's module is not merged.
- The activity log is not the Python audit log: no persistence, hash chain or integrity check.

## Team handoff

| UI action | Backend call to wire in later | Gap to close |
|---|---|---|
| Edit or confirm a line | `Orchestrator.correct_segment` | It discards any existing draft. Confirming unchanged text also sets `corrected`. |
| Change the speaker | `set_segment_speaker` in the transcription review flow | Not part of `correct_segment`. |
| Continue to draft | transcript approval, then `Orchestrator.start` and `draft_note` | The real flow requires every segment review and guardrail warning that `ui/review_screen.py` shows, plus the clinician's attestation. |
| Edit a statement, accept a suggestion | `edit_statement`, `review_suggestion` | |
| Approve draft | `decide_note` | Enforces the guardrails. |
| Start demo | `Orchestrator.start(..., consent=True, recorded_by=...)` | Needs a real recording and patient flow. |
| Referral preview | `Orchestrator.refer` | Needs an approved note and Person 3's `build_referral`; map `schemas/referral.schema.json`. |
| Finish without referral (no UI yet) | `complete_without_referral` | |
| Activity log | `AuditLog.events` and `verify_chain` | Read from the backend; never build the chain in the browser. |

Real integration also needs an HTTP API (there is none), sign-in and server-side state.

This demo requires review only for a line under 60% confidence (the orchestrator's threshold) or with no known speaker.
Fields follow `schemas/transcript.schema.json`; the richer `transcript_review.schema.json` (provisional) is not modelled.

## Layout

```
src/components/ui        Button, Card, Badge
src/components/shell     sidebar, top bar, logo, illustration, page frame
src/features/visit       new demo visit
src/features/transcript  transcript review
src/features/review      documentation review, stepper
src/features/referral    referral preview
src/features/audit       demo activity log
src/features/demo        in-memory state and events shared by all screens
src/navigation           hash navigation
src/domain               types mirroring the schemas, display rules
src/fixtures             synthetic visit
src/i18n                 ar / he / en catalog (TypeScript rejects missing keys)
```

To add a screen: create `src/features/<name>/`, add it to `pages` in `src/navigation`, to `App.tsx`, the
sidebar and the breadcrumbs, and add its text to all three catalogs.

The Arabic wordmark uses Aref Ruqaa (SIL OFL 1.1), bundled from `@fontsource/aref-ruqaa`; its license is in
`public/licenses/`.

Colours and fonts are tokens in `src/styles.css`. Use logical properties (`ms-`, `ps-`, `text-start`) so RTL keeps working.
