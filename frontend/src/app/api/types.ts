/** Shapes returned by api/ (FastAPI). Field names follow the backend exactly. */
export type Role = 'doctor' | 'patient' | 'unknown'

export interface Doctor {
  id: number
  username: string  // the clinician id recorded in the audit log (not the email)
  display_name: string
  email: string | null
  email_verified: boolean
  clinician_approved: boolean
  google_linked: boolean
  has_password: boolean
}

export interface AuthConfig { registration_code_required: boolean; email_enabled: boolean; google_enabled: boolean; public_url: string }

export interface Patient {
  id: string
  full_name: string
  file_number: string
  birth_year: number | null
  sex: 'female' | 'male' | 'other' | null
  language: 'ar' | 'he' | 'en'
  created_at: number
  visits: number
  last_visit: number | null
}

export interface VisitSummary {
  id: string
  patient_id: string
  created_at: number
  updated_at: number
  phase: string
  source: string | null
  patient_name?: string
  file_number?: string
}

export interface Sample {
  id: string
  language: 'ar' | 'he' | 'en'
  origin: 'synthetic_voice' | 'simulated_human'
  duration: number
  title: string
  credit: string | null
}

export interface Warning {
  id: string
  kind: string
  severity: 'critical' | 'warning' | 'info'
  blocking: boolean
  status: string
  text: string | null
  title: string
  explanation: string
  suggestion: { from: string; to: string } | null
}

export interface SegmentSpeaker {
  role: Role
  proposed_role: Role
  status: string
  cluster: string | null
  overlap_hint: boolean
  needs_decision: boolean
  status_text: string
}

export interface Segment {
  id: string
  start: number
  end: number
  text: string
  original_text: string
  corrected: boolean
  reviewed: boolean
  confidence: number | null
  low_confidence: boolean
  tokens: [string, string | null][]
  warnings: Warning[]
  needs_attention: boolean
  speaker: SegmentSpeaker | null
}

export interface Voice {
  id: string
  seconds: number
  kind: 'main' | 'additional'
  proposed_role: Role
  role: Role
  role_status: string
  evidence: { questions?: number; doctor?: number; patient?: number }
  segments: number
  pending: number
  sample_segment: string | null
}

export interface Statement {
  id: number
  text: string
  kind: 'patient_statement' | 'doctor_statement' | 'suggestion'
  source_ids: number[]
  references?: string[]
  review_status?: 'pending' | 'accepted' | 'rejected'
  edited?: boolean
}

export interface Note {
  schema_version: string
  language: string
  sections: { name: string; statements: Statement[] }[]
  [key: string]: unknown
}

export interface TeamSegment { id: number; start: number; end: number; text: string; lang: string; corrected: boolean; speaker?: Role; confidence?: number }

export interface Visit {
  id: string
  phase: string
  patient: Patient
  settings: { language: string; model: string; device: string; segmentation: string }
  source: 'microphone' | 'upload' | 'demo' | null
  consent: { status: string | null; source: string | null; valid: boolean }
  staged: boolean
  error: [string, string] | null
  error_text: string | null
  timing: { processing_seconds?: number; audio_seconds?: number; asr_seconds?: number; speaker_seconds?: number }
  referral_module: boolean
  progress?: { done: number; total: number; stage: string; running: boolean; waiting: boolean; elapsed: number; label: string }
  transcript?: {
    segments: Segment[]
    summary: { total: number; reviewed: number; corrected: number; open_required: number; resolved: number }
    approved: boolean
    language: string | null
    speakers: { status: string; roles: string; close_voices: boolean; clusters: Voice[] } | null
  }
  notes?: string[]
  blockers?: { code: string; text: string }[]
  encounter?: { state: string; note: Note | null; referral: Record<string, any> | null; segments: TeamSegment[] }
}

export interface VisitAnswer {
  visit: Visit
  feedback?: { level: 'success' | 'info' | 'warning' | 'error'; code: string; text: string } | null
  ok?: boolean
  reasons?: string[]
}

export interface AuditEntry {
  id: number
  ts: string
  stage: string
  event: string
  actor: string
  source_ids: number[]
  details: Record<string, unknown>
  visit_id: string
  patient: string
}
