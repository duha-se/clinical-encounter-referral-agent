import type { Section, Segment } from './types'

export type Blocker = 'suggestions_unreviewed' | 'low_confidence_uncorrected'

/**
 * Display-only preview of two backend guardrails (docs/architecture.md section 3).
 * It is NOT a safety gate: only Orchestrator.decide_note may approve a note.
 */
export function approvalBlockers(sections: Section[], segments: Segment[]): { code: Blocker; count: number }[] {
  const statements = sections.flatMap((s) => s.statements)
  const pending = statements.filter((s) => s.kind === 'suggestion' && (s.review_status ?? 'pending') === 'pending')
  const cited = new Set(statements.flatMap((s) => s.source_ids))
  const unclear = segments.filter((s) => cited.has(s.id) && !s.corrected && s.confidence !== undefined && s.confidence < 0.6)

  const blockers: { code: Blocker; count: number }[] = []
  if (pending.length) blockers.push({ code: 'suggestions_unreviewed', count: pending.length })
  if (unclear.length) blockers.push({ code: 'low_confidence_uncorrected', count: unclear.length })
  return blockers
}
