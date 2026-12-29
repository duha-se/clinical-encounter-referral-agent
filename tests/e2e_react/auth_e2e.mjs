// Browser test of both sign-in methods against the REAL backend (tests/e2e_react/serve_auth.py): registration with
// email + password, the emailed confirmation link, clinical access granted by the admin command, password reset by
// email, Continue with Google through the local OpenID provider (account chooser page, code + PKCE, RS256 ID token),
// no automatic linking to an existing account, linking after password confirmation, cancel at the provider.
// Headless Chrome over the DevTools protocol (Node >= 22). Run from the repository root:
//
//   node tests/e2e_react/auth_e2e.mjs --url http://127.0.0.1:8010/ --lang ar --outbox <dir> --app-db <db> \
//        --python ../rafiq-preview/.venv-diarization/bin/python
import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { admin, linkIn, mails, waitMail } from './accounts.mjs'

const argv = process.argv.slice(2)
const arg = (n, d) => { const i = argv.indexOf(n); return i >= 0 ? argv[i + 1] : d }
const BASE = arg('--url', 'http://127.0.0.1:8010/')
const UI = arg('--lang', 'en')
const OUTBOX = arg('--outbox')
const APP_DB = arg('--app-db')
const PYTHON = arg('--python', 'python3')
const OUT = arg('--out', join(tmpdir(), 'rafiq_e2e'))
const NAME = arg('--name', `auth_${UI}`)
const CHROME = arg('--chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
mkdirSync(OUT, { recursive: true })
const ORIGIN = new URL(BASE).origin

const results = []
const record = (ok, name, detail = '') => {
  results.push({ ok: !!ok, name, detail: String(detail) })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ' | ' + detail : ''}`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// ------------------------------------------------------------------ Chrome
const port = 9300 + Math.floor(Math.random() * 500)
const profile = mkdtempSync(join(tmpdir(), 'rafiq_auth_chrome_'))
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, '--no-first-run',
  '--window-size=1280,900', 'about:blank'], { stdio: 'ignore' })
process.on('exit', () => chrome.kill())
let ws
for (let i = 0; i < 60 && !ws; i++) {
  try { ws = (await (await fetch(`http://127.0.0.1:${port}/json/version`)).json()).webSocketDebuggerUrl } catch { await sleep(200) }
}
const sock = new WebSocket(ws)
await new Promise((r) => (sock.onopen = r))
let seq = 0
const pending = new Map()
const consoleErrors = []
sock.onmessage = (e) => {
  const m = JSON.parse(e.data)
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id) }
  if (m.method === 'Runtime.exceptionThrown') consoleErrors.push(m.params.exceptionDetails?.exception?.description?.slice(0, 200))
  if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') consoleErrors.push(m.params.args?.map((a) => a.value).join(' ').slice(0, 200))
}
const cdp = (method, params = {}, sessionId) => new Promise((res, rej) => {
  const id = ++seq
  pending.set(id, (m) => (m.error ? rej(new Error(`${method}: ${m.error.message}`)) : res(m.result)))
  sock.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }))
})
async function openPage() {
  const ctx = (await cdp('Target.createBrowserContext')).browserContextId  // a fresh browser: no cookies
  const { targetId } = await cdp('Target.createTarget', { url: 'about:blank', browserContextId: ctx })
  const { sessionId } = await cdp('Target.attachToTarget', { targetId, flatten: true })
  const page = {
    send: (m, p) => cdp(m, p, sessionId),
    async eval(expr) {
      const r = await cdp('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId)
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || 'evaluate failed')
      return r.result.value
    },
  }
  await page.send('Page.enable')
  await page.send('Runtime.enable')
  return page
}
async function waitFor(page, expr, ms = 15000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    try { if (await page.eval(`!!(${expr})`)) return true } catch {}
    await sleep(150)
  }
  return false
}
const q = (sel) => `document.querySelector(${JSON.stringify(sel)})`
const has = (sel) => `${q(sel)}`
const textHas = (s) => `document.body && document.body.innerText.includes(${JSON.stringify(s)})`
async function navigate(page, url) {
  await page.send('Page.navigate', { url })
  await sleep(300)
  await waitFor(page, "document.readyState === 'complete'", 10000)
}
async function click(page, sel) {
  const ok = await page.eval(`(() => { const e = ${q(sel)}; if (!e || e.disabled) return false; e.scrollIntoView({block:'center'}); e.click(); return true })()`)
  await sleep(250)
  return ok
}
async function type(page, sel, value) {
  return page.eval(`(() => { const e = ${q(sel)}; if (!e) return false;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(e, ${JSON.stringify(value)});
    e.dispatchEvent(new Event('input', { bubbles: true })); return true })()`)
}
async function shot(page, name) {
  const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(join(OUT, `${NAME}_${name}.png`), Buffer.from(data, 'base64'))
}
const api = (page, method, path, body) => page.eval(`fetch('/api${path}', { method: '${method}', headers: { 'Content-Type': 'application/json', 'X-Rafiq-CSRF': '-' }, ${body ? `body: ${JSON.stringify(JSON.stringify(body))},` : ''} credentials: 'same-origin' }).then(async (r) => ({ status: r.status, body: await r.json().catch(() => null) }))`)
async function setLanguage(page) {
  await page.eval(`[...document.querySelectorAll('button[aria-pressed]')].find((b) => b.lang === '${UI}')?.click()`)
  await waitFor(page, `document.documentElement.lang === '${UI}'`, 3000)
}

const stamp = Date.now() % 1_000_000
const PASS1 = 'synthetic e2e pass 2026'
const PASS2 = 'a new synthetic pass 77'
const emailA = `amal.${UI}.${stamp}@clinic.test`   // email + password account
const emailG = `google.${UI}.${stamp}@clinic.test`  // Google-only account
const SUBJECT = { ar: 'تأكيد بريدك الإلكتروني في رفيق', he: 'אישור כתובת הדוא״ל שלך ברפיק', en: 'Confirm your Rafiq email address' }[UI]
const RESET_SUBJECT = { ar: 'إعادة تعيين كلمة مرور رفيق', he: 'איפוס הסיסמה שלך ברפיק', en: 'Reset your Rafiq password' }[UI]

async function signIn(page, email, password) {
  await navigate(page, 'about:blank')  // a fresh load of the sign-in page
  await navigate(page, `${ORIGIN}/#/signin`)
  await waitFor(page, has('[data-testid=auth-submit]'))
  await type(page, 'input[name=email]', email)
  await type(page, 'input[name=password]', password)
  await click(page, '[data-testid=auth-submit]')
}
async function signOut(page) {
  await page.eval(`[...document.querySelectorAll('button')].find((b) => b.querySelector('svg.lucide-log-out'))?.click()`)
  return waitFor(page, has('[data-testid=auth-submit]'), 8000)
}
async function sidebarRight(page) {
  const s = await page.eval(`(() => { const r = document.querySelector('[data-testid=sidebar]').getBoundingClientRect(); return { right: r.right, w: innerWidth } })()`)
  return Math.abs(s.right - s.w) < 2
}
async function google(page, email, name) {
  // through the real redirect chain: Rafiq -> provider's account chooser -> Rafiq callback -> app
  await waitFor(page, `${q('[data-testid=google-login], [data-testid=google-link]')} && !${q('[data-testid=google-login], [data-testid=google-link]')}.disabled`, 8000)
  await click(page, '[data-testid=google-login], [data-testid=google-link]')
  const atProvider = await waitFor(page, "document.getElementById('login_email')", 10000)
  const url = await page.eval('location.href')
  if (atProvider) {
    await type(page, '#login_email', email)
    await type(page, '#login_name', name)
    await page.eval("document.getElementById('approve').click()")
  }
  await waitFor(page, `location.origin === ${JSON.stringify(ORIGIN)} && document.readyState === 'complete'`, 10000)
  await sleep(800)
  return { atProvider, url }
}

// ================================================================== A. email + password
const page = await openPage()
await navigate(page, BASE)
await waitFor(page, has('[data-testid=auth-submit]'), 20000)
const APPROVAL = (await api(page, 'GET', '/auth/config')).body.clinical_approval_required !== false
console.log(`server policy: clinical approval ${APPROVAL ? 'required' : 'not required (academic version)'}`)
await setLanguage(page)
record(await page.eval(`!${q('[data-testid=sidebar]')}`), `${UI}: signed out, nothing clinical shown`)
await click(page, '[data-testid=auth-switch]')
record(await waitFor(page, has('input[name=password_confirm]')), 'registration form: full name, email, password, confirmation')
await type(page, 'input[name=full_name]', `Dr Amal ${UI}`)
await type(page, 'input[name=email]', emailA)
await type(page, 'input[name=password]', PASS1)
await type(page, 'input[name=password_confirm]', 'not the same 2026')
await click(page, '[data-testid=auth-submit]')
record(await waitFor(page, has('input[name=password_confirm][aria-invalid=true]'), 3000) && mails(OUTBOX, emailA).length === 0,
  'mismatched confirmation is shown at the field and nothing is sent')
await click(page, '[data-testid=toggle-password]')
record(await page.eval(`${q('input[name=password]')}.type === 'text'`), 'show password')
await click(page, '[data-testid=toggle-password]')
record(await page.eval(`${q('input[name=password]')}.type === 'password'`), 'hide password')
await type(page, 'input[name=password_confirm]', PASS1)
await shot(page, '1_register')
await click(page, '[data-testid=auth-submit]')
record(await waitFor(page, has('[data-testid=check-email]')), 'registration answers "check your email" and does not sign in')
const verifyMail = await waitMail(OUTBOX, emailA)
const verifyLink = linkIn(verifyMail, 'verify')
record(verifyLink && verifyMail.subject === SUBJECT, 'confirmation email delivered over SMTP in the UI language', verifyMail?.subject)
record(verifyMail && !verifyMail.raw.includes(PASS1), 'the email does not contain the password')
await signIn(page, emailA, PASS1)
record(await waitFor(page, has('[data-testid=resend]'), 5000), 'sign-in before confirming the email is refused, with "send again"')
await navigate(page, verifyLink)
record(await waitFor(page, has('[data-testid=verified]')), 'confirmation link opened: email confirmed')
record(!(await page.eval('location.href')).includes(verifyLink.split('/').pop()), 'the one-time token is removed from the address bar')
await navigate(page, 'about:blank')  // opened again from the email: a fresh page
await navigate(page, verifyLink)
await sleep(1500)
record(await page.eval(`!${q('[data-testid=verified]')}`) && await page.eval(`!!document.querySelector('[role=alert]')`), 'the same link a second time is refused')
await signIn(page, emailA, PASS1)
if (APPROVAL) {
  record(await waitFor(page, has('[data-testid=pending]')), 'signed in, but no clinical access yet (pending page)')
  const blocked = await api(page, 'GET', '/visits')
  record(blocked.status === 403 && blocked.body?.error === 'clinician_not_approved', 'the API refuses clinical data without clinical access', blocked.status)
  await shot(page, '2_pending')
  const granted = admin(PYTHON, APP_DB, 'approve', emailA)
  await click(page, '[data-testid=pending-check]')
  record(await waitFor(page, has('[data-testid=sidebar]')), 'after the admin grants access: the app opens', granted.trim())
} else {
  record(await waitFor(page, has('[data-testid=sidebar]')) && await page.eval(`!${q('[data-testid=pending]')}`),
    'academic version: the confirmed account opens the app at once (no waiting page, no admin step)')
  const open = await api(page, 'GET', '/visits')
  record(open.status === 200, 'the API gives the confirmed account its clinical data', open.status)
}
record(await sidebarRight(page), 'sidebar on the right')
record(await page.eval(`${q('[data-testid=doctor-email]')}.textContent`) === emailA, 'the header shows the signed-in email')
const me = await api(page, 'GET', '/auth/me')
const clinicianA = me.body.doctor.username
record(/^dr-[0-9a-f]{10}$/.test(clinicianA) && !clinicianA.includes('@'), 'clinician id for the audit log is not the email', clinicianA)
record(await signOut(page), 'sign out')

// ================================================================== B. forgot password
await click(page, '[data-testid=forgot]')
await waitFor(page, has('[data-testid=forgot-submit]'))
await type(page, 'input[name=email]', `nobody.${stamp}@clinic.test`)
await click(page, '[data-testid=forgot-submit]')
const unknownShown = await waitFor(page, has('[data-testid=check-email]'))
await navigate(page, 'about:blank')
await navigate(page, `${ORIGIN}/#/forgot`)
await waitFor(page, has('[data-testid=forgot-submit]'))
await type(page, 'input[name=email]', emailA)
await click(page, '[data-testid=forgot-submit]')
record(unknownShown && await waitFor(page, has('[data-testid=check-email]')), 'forgot password: the same answer for a known and an unknown address')
const resetMail = await waitMail(OUTBOX, emailA, 2)
const resetLink = linkIn(resetMail, 'reset')
record(resetLink && resetMail.subject === RESET_SUBJECT && mails(OUTBOX, `nobody.${stamp}@clinic.test`).length === 0,
  'reset email delivered to the account only', resetMail?.subject)
await navigate(page, 'about:blank')
await navigate(page, resetLink)
await waitFor(page, has('[data-testid=reset-submit]'))
await type(page, 'input[name=password]', 'aaaaaaaaaaaa')
await type(page, 'input[name=password_confirm]', 'aaaaaaaaaaaa')
await click(page, '[data-testid=reset-submit]')
record(await waitFor(page, "document.querySelector('[role=alert]')", 5000), 'a weak new password is refused')
await type(page, 'input[name=password]', PASS2)
await type(page, 'input[name=password_confirm]', PASS2)
await click(page, '[data-testid=reset-submit]')
record(await waitFor(page, has('[data-testid=reset-done]')), 'new password saved')
await signIn(page, emailA, PASS1)
await sleep(1200)
record(await page.eval(`!${q('[data-testid=sidebar]')}`), 'the old password no longer works')
await signIn(page, emailA, PASS2)
record(await waitFor(page, has('[data-testid=sidebar]')), 'the new password works')
await signOut(page)

// ================================================================== C. Continue with Google: a new doctor
const g1 = await google(page, emailG, `Dr Google ${UI}`)
const scope = new URL(g1.url).searchParams
record(g1.atProvider, 'Continue with Google goes to the provider')
record(scope.get('scope') === 'openid email profile' && scope.get('code_challenge_method') === 'S256' && scope.get('state') && scope.get('nonce'),
  'only openid email profile is requested, with PKCE, state and nonce', scope.get('scope'))
if (APPROVAL) {
  record(await waitFor(page, has('[data-testid=pending]')), 'new Google account: signed in, but no clinical access')
  await shot(page, '3_google_pending')
  admin(PYTHON, APP_DB, 'approve', emailG)
  await click(page, '[data-testid=pending-check]')
  record(await waitFor(page, has('[data-testid=sidebar]')), 'Google account with granted access opens the app')
} else {
  record(await waitFor(page, has('[data-testid=sidebar]')) && await page.eval(`!${q('[data-testid=pending]')}`)
    && await page.eval("!!document.querySelector('[role=status]')"), 'academic version: the new Google account opens the app at once, with the "created" notice')
  await shot(page, '3_google_open')
}
await navigate(page, `${ORIGIN}/#/account`)
record(await waitFor(page, has('[data-testid=google-status]')) &&
  (await api(page, 'GET', '/auth/me')).body.doctor.google_linked, 'account page: Google linked')
const clinicianG = (await api(page, 'GET', '/auth/me')).body.doctor.username
await signOut(page)
await google(page, emailG, `Dr Google ${UI}`)
const again = await api(page, 'GET', '/auth/me')
record(again.body?.doctor?.username === clinicianG, 'Google again: the same Rafiq account (no duplicate)')
await signOut(page)

// ================================================================== D. existing password account + Google
await google(page, emailA, `Somebody ${UI}`)
const noSession = await api(page, 'GET', '/auth/me')
record(noSession.status === 401 && await waitFor(page, "location.hash.startsWith('#/signin') && document.querySelector('[role=alert]')", 5000),
  'Google with the email of an existing account: refused, explained, not linked', noSession.status)
await shot(page, '4_link_required')
await signIn(page, emailA, PASS2)
await waitFor(page, has('[data-testid=sidebar]'))
await navigate(page, `${ORIGIN}/#/account`)
await waitFor(page, has('input[name=current_password]'))
await type(page, 'input[name=current_password]', 'wrong password 1234')
await google(page, emailA, 'x')
record(await page.eval(`!!document.querySelector('[role=alert]')`) && !(await api(page, 'GET', '/auth/me')).body.doctor.google_linked,
  'linking with a wrong Rafiq password is refused')
await type(page, 'input[name=current_password]', PASS2)
const link = await google(page, emailA, `Dr Amal ${UI}`)
const linked = await api(page, 'GET', '/auth/me')
record(link.atProvider && linked.body?.doctor?.google_linked && linked.body.doctor.username === clinicianA,
  'linked after confirming the password', linked.body?.doctor?.username)
await shot(page, '5_linked')
await signOut(page)
await google(page, emailA, `Dr Amal ${UI}`)
const viaGoogle = await api(page, 'GET', '/auth/me')
record(viaGoogle.body?.doctor?.username === clinicianA && await waitFor(page, has('[data-testid=sidebar]')), 'the linked account signs in with Google')
await signOut(page)

// ================================================================== E. cancel at the provider
await waitFor(page, has('[data-testid=google-login]'))
await click(page, '[data-testid=google-login]')
await waitFor(page, "document.getElementById('deny')", 10000)
await page.eval("document.getElementById('deny').click()")
await waitFor(page, `location.origin === ${JSON.stringify(ORIGIN)}`, 10000)
record(await waitFor(page, "document.querySelector('[role=alert]')", 5000) && (await api(page, 'GET', '/auth/me')).status === 401,
  'cancel at the provider: told, not signed in')

record(consoleErrors.length === 0, 'no browser console errors', consoleErrors.slice(0, 3).join(' | '))
const failed = results.filter((r) => !r.ok).length
writeFileSync(join(OUT, `${NAME}.json`), JSON.stringify({ ui: UI, results }, null, 1))
console.log(`${NAME}: ${results.length - failed}/${results.length} passed`)
chrome.kill()
process.exit(failed ? 1 : 0)
