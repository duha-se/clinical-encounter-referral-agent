import { createContext, useContext } from 'react'
import type { ApiClient } from '../../api/client'
import type { EncounterState, Referral, ReferralExtras } from '../../api/types'
import type { ReviewStatus, Section, Segment, Speaker } from '../../domain/types'
import type { Lang } from '../../i18n/translations'

export type Mode = 'demo' | 'api'

/** A refused or failed request: static codes from the server, never patient text. */
export interface Problem {
  code: string
  reasons: string[]
}

export interface SegmentChange {
  text?: string
  speaker?: Speaker
  /** An edit of the wording or an explicit confirmation, like Orchestrator.correct_segment. */
  corrected?: boolean
}

export interface SegmentDraft {
  text: string
  speaker: Speaker
}

/** One row of the activity log. ``type`` is a code; the screen turns it into a translated label. */
export interface AuditRow {
  id: number
  at: Date
  type: string
  actor: string
  sourceIds: number[]
}

/**
 * What every screen needs from "the visit", whether it lives in memory (demo preview) or on the server.
 * In API mode the server decides every step; nothing here is a safety gate.
 */
export interface Visit {
  mode: Mode
  doctorId: string
  busy: boolean
  problem: Problem | null
  dismissProblem(): void

  started: boolean
  hasWork: boolean
  audioOptions: { id: string; name: string }[]
  startVisit(audioId?: string): Promise<boolean>

  segments(lang: Lang): Segment[]
  drafts: Record<number, SegmentDraft>
  setDraft(id: number, draft: SegmentDraft | null): void
  changeSegment(id: number, change: SegmentChange): Promise<void>
  speakerEditable: boolean
  transcriptChanged: boolean

  hasDraft: boolean
  /** The transcript changed and the server discarded the draft note. */
  noteInvalidated: boolean
  /** Demo only: the sample draft cites a line that changed. */
  draftStale: boolean
  sections(lang: Lang): Section[]
  draftNote(): Promise<void>
  selectedId: number
  setSelectedId(id: number): void
  editStatement(id: number, text: string, sourceIds: number[]): Promise<void>
  decide(id: number, status: ReviewStatus): Promise<void>
  approved: boolean
  approve(): Promise<void>

  /** API mode only. */
  client: ApiClient | null
  encounterId: string | null
  state: EncounterState | null
  referral: Referral | null
  referralExtras?: ReferralExtras | null
  createReferral(serviceId: string, needsForm17: boolean): Promise<boolean>
  completeWithoutReferral(): Promise<boolean>
  recordReferralPreview(): void

  auditRows: AuditRow[]
  chainOk: boolean | null
  loadAudit(): Promise<void>
}

export const VisitContext = createContext<Visit | null>(null)

export function useVisit(): Visit {
  const value = useContext(VisitContext)
  if (!value) throw new Error('useVisit must be used inside a visit provider')
  return value
}
