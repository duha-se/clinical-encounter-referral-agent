import { Badge } from '../../components/ui/Badge'
import { useText, type TextKey } from '../text'

const tone = (phase: string) =>
  ['note_approved', 'referral_ready', 'completed', 'transcribed'].includes(phase) ? 'ok'
    : ['failed', 'withdrawn', 'cancelled', 'note_rejected'].includes(phase) ? 'rejected'
      : ['review', 'note_drafted', 'processing'].includes(phase) ? 'warning' : 'neutral'

export function PhaseBadge({ phase }: { phase: string }) {
  const { t } = useText()
  const key = `phase_${phase}` as TextKey
  return <Badge tone={tone(phase)}>{key.startsWith('phase_') && t(key) ? t(key) : phase}</Badge>
}
