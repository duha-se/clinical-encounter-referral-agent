import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'

export type Page = 'transcript' | 'draft'

const pageFromHash = (): Page => (window.location.hash === '#/transcript' ? 'transcript' : 'draft')

const Context = createContext<{ page: Page; navigate: (page: Page) => void } | null>(null)

/** Two screens, hash-based, so reload and the browser's Back button work without a router dependency. */
export function NavigationProvider({ children }: { children: ReactNode }) {
  const [page, setPage] = useState(pageFromHash)

  useEffect(() => {
    const sync = () => setPage(pageFromHash())
    window.addEventListener('popstate', sync)
    window.addEventListener('hashchange', sync)
    return () => {
      window.removeEventListener('popstate', sync)
      window.removeEventListener('hashchange', sync)
    }
  }, [])

  const navigate = useCallback((next: Page) => {
    window.history.pushState(null, '', `#/${next}`)
    setPage(next)
    document.getElementById('main')?.focus()
  }, [])

  return <Context.Provider value={{ page, navigate }}>{children}</Context.Provider>
}

export function useNavigation() {
  const value = useContext(Context)
  if (!value) throw new Error('useNavigation must be used inside NavigationProvider')
  return value
}
