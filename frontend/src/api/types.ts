/** Shapes returned by the Python API (api/). Codes only in errors: never patient text. */
import type { Section, Segment } from '../domain/types'

export type EncounterState =
  | 'created'
  | 'transcribed'
  | 'note_drafted'
  | 'note_approved'
  | 'note_rejected'
  | 'referral_ready'
  | 'completed'

export interface Note {
  status: 'draft' | 'approved' | 'rejected'
  language: 'he' | 'en'
  sections: Section[]
  approval?: { decided_by: string; decided_at: string }
}

export interface ReferralCode {
  authority: string
  code: string
  verification_status?: 'verified' | 'unverified' | 'illustrative'
}

export interface Referral {
  doctor_approved: boolean
  service: {
    service_id: string
    name: Record<'ar' | 'he' | 'en', string>
    codes: ReferralCode[]
    locations: { name: string; languages: string[] }[]
  }
  needs_form17: boolean
  handoff_type: number
  next_step?: 'secretary' | 'referral_ready'
  required_actions?: string[]
  patient_card: {
    where_to_book?: string
    what_to_bring?: string[]
    how_much?: string
    coverage_confirmed_by?: string
    appointment_confirmed_by?: string
  }
}

/** Optional, derived by the API; not part of referral.schema.json. */
export interface ReferralExtras {
  name_ar_source: string
  full_name: Record<'ar' | 'he' | 'en', string>
  tariffs: { effective_date: string; price_A: number | null; price_B: number | null; price_C: number | null } | null
}

export interface Encounter {
  encounter_id: string
  state: EncounterState
  transcript: { segments: Segment[] } | null
  note: Note | null
  referral: Referral | null
  referral_extras?: ReferralExtras | null
}

export interface StepResponse {
  ok: true
  note_invalidated?: boolean
  encounter: Encounter
}

export interface CatalogCode {
  authority: string
  code: string
  verification_status: 'verified' | 'unverified' | 'illustrative'
  source_name?: string | null
  source_url?: string | null
  verified_on?: string | null
}

export type ServiceNames = Record<'ar' | 'he' | 'en', string>

/** A catalog service. ``codes`` is missing on a partial-typing candidate until the doctor picks it. */
export interface CatalogService {
  service_id: string
  name: ServiceNames
  category: string
  codes?: CatalogCode[]
  suggested_codes?: CatalogCode[]
  match_type?: string
  requires_doctor_selection?: boolean
  reason?: string
  /** The name or keyword the search matched, cut into [text, isMatched] pieces for highlighting. */
  matched_parts?: [string, boolean][]
  /** Price-list fields. ``machine_unreviewed`` means the Arabic name is a machine translation. */
  code?: string
  name_ar_source?: string
  /** A price-list suggestion for the plan: its score and the words that matched. */
  candidate?: boolean
  score?: number
  matched_term?: string
}

export interface SearchResult {
  status: 'found' | 'candidates' | 'not_found' | string
  matches: CatalogService[]
  candidates: CatalogService[]
  excluded: { service_id: string; name?: ServiceNames; reason?: string; name_ar_source?: string }[]
}

export interface SuggestionItem {
  statement_id: number
  status: string
  suggestions: CatalogService[]
  needs_review: { service_id: string; name?: ServiceNames; reason?: string }[]
}

export interface Suggestions {
  status: string
  items: SuggestionItem[]
}

export interface AuditEvent {
  id: number
  ts: string
  encounter_id: string
  stage: string
  event_type: string
  actor: string
  details: Record<string, unknown>
  source_ids: number[]
}

export interface DemoAudio {
  id: string
  name: string
}

export interface ChainStatus {
  ok: boolean
  checked: number
  broken_at: number | null
  reason: string | null
}
