/** Mirrors schemas/transcript.schema.json and schemas/note.schema.json (v1.1). */
export type Speaker = 'patient' | 'doctor' | 'unknown'

export interface Segment {
  id: number
  start: number
  end: number
  text: string
  lang: 'ar' | 'en' | 'he'
  corrected: boolean
  speaker?: Speaker
  confidence?: number
}

export type StatementKind = 'patient_statement' | 'doctor_statement' | 'suggestion'
export type ReviewStatus = 'pending' | 'accepted' | 'rejected'
export type SectionName = 'chief_complaint' | 'history' | 'medications' | 'assessment' | 'plan' | 'other'

export interface Statement {
  id: number
  text: string
  kind: StatementKind
  source_ids: number[]
  references?: string[]
  review_status?: ReviewStatus
  edited?: boolean
}

export interface Section {
  name: SectionName
  statements: Statement[]
}
