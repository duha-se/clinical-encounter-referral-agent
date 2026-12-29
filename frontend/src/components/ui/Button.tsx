import type { ComponentProps } from 'react'

const variants = {
  primary: 'bg-olive text-white border-olive enabled:hover:bg-olive-dark disabled:border-oat disabled:bg-oat disabled:text-espresso/80',
  secondary: 'bg-white text-espresso border-sage enabled:hover:bg-sage-soft disabled:border-oat disabled:bg-oat disabled:text-espresso/80',
  approve: 'bg-olive-dark text-white border-olive-dark enabled:hover:bg-olive disabled:border-sage disabled:bg-sage-muted disabled:text-olive-dark',
}

type Props = ComponentProps<'button'> & { variant?: keyof typeof variants }

export function Button({ variant = 'secondary', className = '', type = 'button', ...props }: Props) {
  return (
    <button
      type={type}
      className={`inline-flex min-h-11 items-center justify-center gap-2 rounded-lg border px-5 py-2 font-semibold disabled:cursor-not-allowed ${variants[variant]} ${className}`}
      {...props}
    />
  )
}
