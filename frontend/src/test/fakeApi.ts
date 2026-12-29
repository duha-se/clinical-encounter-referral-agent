import { vi } from 'vitest'
import { ApiFailure, type ApiClient } from '../api/client'
import type { CatalogService, Encounter, Note, SearchResult } from '../api/types'

export const MRI: CatalogService = {
  service_id: 'svc_mri_knee',
  name: { ar: 'تصوير رنين مغناطيسي لمفاصل الطرف السفلي', he: 'MRI מפרקי הגף התחתון', en: 'Lower extremity joints MRI' },
  category: 'imaging',
  codes: [
    {
      authority: 'MOH',
      code: '73721',
      verification_status: 'unverified',
      source_name: 'Ministry of Health Price List',
      source_url: null,
      verified_on: null,
    },
  ],
}
export const MAMMO: CatalogService = {
  service_id: 'svc_mammography_bilat',
  name: { ar: 'تصوير الثدي الشعاعي', he: 'ממוגרפיה דו צדדית', en: 'Mammography, bilateral' },
  category: 'imaging',
  requires_doctor_selection: true,
  matched_parts: [['Mamm', true], ['ography', false]],
}

const none: SearchResult = { status: 'not_found', matches: [], candidates: [], excluded: [] }

/** A stand-in for the Python API. It refuses the way the real one does, so the UI is tested against refusals. */
export function fakeApi(over: { refuseApproval?: string[] } = {}) {
  let enc: Encounter | null = null
  const gates: { query: string; release: (r: SearchResult) => void }[] = []

  const segments = [
    { id: 1, start: 0, end: 3, text: 'Doctor line', lang: 'en' as const, corrected: false, speaker: 'doctor' as const, confidence: 0.95 },
    { id: 2, start: 3, end: 9, text: 'Patient line', lang: 'en' as const, corrected: false, speaker: 'patient' as const, confidence: 0.42 },
    { id: 3, start: 9, end: 14, text: 'Doctor order', lang: 'en' as const, corrected: false, speaker: 'doctor' as const, confidence: 0.9 },
  ]
  const draft = (): Note => ({
    status: 'draft',
    language: 'en',
    sections: [
      { name: 'chief_complaint', statements: [{ id: 1, kind: 'patient_statement', text: 'Knee pain', source_ids: [2] }] },
      { name: 'assessment', statements: [{ id: 2, kind: 'suggestion', text: 'Possible meniscal injury', source_ids: [], review_status: 'pending' }] },
      { name: 'plan', statements: [{ id: 3, kind: 'doctor_statement', text: 'MRI of the knee', source_ids: [3] }] },
    ],
  })
  const step = (note_invalidated = false) => ({ ok: true as const, note_invalidated, encounter: structuredClone(enc!) })
  const refuse = (...reasons: string[]) => new ApiFailure(422, 'step_rejected', reasons)

  const api = {
    searchCalls: [] as string[],
    referralCalls: [] as { service_id: string; needs_form17: boolean }[],
    startCalls: [] as { audio_id: string; consent: boolean; recorded_by: string }[],
    /** Hold the next search until the test releases it. */
    hold: false,
    release: (result: SearchResult) => gates.shift()?.release(result),
    client: {
      demoAudio: async () => [{ id: 'demo_visit', name: 'demo_visit.wav' }],
      startVisit: async (body) => {
        api.startCalls.push(body)
        if (body.consent !== true) throw new ApiFailure(400, 'step_rejected', ['consent_required'])
        enc = { encounter_id: 'enc_test', state: 'transcribed', transcript: { segments: structuredClone(segments) }, note: null, referral: null }
        return { ok: true as const, encounter: structuredClone(enc) }
      },
      correctSegment: async (_id, segmentId, text) => {
        const had = enc!.note !== null
        const seg = enc!.transcript!.segments.find((s) => s.id === segmentId)!
        Object.assign(seg, { text, corrected: true })
        if (had) Object.assign(enc!, { note: null, state: 'transcribed' })
        return step(had)
      },
      draftNote: async () => {
        Object.assign(enc!, { note: draft(), state: 'note_drafted' })
        return step()
      },
      editStatement: async (_id, statementId, text) => {
        for (const s of enc!.note!.sections) for (const st of s.statements) if (st.id === statementId) Object.assign(st, { text, edited: true })
        return step()
      },
      reviewSuggestion: async (_id, statementId, decision) => {
        for (const s of enc!.note!.sections) for (const st of s.statements) if (st.id === statementId) st.review_status = decision
        return step()
      },
      decideNote: async (_id, decision) => {
        if (over.refuseApproval) throw refuse(...over.refuseApproval)
        const sts = enc!.note!.sections.flatMap((s) => s.statements)
        if (sts.some((s) => s.kind === 'suggestion' && s.review_status === 'pending')) throw refuse('suggestions_unreviewed')
        if (enc!.transcript!.segments.some((s) => !s.corrected && (s.confidence ?? 1) < 0.6)) throw refuse('low_confidence_uncorrected')
        enc!.note!.status = decision
        if (decision === 'approved') Object.assign(enc!, { state: 'note_approved' })
        return step()
      },
      suggestions: async () => ({
        status: 'found',
        items: [{ statement_id: 3, status: 'found', suggestions: [{ ...MRI, suggested_codes: MRI.codes, codes: undefined }], needs_review: [] }],
      }),
      searchServices: (query) => {
        api.searchCalls.push(query)
        if (api.hold) return new Promise<SearchResult>((release) => gates.push({ query, release }))
        if (query === 'boom') return Promise.reject(new ApiFailure(422, 'invalid_request', ['q:string_too_short']))
        if (query === 'MRI knee' || query === '73721' || query === 'رنين الركبة') {
          return Promise.resolve({ status: 'found', matches: [MRI], candidates: [], excluded: [] })
        }
        if (query === 'mamm') return Promise.resolve({ status: 'candidates', matches: [], candidates: [MAMMO], excluded: [] })
        return Promise.resolve(none)
      },
      service: async (id) => {
        if (id === MRI.service_id) return structuredClone(MRI)
        if (id === MAMMO.service_id) return { ...MAMMO, requires_doctor_selection: undefined, codes: [{ authority: 'MOH', code: '77063', verification_status: 'unverified' as const }] }
        throw new ApiFailure(404, 'unknown_service')
      },
      createReferral: async (_id, body) => {
        api.referralCalls.push({ service_id: body.service_id, needs_form17: body.needs_form17 })
        if (typeof body.needs_form17 !== 'boolean') throw refuse('form17_answer_required')
        enc!.referral = {
          doctor_approved: true,
          service: { service_id: MRI.service_id, name: MRI.name, codes: [{ authority: 'moh', code: '73721', verification_status: 'unverified' }], locations: [{ name: 'اسأل السكرتيرة', languages: [] }] },
          needs_form17: body.needs_form17,
          handoff_type: body.needs_form17 ? 3 : 1,
          next_step: body.needs_form17 ? 'secretary' : 'referral_ready',
          required_actions: body.needs_form17 ? ['اطلب نموذج 17 من السكرتيرة'] : undefined,
          patient_card: { where_to_book: 'اسأل السكرتيرة', how_much: 'اسأل السكرتيرة' },
        }
        enc!.state = 'referral_ready'
        return step()
      },
      complete: async () => {
        enc!.state = 'completed'
        return step()
      },
      audit: async () => ({
        events: [
          { id: 1, ts: '2026-12-29T10:00:00Z', encounter_id: 'enc_test', stage: 'orchestrator', event_type: 'consent_recorded', actor: 'D-4173', details: {}, source_ids: [] },
          { id: 2, ts: '2026-12-29T10:00:05Z', encounter_id: 'enc_test', stage: 'review', event_type: 'suggestion_reviewed', actor: 'D-4173', details: { decision: 'rejected' }, source_ids: [] },
          { id: 3, ts: '2026-12-29T10:00:09Z', encounter_id: 'enc_test', stage: 'x', event_type: 'brand_new_event', actor: 'system', details: {}, source_ids: [] },
        ],
      }),
      verifyAudit: async () => ({ ok: true, checked: 3, broken_at: null, reason: null }),
    } satisfies ApiClient,
  }
  // Spy so the tests can assert exact calls without changing behaviour.
  for (const name of Object.keys(api.client) as (keyof typeof api.client)[]) vi.spyOn(api.client, name)
  return api
}
