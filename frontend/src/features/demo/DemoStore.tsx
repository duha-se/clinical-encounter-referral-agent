import { createContext, useContext, useState, type ReactNode } from 'react'
import type { ReviewStatus, Segment, Speaker } from '../../domain/types'
import { demoSections, demoSegments } from '../../fixtures/demoVisit'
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

/** In-memory demo state shared by both screens. A reload resets it. */
function useStore() {
  const [changes, setChanges] = useState<Record<number, SegmentChange>>({})
  const [drafts, setDrafts] = useState<Record<number, SegmentDraft>>({})
  const [selectedId, setSelectedId] = useState(1)
  const [edits, setEdits] = useState<Record<number, string>>({})
  const [decisions, setDecisions] = useState<Record<number, ReviewStatus>>({})
  const [approved, setApproved] = useState(false)

  const segments = (lang: Lang): Segment[] => demoSegments(lang).map((s) => ({ ...s, ...changes[s.id] }))

  /** True when wording or speaker changed on a segment the fixed sample draft cites. */
  const citedIds = new Set(demoSections('en').flatMap((s) => s.statements).flatMap((s) => s.source_ids))
  const original = demoSegments('en')
  const changed = Object.entries(changes).filter(([id, c]) => {
    const speaker = original.find((s) => s.id === Number(id))?.speaker
    return c.text !== undefined || (c.speaker !== undefined && c.speaker !== speaker)
  })

  return {
    segments,
    transcriptChanged: changed.length > 0,
    draftStale: changed.some(([id]) => citedIds.has(Number(id))),
    drafts,
    setDraft: (id: number, draft: SegmentDraft | null) =>
      setDrafts((current) => {
        const next = { ...current }
        if (draft) next[id] = draft
        else delete next[id]
        return next
      }),
    changeSegment: (id: number, change: SegmentChange) => {
      setChanges((current) => ({ ...current, [id]: { ...current[id], ...change } }))
      setApproved(false)
    },
    selectedId,
    setSelectedId,
    edits,
    setEdits,
    decisions,
    setDecisions,
    approved,
    setApproved,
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
