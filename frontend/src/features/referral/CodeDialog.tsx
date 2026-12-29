import { useEffect, useRef, type KeyboardEvent } from 'react'
import type { CatalogCode } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { useI18n } from '../../i18n/I18nProvider'
import type { Key } from '../../i18n/translations'
import { CodeStatus } from './ServiceBits'
import { authorityKey, codeFor } from './serviceView'

const AUTHORITIES = ['moh', 'clalit', 'hospital'] as const

/**
 * MOH, Clalit and hospital codes of one service. Only what the catalog holds is shown; an authority with no code
 * says "Awaiting data". Modal: focus moves in, Tab stays inside, Escape closes, focus returns to the opener.
 */
export function CodeDialog({ codes, onClose }: { codes: CatalogCode[]; onClose: () => void }) {
  const { t } = useI18n()
  const closeRef = useRef<HTMLButtonElement>(null)
  const boxRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null
    closeRef.current?.focus()
    return () => opener?.focus()
  }, [])

  const keyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') {
      event.stopPropagation()
      onClose()
    } else if (event.key === 'Tab') {
      const items = boxRef.current?.querySelectorAll<HTMLElement>('a[href], button:not([disabled])')
      if (!items || items.length === 0) return
      const first = items[0]
      const last = items[items.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
  }

  const known = new Set<string>(AUTHORITIES)
  const extra = [...new Set(codes.map((c) => c.authority.toLowerCase()))].filter((a) => !known.has(a))
  const rows = [...AUTHORITIES, ...extra]

  return (
    <div className="fixed inset-0 z-20 grid place-items-center bg-espresso/50 p-4" onKeyDown={keyDown}>
      <div
        ref={boxRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="code-dialog-title"
        className="max-h-full w-full max-w-2xl space-y-4 overflow-y-auto rounded-2xl bg-white p-5"
      >
        <h2 id="code-dialog-title" className="text-xl font-bold">{t('rfDialogTitle')}</h2>
        <table className="w-full text-start">
          <thead>
            <tr className="border-b border-oat">
              {(['rfAuthority', 'rfCode', 'rfStatus'] as const).map((key) => (
                <th key={key} scope="col" className="p-2 text-start">{t(key)}</th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-oat">
            {rows.map((authority) => {
              const code = codeFor(codes, authority)
              const key: Key | null = authorityKey(authority)
              return (
                <tr key={authority}>
                  <th scope="row" className="p-2 text-start font-semibold">{key ? t(key) : authority.toUpperCase()}</th>
                  {code ? (
                    <>
                      <td className="p-2"><bdi dir="ltr" className="font-semibold">{code.code}</bdi></td>
                      <td className="space-y-1 p-2">
                        <CodeStatus status={code.verification_status} />
                        {code.source_name && <span className="block text-sm text-muted">{t('rfSource')}: {code.source_name}</span>}
                      </td>
                    </>
                  ) : (
                    <td colSpan={2} className="p-2 text-muted">{t('rfAwaiting')}</td>
                  )}
                </tr>
              )
            })}
          </tbody>
        </table>
        <p className="text-sm text-muted">{t('rfCodeNote')}</p>
        <Button ref={closeRef} variant="primary" onClick={onClose}>{t('rfClose')}</Button>
      </div>
    </div>
  )
}
