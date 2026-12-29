import type { ReactNode } from 'react'

export function PageHeader({ title, note, children }: { title: string; note: string; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="text-3xl font-bold">{title}</h1>
        <p className="text-muted">{note}</p>
      </div>
      {children}
    </div>
  )
}
