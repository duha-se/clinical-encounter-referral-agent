import { Search, UserPlus } from 'lucide-react'
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { api, ApiError } from '../api/client'
import type { Patient } from '../api/types'
import { go } from '../router'
import { PageTitle } from '../shell'
import { useText } from '../text'
import { Alert, dateTime, Field, inputClass, Spinner } from '../ui'

export function PatientsScreen() {
  const { t, locale, errorText } = useText()
  const [query, setQuery] = useState('')
  const [patients, setPatients] = useState<Patient[] | null>(null)
  const [error, setError] = useState('')
  const [adding, setAdding] = useState(false)

  const load = useCallback(async (q: string) => {
    setError('')
    try {
      setPatients((await api<{ patients: Patient[] }>('POST', '/patients/search', { query: q })).patients)
    } catch (e) {
      setError(errorText(e instanceof ApiError ? e.code : 'generic'))
    }
  }, [errorText])

  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void load('') }, [])

  return (
    <>
      <PageTitle title={t('patientsTitle')} note={t('patientsNote')}>
        <Button variant="primary" onClick={() => setAdding(!adding)} aria-expanded={adding} data-testid="new-patient">
          <UserPlus aria-hidden className="size-5" />
          {t('newPatient')}
        </Button>
      </PageTitle>
      {adding && <NewPatientForm onCreated={(p) => go({ name: 'patient', id: p.id })} onCancel={() => setAdding(false)} />}
      <Card className="space-y-4">
        <form role="search" className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void load(query) }}>
          <div className="min-w-56 flex-1">
            <Field label={t('search')}>
              <input type="search" data-testid="patient-search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t('searchPlaceholder')} maxLength={120} className={inputClass} />
            </Field>
          </div>
          <Button type="submit"><Search aria-hidden className="size-5" />{t('search')}</Button>
        </form>
        {error && <Alert tone="error">{error}</Alert>}
        {patients === null ? <Spinner label={t('loading')} /> : patients.length === 0 ? (
          <p className="py-6 text-center text-muted">{t('noPatients')}</p>
        ) : (
          <ul className="divide-y divide-oat rounded-xl border border-oat">
            {patients.map((p) => (
              <li key={p.id}>
                <button type="button" onClick={() => go({ name: 'patient', id: p.id })}
                  className="flex w-full flex-wrap items-center justify-between gap-2 p-3 text-start hover:bg-ivory">
                  <span>
                    <span dir="auto" className="block text-lg font-semibold">{p.full_name}</span>
                    <span className="text-sm text-muted">{t('fileNumber')}: <bdi dir="ltr">{p.file_number}</bdi>{p.birth_year ? ` · ${p.birth_year}` : ''}</span>
                  </span>
                  <span className="text-sm text-muted">
                    {t('visitsCount')}: {p.visits} · {t('lastVisit')}: {p.last_visit ? dateTime(locale, p.last_visit) : t('never')}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  )
}

function NewPatientForm({ onCreated, onCancel }: { onCreated: (p: Patient) => void; onCancel: () => void }) {
  const { t, lang, errorText } = useText()
  const [form, setForm] = useState({ full_name: '', file_number: '', birth_year: '', sex: '', language: lang })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value })

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      onCreated(await api<Patient>('POST', '/patients', {
        full_name: form.full_name, file_number: form.file_number.trim(),
        birth_year: form.birth_year ? Number(form.birth_year) : null, sex: form.sex || null, language: form.language,
      }))
    } catch (e) {
      setError(errorText(e instanceof ApiError ? e.code : 'generic'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card aria-labelledby="new-patient">
      <h2 id="new-patient" className="mb-3 text-xl font-bold">{t('newPatient')}</h2>
      <form onSubmit={submit} className="grid gap-4 sm:grid-cols-2">
        <Field label={t('fullName')}><input data-testid="patient-name" required minLength={2} maxLength={120} value={form.full_name} onChange={set('full_name')} className={inputClass} /></Field>
        <Field label={t('fileNumber')}><input data-testid="patient-file" required dir="ltr" maxLength={32} pattern="[A-Za-z0-9][A-Za-z0-9_\-]*" value={form.file_number} onChange={set('file_number')} className={inputClass} /></Field>
        <Field label={t('birthYear')}><input type="number" min={1900} max={2100} value={form.birth_year} onChange={set('birth_year')} className={inputClass} /></Field>
        <Field label={t('sex')}>
          <select value={form.sex} onChange={set('sex')} className={inputClass}>
            <option value="">{t('notStated')}</option>
            <option value="female">{t('sexFemale')}</option>
            <option value="male">{t('sexMale')}</option>
            <option value="other">{t('sexOther')}</option>
          </select>
        </Field>
        <Field label={t('preferredLanguage')}>
          <select value={form.language} onChange={set('language')} className={inputClass}>
            <option value="ar">{t('langAr')}</option>
            <option value="he">{t('langHe')}</option>
            <option value="en">{t('langEn')}</option>
          </select>
        </Field>
        <div className="flex flex-wrap items-end gap-3 sm:col-span-2">
          {error && <div className="w-full"><Alert tone="error">{error}</Alert></div>}
          <Button type="submit" variant="primary" disabled={busy} data-testid="patient-create">{t('createPatient')}</Button>
          <Button onClick={onCancel}>{t('cancel')}</Button>
        </div>
      </form>
    </Card>
  )
}
