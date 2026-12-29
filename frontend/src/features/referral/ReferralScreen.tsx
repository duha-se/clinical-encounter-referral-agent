import { useVisit } from '../visit/visit'
import { NoVisit } from '../visit/NoVisit'
import { ReferralFlow } from './ReferralFlow'
import { ReferralPreview } from './ReferralPreview'

/** Offline preview (VITE_USE_DEMO=1) shows the structure only; with the API the doctor's flow runs on real data. */
export function ReferralScreen() {
  const visit = useVisit()
  if (visit.mode === 'demo') return <ReferralPreview />
  return visit.started ? <ReferralFlow /> : <NoVisit />
}
