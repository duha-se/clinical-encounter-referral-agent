import { createContext, useContext, useLayoutEffect, useState, type ReactNode } from 'react'
import { languages, translations, type Key, type Lang } from './translations'

interface I18n {
  lang: Lang
  locale: string
  setLang: (lang: Lang) => void
  t: (key: Key) => string
}

const Context = createContext<I18n | null>(null)

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLang] = useState<Lang>('ar')
  const { dir, locale } = languages.find((l) => l.code === lang)!

  useLayoutEffect(() => {
    document.documentElement.lang = lang
    document.documentElement.dir = dir
    document.title = translations[lang].appName
  }, [lang, dir])

  const t = (key: Key) => translations[lang][key]
  return <Context.Provider value={{ lang, locale, setLang, t }}>{children}</Context.Provider>
}

export function useI18n(): I18n {
  const value = useContext(Context)
  if (!value) throw new Error('useI18n must be used inside I18nProvider')
  return value
}
