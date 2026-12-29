import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiFailure, type ApiClient } from '../../api/client'
import type { AuditEvent, Encounter, StepResponse } from '../../api/types'
import type { ReviewStatus } from '../../domain/types'
import { VisitContext, type AuditRow, type Problem, type SegmentChange, type SegmentDraft, type Visit } from './visit'

export const DOCTOR_ID = import.meta.env.VITE_DOCTOR_ID || 'D-4173'

function toProblem(error: unknown): Problem {
  if (error instanceof ApiFailure) return { code: error.code, reasons: error.reasons }
  return { code: 'unexpected_error', reasons: [] }
}

/** Audit event -> a code the log screen can translate. A suggestion decision keeps its outcome. */
function auditType(e: AuditEvent): string {
  const decision = e.details?.decision
  return e.event_type === 'suggestion_reviewed' && typeof decision === 'string' ? `suggestion_${decision}` : e.event_type
}

/** The visit lives on the server. This provider only asks, shows the answer, and reports the refusal. */
export function ApiVisitProvider({ client, children }: { client: ApiClient; children: ReactNode }) {
  const [encounter, setEncounter] = useState<Encounter | null>(null)
  const [drafts, setDrafts] = useState<Record<number, SegmentDraft>>({})
  const [selectedId, setSelectedId] = useState(1)
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<Problem | null>(null)
  const [noteInvalidated, setNoteInvalidated] = useState(false)
  const [transcriptChanged, setTranscriptChanged] = useState(false)
  const [audioOptions, setAudioOptions] = useState<{ id: string; name: string }[]>([])
  const [auditRows, setAuditRows] = useState<AuditRow[]>([])
  const [chainOk, setChainOk] = useState<boolean | null>(null)
  const encounterRef = useRef<Encounter | null>(null)
  encounterRef.current = encounter

  useEffect(() => {
    let live = true
    client.demoAudio().then(
      (list) => live && setAudioOptions(list),
      (error) => live && setProblem(toProblem(error)),
    )
    return () => {
      live = false
    }
  }, [client])

  /** Runs one request: busy flag, and any refusal becomes ``problem``. Returns undefined on failure. */
  const act = useCallback(async <T,>(request: () => Promise<T>): Promise<T | undefined> => {
    setBusy(true)
    setProblem(null)
    try {
      return await request()
    } catch (error) {
      setProblem(toProblem(error))
      return undefined
    } finally {
      setBusy(false)
    }
  }, [])

  const step = useCallback(
    async (request: (id: string) => Promise<StepResponse>): Promise<StepResponse | undefined> => {
      const current = encounterRef.current
      if (!current) return undefined
      const response = await act(() => request(current.encounter_id))
      if (response) {
        setEncounter(response.encounter)
        if (response.note_invalidated) setNoteInvalidated(true)
      }
      return response
    },
    [act],
  )

  const visit = useMemo<Visit>(() => {
    const segments = encounter?.transcript?.segments ?? []
    const note = encounter?.note ?? null
    return {
      mode: 'api',
      doctorId: DOCTOR_ID,
      busy,
      problem,
      dismissProblem: () => setProblem(null),

      started: encounter !== null,
      hasWork: encounter !== null,
      audioOptions,
      startVisit: async (audioId) => {
        const id = audioId ?? audioOptions[0]?.id
        if (!id) {
          setProblem({ code: 'no_audio_available', reasons: [] })
          return false
        }
        const response = await act(() => client.startVisit({ audio_id: id, consent: true, recorded_by: DOCTOR_ID }))
        if (!response) return false
        setEncounter(response.encounter)
        setDrafts({})
        setSelectedId(1)
        setNoteInvalidated(false)
        setTranscriptChanged(false)
        setAuditRows([])
        setChainOk(null)
        return true
      },

      segments: () => segments,
      drafts,
      setDraft: (id, draft) =>
        setDrafts((current) => {
          const next = { ...current }
          if (draft) next[id] = draft
          else delete next[id]
          return next
        }),
      // Speaker changes have no server call in this version: the control is read-only.
      speakerEditable: false,
      transcriptChanged,
      changeSegment: async (id: number, change: SegmentChange) => {
        const current = segments.find((s) => s.id === id)
        if (!current || (change.text === undefined && change.corrected !== true)) return
        const response = await step((enc) => client.correctSegment(enc, id, change.text ?? current.text, DOCTOR_ID))
        if (response && change.text !== undefined) setTranscriptChanged(true)
      },

      hasDraft: note !== null,
      noteInvalidated,
      draftStale: false,
      sections: () => note?.sections ?? [],
      draftNote: async () => {
        const response = await step((enc) => client.draftNote(enc))
        if (response) {
          setNoteInvalidated(false)
          setTranscriptChanged(false)
        }
      },
      selectedId,
      setSelectedId,
      editStatement: async (id, text) => {
        await step((enc) => client.editStatement(enc, id, text, DOCTOR_ID))
      },
      decide: async (id: number, status: ReviewStatus) => {
        if (status === 'pending') return
        await step((enc) => client.reviewSuggestion(enc, id, status, DOCTOR_ID))
      },
      approved: note?.status === 'approved',
      approve: async () => {
        await step((enc) => client.decideNote(enc, 'approved', DOCTOR_ID))
      },

      client,
      encounterId: encounter?.encounter_id ?? null,
      state: encounter?.state ?? null,
      referral: encounter?.referral ?? null,
      referralExtras: encounter?.referral_extras ?? null,
      createReferral: async (serviceId, needsForm17) =>
        (await step((enc) =>
          client.createReferral(enc, { service_id: serviceId, needs_form17: needsForm17, decided_by: DOCTOR_ID }),
        )) !== undefined,
      completeWithoutReferral: async () => (await step((enc) => client.complete(enc, DOCTOR_ID))) !== undefined,
      recordReferralPreview: () => {},

      auditRows,
      chainOk,
      loadAudit: async () => {
        const current = encounterRef.current
        if (!current) return
        const [events, chain] = await act(() => Promise.all([client.audit(current.encounter_id), client.verifyAudit()])) ?? []
        if (!events || !chain) return
        setAuditRows(events.events.map((e) => ({ id: e.id, at: new Date(e.ts), type: auditType(e), actor: e.actor, sourceIds: e.source_ids })))
        setChainOk(chain.ok)
      },
    }
  }, [act, audioOptions, busy, chainOk, client, drafts, encounter, auditRows, noteInvalidated, problem, selectedId, step, transcriptChanged])

  return <VisitContext.Provider value={visit}>{children}</VisitContext.Provider>
}
