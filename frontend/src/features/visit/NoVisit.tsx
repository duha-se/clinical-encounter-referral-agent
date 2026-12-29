import { Card } from '../../components/ui/Card'
import { Button } from '../../components/ui/Button'
import { useI18n } from '../../i18n/I18nProvider'
import { useNavigation } from '../../navigation/Navigation'

/** API mode: every screen after "New visit" needs a visit that the server has opened with consent. */
export function NoVisit() {
  const { t } = useI18n()
  const { navigate } = useNavigation()
  return (
    <Card className="space-y-3">
      <h1 className="text-2xl font-bold">{t('noVisitTitle')}</h1>
      <p>{t('noVisitText')}</p>
      <Button variant="primary" onClick={() => navigate('new')}>{t('goNewVisit')}</Button>
    </Card>
  )
}
