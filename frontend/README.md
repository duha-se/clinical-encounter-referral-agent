# Rafiq — React UI prototype

A frontend-only preview of two screens, transcript review (`#/transcript`) and documentation review (`#/draft`),, in Arabic, Hebrew and English.
It is separate from the Python app and the Streamlit UI, and does not call them.

## Run

Needs Node.js 20.19+ or 22.12+.

```bash
cd frontend
npm install
npm run dev     # local preview
npm test        # language toggle, evidence selection, approval blocking
npm run build   # type check and production build
```

## What it is not

- All content is synthetic and held in memory. A reload resets it.
- Nothing is approved, referred, saved or logged. Disabled buttons are **display rules, not safety gates**.
- No audio is attached, so there is no playback.
- Corrections do not produce a new note. The draft is a fixed sample; changing a line it cites blocks its demo approval.
- The doctor ID is a label, not a login.
- The note schema supports Hebrew and English only. The Arabic draft is a translated sample.
- New visit, Referral and Audit are unavailable.

## Team handoff

| UI action | Backend call to wire in later | Gap to close |
|---|---|---|
| Edit or confirm a line | `Orchestrator.correct_segment` | It discards any existing draft. Confirming unchanged text also sets `corrected`. |
| Change the speaker | `set_segment_speaker` in the transcription review flow | Not part of `correct_segment`. |
| Continue to draft | transcript approval, then `Orchestrator.start` and `draft_note` | The real flow requires every segment review and guardrail warning that `ui/review_screen.py` shows, plus the clinician's attestation. |
| Edit a statement, accept a suggestion | `edit_statement`, `review_suggestion` | |
| Approve draft | `decide_note` | Enforces the guardrails. |

This demo requires review only for a line under 60% confidence (the orchestrator's threshold) or with no known speaker.
Fields follow `schemas/transcript.schema.json`; the richer `transcript_review.schema.json` (provisional) is not modelled.

## Layout

```
src/components/ui        Button, Card, Badge
src/components/shell     sidebar, top bar, logo, illustration, page frame
src/features/review      documentation review screen, stepper
src/features/transcript  transcript review screen
src/features/demo        in-memory state shared by both screens
src/navigation           two-screen hash navigation
src/domain               types mirroring the schemas, display rules
src/fixtures             synthetic visit
src/i18n                 ar / he / en catalog (TypeScript rejects missing keys)
```

To add a screen: create `src/features/<name>/`, add it to `Page` in `src/navigation`, to `App.tsx` and to the
sidebar, and add its text to all three catalogs.

The Arabic wordmark uses Aref Ruqaa (SIL OFL 1.1), bundled from `@fontsource/aref-ruqaa`; its license is in
`public/licenses/`.

Colours and fonts are tokens in `src/styles.css`. Use logical properties (`ms-`, `ps-`, `text-start`) so RTL keeps working.
