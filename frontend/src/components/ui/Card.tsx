import type { ComponentProps } from 'react'

export function Card({ className = '', ...props }: ComponentProps<'section'>) {
  return <section className={`rounded-2xl border border-oat bg-white p-4 sm:p-5 ${className}`} {...props} />
}
