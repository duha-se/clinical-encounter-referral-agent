import { CircleAlert, CircleCheck, Info, LoaderCircle, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'

const tones = {
  error: 'border-terracotta/50 bg-amber-soft text-terracotta',
  warning: 'border-amber-line bg-amber-soft text-amber-ink',
  success: 'border-sage bg-sage-soft text-olive-dark',
  info: 'border-oat bg-ivory text-espresso',
}
const icons = { error: CircleAlert, warning: TriangleAlert, success: CircleCheck, info: Info }

export function Alert({ tone = 'info', title, children }: { tone?: keyof typeof tones; title?: string; children?: ReactNode }) {
  const Icon = icons[tone]
  return (
    <div role={tone === 'error' || tone === 'warning' ? 'alert' : 'status'} className={`flex items-start gap-3 rounded-xl border p-3 ${tones[tone]}`}>
      <Icon aria-hidden className="mt-0.5 size-5 shrink-0" />
      <div className="min-w-0 space-y-1">
        {title && <p className="font-bold">{title}</p>}
        {children && <div className="text-sm leading-relaxed">{children}</div>}
      </div>
    </div>
  )
}

export function Spinner({ label }: { label: string }) {
  return (
    <p role="status" className="flex items-center justify-center gap-2 py-8 text-muted">
      <LoaderCircle aria-hidden className="size-5 animate-spin" />
      {label}
    </p>
  )
}

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block space-y-1 font-semibold">
      <span>{label}</span>
      {children}
      {hint && <span className="block text-sm font-normal text-muted">{hint}</span>}
    </label>
  )
}

export const inputClass = 'block min-h-11 w-full rounded-lg border border-muted bg-white px-3 font-normal'

export const clock = (seconds: number) =>
  `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`

export const dateTime = (locale: string, epoch: number | string) =>
  new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(typeof epoch === 'number' ? epoch * 1000 : new Date(epoch))
