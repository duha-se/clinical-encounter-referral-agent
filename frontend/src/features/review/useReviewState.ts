import { approvalBlockers, type Blocker } from '../../domain/approval'
import type { Section } from '../../domain/types'
import type { Lang } from '../../i18n/translations'
import { useVisit } from '../visit/visit'

/** The draft screen's view of the visit. In API mode the blockers are only a preview: the server decides. */
export function useReviewState(lang: Lang) {
  const visit = useVisit()
  const sections: Section[] = visit.sections(lang)
  const segments = visit.segments(lang)
  const statements = sections.flatMap((s) => s.statements)
  const selected = statements.find((s) => s.id === visit.selectedId) ?? statements[0]
  const blockers: { code: Blocker | 'draft_stale'; count: number }[] = [
    ...approvalBlockers(sections, segments),
    ...(visit.draftStale ? [{ code: 'draft_stale' as const, count: 1 }] : []),
  ]

  return {
    mode: visit.mode,
    busy: visit.busy,
    sections,
    empty: statements.length === 0,
    selected,
    evidence: selected ? segments.filter((s) => selected.source_ids.includes(s.id)) : [],
    blockers,
    transcriptChanged: visit.transcriptChanged,
    approved: visit.approved,
    select: visit.setSelectedId,
    edit: (id: number, text: string) =>
      visit.editStatement(id, text, statements.find((s) => s.id === id)?.source_ids ?? []),
    decide: visit.decide,
    approve: async () => {
      if (blockers.length === 0) await visit.approve()
    },
  }
}

export type ReviewState = ReturnType<typeof useReviewState>
