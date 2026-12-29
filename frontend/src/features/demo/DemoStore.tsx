import { createContext, useContext, useState, type ReactNode } from 'react'
import type { ReviewStatus, Segment, Speaker } from '../../domain/types'
import { demoSections, demoSegments, demoVisit } from '../../fixtures/demoVisit'
import type { Lang } from '../../i18n/translations'

export interface SegmentChange {
  text?: string
  speaker?: Speaker
  /** Set by an edit of the wording or an explicit confirmation, like Orchestrator.correct_segment. */
  corrected?: boolean
}

export interface SegmentDraft {
  text: string
  speaker: Speaker
}

export type EventType =
  | 'consent_recorded'
  | 'segment_corrected'
  | 'segment_confirmed'
  | 'speaker_changed'
  | 'statement_edited'
  | 'suggestion_accepted'
  | 'suggestion_rejected'
  | 'note_approved'
  | 'note_invalidated'
  | 'referral_previewed'

/** Ids and codes only, never transcript or note text. This is not the Python audit log. */
export interface DemoEvent {
  id: number
  at: Date
  type: EventType
  actor: string
  sourceIds: number[]
}

const initial = {
  changes: {} as Record<number, SegmentChange>,
  drafts: {} as Record<number, SegmentDraft>,
  selectedId: 1,
  edits: {} as Record<number, string>,
  decisions: {} as Record<number, ReviewStatus>,
  approved: false,
  previewed: false,
  events: [] as DemoEvent[],
}
type State = typeof initial

function log(state: State, type: EventType, sourceIds: number[] = []): State {
  const event = { id: state.events.length + 1, at: new Date(), type, actor: demoVisit.doctorId, sourceIds }
  return { ...state, events: [...state.events, event] }
}

/** Any change after a demo approval withdraws it (and the referral preview that depended on it). */
function invalidate(state: State): State {
  const next = { ...state, approved: false, previewed: false }
  return state.approved ? log(next, 'note_invalidated') : next
}

const citedIds = [...new Set(demoSections('en').flatMap((s) => s.statements).flatMap((s) => s.source_ids))].sort()

/** In-memory demo state shared by all screens. A reload resets it. */
function useStore() {
  const [state, setState] = useState(initial)

  const segments = (lang: Lang): Segment[] => demoSegments(lang).map((s) => ({ ...s, ...state.changes[s.id] }))

  /** True when wording or speaker changed on a segment the fixed sample draft cites. */
  const original = demoSegments('en')
  const changed = Object.entries(state.changes).filter(([id, c]) => {
    const speaker = original.find((s) => s.id === Number(id))?.speaker
    return c.text !== undefined || (c.speaker !== undefined && c.speaker !== speaker)
  })

  return {
    ...state,
    segments,
    transcriptChanged: changed.length > 0,
    draftStale: changed.some(([id]) => citedIds.includes(Number(id))),

    /** Clears everything, then records the consent for the new demo visit. */
    startVisit: () => setState(log(initial, 'consent_recorded')),
    setSelectedId: (selectedId: number) => setState((s) => ({ ...s, selectedId })),
    setDraft: (id: number, draft: SegmentDraft | null) =>
      setState((s) => {
        const drafts = { ...s.drafts }
        if (draft) drafts[id] = draft
        else delete drafts[id]
        return { ...s, drafts }
      }),
    changeSegment: (id: number, change: SegmentChange) =>
      setState((s) => {
        const before = { ...demoSegments('en').find((x) => x.id === id), ...s.changes[id] }
        const text = change.text !== undefined
        const speaker = change.speaker !== undefined && change.speaker !== before.speaker
        const confirmed = !text && change.corrected === true && !before.corrected
        if (!text && !speaker && !confirmed) return s

        let next = invalidate({ ...s, changes: { ...s.changes, [id]: { ...s.changes[id], ...change } } })
        if (text) next = log(next, 'segment_corrected', [id])
        if (speaker) next = log(next, 'speaker_changed', [id])
        if (confirmed) next = log(next, 'segment_confirmed', [id])
        return next
      }),
    editStatement: (id: number, text: string, sourceIds: number[]) =>
      setState((s) => log(invalidate({ ...s, edits: { ...s.edits, [id]: text } }), 'statement_edited', sourceIds)),
    decide: (id: number, status: ReviewStatus) =>
      setState((s) => {
        if (s.decisions[id] === status) return s
        const next = invalidate({ ...s, decisions: { ...s.decisions, [id]: status } })
        return log(next, status === 'accepted' ? 'suggestion_accepted' : 'suggestion_rejected')
      }),
    /** The caller checks the display rules first. Nothing is approved outside this screen. */
    approve: () => setState((s) => (s.approved ? s : log({ ...s, approved: true }, 'note_approved', citedIds))),
    recordReferralPreview: () =>
      setState((s) => (s.previewed || !s.approved ? s : log({ ...s, previewed: true }, 'referral_previewed'))),
  }
}

const Context = createContext<ReturnType<typeof useStore> | null>(null)

export function DemoStoreProvider({ children }: { children: ReactNode }) {
  return <Context.Provider value={useStore()}>{children}</Context.Provider>
}

export function useDemoStore() {
  const value = useContext(Context)
  if (!value) throw new Error('useDemoStore must be used inside DemoStoreProvider')
  return value
}
