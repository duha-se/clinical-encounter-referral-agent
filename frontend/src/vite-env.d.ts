/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "1" runs the offline preview (in-memory DemoStore, no API). */
  readonly VITE_USE_DEMO?: string
  readonly VITE_API_URL?: string
  /** Optional shared secret (RAFIQ_API_TOKEN). It is visible to anyone who can open the page. */
  readonly VITE_API_TOKEN?: string
  /** The doctor's label recorded in the audit log. It is a label, not a login. */
  readonly VITE_DOCTOR_ID?: string
}
