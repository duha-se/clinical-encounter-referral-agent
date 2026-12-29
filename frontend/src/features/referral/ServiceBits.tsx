import { Check, TriangleAlert } from 'lucide-react'
import type { CatalogCode, CatalogService, ServiceNames } from '../../api/types'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { useI18n } from '../../i18n/I18nProvider'
import { categoryKey, codeFor, codesOf, nameIn, otherLangs } from './serviceView'

/** The name in the interface language first, then the other two, each with its own language and direction. */
export function ServiceNamesView({ names }: { names: ServiceNames }) {
  const { lang } = useI18n()
  return (
    <span className="block">
      <span lang={lang} dir="auto" className="block text-lg font-bold">{nameIn(names, lang)}</span>
      {otherLangs(lang).map((l) => (
        <span key={l} lang={l} dir="auto" className="block text-sm text-muted">{nameIn(names, l)}</span>
      ))}
    </span>
  )
}

export function CodeStatus({ status }: { status?: CatalogCode['verification_status'] }) {
  const { t } = useI18n()
  if (status === 'verified') return <Badge tone="ok" icon={Check}>{t('rfVerified')}</Badge>
  if (status === 'illustrative') return <Badge>{t('rfIllustrative')}</Badge>
  return <Badge tone="warning" icon={TriangleAlert}>{t('rfUnverified')}</Badge>
}

export function CategoryText({ category }: { category: string }) {
  const { t } = useI18n()
  const key = categoryKey(category)
  return <>{key ? t(key) : category}</>
}

/** Category, MOH code with its verification badge, and the partial-match warning. */
export function ServiceSummary({ service }: { service: CatalogService }) {
  const { t } = useI18n()
  const moh = codeFor(codesOf(service), 'moh')
  return (
    <span className="flex flex-wrap items-center gap-2 text-sm">
      <Badge><span>{t('rfCategory')}: <CategoryText category={service.category} /></span></Badge>
      {moh ? (
        <>
          <span>{t('rfMohCode')}: <bdi dir="ltr" className="font-semibold">{moh.code}</bdi></span>
          <CodeStatus status={moh.verification_status} />
        </>
      ) : (
        <span className="text-muted">{t('rfMohCode')}: {t('rfNoCode')}</span>
      )}
      {service.requires_doctor_selection && <Badge tone="warning">{t('rfPartial')}</Badge>}
    </span>
  )
}

/** One catalog service: names, category, MOH code with its verification badge, and the Choose button. */
export function ServiceCard({
  service,
  chosen,
  onChoose,
}: {
  service: CatalogService
  chosen: boolean
  onChoose: (service: CatalogService) => void
}) {
  const { t, lang } = useI18n()
  return (
    <li className="space-y-2 rounded-xl border border-oat p-3">
      <ServiceNamesView names={service.name} />
      <ServiceSummary service={service} />
      <Button
        variant={chosen ? 'primary' : 'secondary'}
        aria-pressed={chosen}
        aria-label={`${t(chosen ? 'rfChosen' : 'rfChoose')}: ${nameIn(service.name, lang)}`}
        onClick={() => onChoose(service)}
      >
        {chosen && <Check aria-hidden className="size-5" />}
        {t(chosen ? 'rfChosen' : 'rfChoose')}
      </Button>
    </li>
  )
}
