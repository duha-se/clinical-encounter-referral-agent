import { useI18n } from '../../i18n/I18nProvider'

/** compact: the mark only (the collapsed sidebar); the name stays for screen readers. */
export function Logo({ compact = false }: { compact?: boolean }) {
  const { t, lang } = useI18n()
  return (
    <div className="flex items-center gap-3">
      <svg viewBox="0 0 48 36" className="h-7 w-10 md:h-9 md:w-12" fill="none" strokeWidth="6" strokeLinecap="round" aria-hidden="true">
        <g stroke="currentColor">
          <path d="M5 32V22a9 9 0 0 1 18 0v10" />
        </g>
        <path d="M25 32V22a9 9 0 0 1 18 0v10" stroke="var(--color-sage)" />
        <circle cx="14" cy="6" r="5" fill="currentColor" />
        <circle cx="34" cy="6" r="5" fill="var(--color-sage)" />
      </svg>
      <span className={`${compact ? 'md:sr-only' : ''} text-3xl font-bold ${lang === 'ar' ? 'font-ruqaa' : 'font-wordmark'}`}>{t('appName')}</span>
    </div>
  )
}
