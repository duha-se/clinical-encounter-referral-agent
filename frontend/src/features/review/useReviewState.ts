import { approvalBlockers, type Blocker } from '../../domain/approval'
import type { ReviewStatus, Section } from '../../domain/types'
import { demoSections } from '../../fixtures/demoVisit'
import type { Lang } from '../../i18n/translations'
import { useDemoStore } from '../demo/DemoStore'

/** The draft screen's view of the demo store. State survives language and screen switches, not a reload. */
export function useReviewState(lang: Lang) {
  const store = useDemoStore()
  const { selectedId, setSelectedId, edits, setEdits, decisions, setDecisions, approved, setApproved } = store

  const sections: Section[] = demoSections(lang).map((section) => ({
    ...section,
    statements: section.statements.map((s) => ({
      ...s,
      ...(edits[s.id] !== undefined && { text: edits[s.id], edited: true }),
      ...(decisions[s.id] && { review_status: decisions[s.id] }),
    })),
  }))
  const segments = store.segments(lang)
  const statements = sections.flatMap((s) => s.statements)
  const selected = statements.find((s) => s.id === selectedId) ?? statements[0]
  const blockers: { code: Blocker | 'draft_stale'; count: number }[] = [
    ...approvalBlockers(sections, segments),
    ...(store.draftStale ? [{ code: 'draft_stale' as const, count: 1 }] : []),
  ]

  return {
    sections,
    selected,
    evidence: segments.filter((s) => selected.source_ids.includes(s.id)),
    blockers,
    transcriptChanged: store.transcriptChanged,
    approved,
    select: setSelectedId,
    edit: (id: number, text: string) => {
      setEdits((current) => ({ ...current, [id]: text }))
      setApproved(false)
    },
    decide: (id: number, status: ReviewStatus) => {
      setDecisions((current) => ({ ...current, [id]: status }))
      setApproved(false)
    },
    approve: () => {
      if (blockers.length === 0) setApproved(true)
    },
  }
}

export type ReviewState = ReturnType<typeof useReviewState>
