import type { ReactNode } from 'react'
import { demoSections, demoVisit } from '../../fixtures/demoVisit'
import { VisitContext, type AuditRow, type Visit } from '../visit/visit'
import { DemoStoreProvider, useDemoStore } from './DemoStore'

/** Offline preview (VITE_USE_DEMO=1): the in-memory DemoStore behind the same interface as the API provider. */
function Adapter({ children }: { children: ReactNode }) {
  const store = useDemoStore()
  const visit: Visit = {
    mode: 'demo',
    doctorId: demoVisit.doctorId,
    busy: false,
    problem: null,
    dismissProblem: () => {},

    started: true,
    hasWork: store.events.length > 0 || Object.keys(store.drafts).length > 0,
    audioOptions: [],
    startVisit: async () => {
      store.startVisit()
      return true
    },

    segments: store.segments,
    drafts: store.drafts,
    setDraft: store.setDraft,
    changeSegment: async (id, change) => store.changeSegment(id, change),
    speakerEditable: true,
    transcriptChanged: store.transcriptChanged,

    hasDraft: true,
    noteInvalidated: false,
    draftStale: store.draftStale,
    sections: (lang) =>
      demoSections(lang).map((section) => ({
        ...section,
        statements: section.statements.map((s) => ({
          ...s,
          ...(store.edits[s.id] !== undefined && { text: store.edits[s.id], edited: true }),
          ...(store.decisions[s.id] && { review_status: store.decisions[s.id] }),
        })),
      })),
    draftNote: async () => {},
    selectedId: store.selectedId,
    setSelectedId: store.setSelectedId,
    editStatement: async (id, text, sourceIds) => store.editStatement(id, text, sourceIds),
    decide: async (id, status) => store.decide(id, status),
    approved: store.approved,
    approve: async () => store.approve(),

    client: null,
    encounterId: null,
    state: null,
    referral: null,
    createReferral: async () => false,
    completeWithoutReferral: async () => false,
    recordReferralPreview: store.recordReferralPreview,

    auditRows: store.events.map<AuditRow>((e) => ({ id: e.id, at: e.at, type: e.type, actor: e.actor, sourceIds: e.sourceIds })),
    chainOk: null,
    loadAudit: async () => {},
  }
  return <VisitContext.Provider value={visit}>{children}</VisitContext.Provider>
}

export function DemoVisitProvider({ children }: { children: ReactNode }) {
  return (
    <DemoStoreProvider>
      <Adapter>{children}</Adapter>
    </DemoStoreProvider>
  )
}
