import type { LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'

const tones = {
  ok: 'bg-sage-soft text-olive-dark',
  warning: 'bg-amber-soft text-amber-ink',
  rejected: 'bg-amber-soft text-terracotta',
  neutral: 'bg-oat/50 text-espresso',
}

export function Badge({ tone = 'neutral', icon: Icon, children }: { tone?: keyof typeof tones; icon?: LucideIcon; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-sm font-semibold ${tones[tone]}`}>
      {Icon && <Icon aria-hidden className="size-4 shrink-0" />}
      {children}
    </span>
  )
}
