import type { CatalogCode, CatalogService, ServiceNames } from '../../api/types'
import type { Key } from '../../i18n/translations'
import type { Lang } from '../../i18n/translations'

export const otherLangs = (lang: Lang): Lang[] => (['ar', 'he', 'en'] as const).filter((l) => l !== lang)

export const nameIn = (names: ServiceNames | undefined, lang: Lang) => names?.[lang] ?? ''

/** All codes the catalog gave for this service (a partial-typing candidate has none until it is chosen). */
export const codesOf = (service: Pick<CatalogService, 'codes' | 'suggested_codes'>): CatalogCode[] =>
  service.codes ?? service.suggested_codes ?? []

export const codeFor = (codes: CatalogCode[], authority: string) =>
  codes.find((c) => c.authority.toLowerCase() === authority.toLowerCase())

export const categoryKey = (category: string): Key | null =>
  category === 'imaging' ? 'rfCatImaging' : category === 'procedure' ? 'rfCatProcedure' : null

export const authorityKey = (authority: string): Key | null => {
  switch (authority.toLowerCase()) {
    case 'moh':
      return 'rfMoh'
    case 'clalit':
      return 'rfClalit'
    case 'hospital':
      return 'rfHospital'
    default:
      return null
  }
}
