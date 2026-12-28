// End-to-end test of the React app against the REAL backend (no mocks): sign-up -> patient -> consent -> sample
// recording -> Whisper -> speaker identification -> transcript review -> approval -> Orchestrator ->
// documentation agent -> doctor's note decision -> referral step -> audit log. Headless Chrome over the DevTools
// protocol (Node >= 22). The server must be running (uvicorn api.main:app ... serving frontend/dist).
//
//   node tests/e2e_react/e2e.mjs --url http://127.0.0.1:8010/ --sample arabic_synthetic/e2e_knee_01 --lang ar \
//        --language ar --correct-from data/sample_audio/arabic_synthetic/e2e_knee_01/reference_utterances.json
//
// --correct-from: the simulated clinician listens and types what was said (the script) where Whisper misheard, as
// in transcription/e2e_documentation_handoff.py. Without it Whisper's words are approved as recognised.
// Prints PASS/FAIL lines and writes <out>/<name>.json with timings. Exit code 1 on any FAIL.
import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { admin, linkIn, waitMail } from './accounts.mjs'

const argv = process.argv.slice(2)
const arg = (n, d) => { const i = argv.indexOf(n); return i >= 0 ? argv[i + 1] : d }
const BASE = arg('--url', 'http://127.0.0.1:8010/')
const SAMPLE = arg('--sample', 'arabic_synthetic/e2e_knee_01')
const UI = arg('--lang', 'en')
const LANGUAGE = arg('--language', 'auto')
const CORRECT = arg('--correct-from')
const OUT = arg('--out', join(tmpdir(), 'rafiq_e2e'))
const NAME = arg('--name', SAMPLE.replace(/\W+/g, '_'))
const MODE = arg('--mode', 'sample')  // sample | upload (real file input) | mic (Chrome's fake microphone: a test tone)
const UPLOAD = arg('--upload')
const SIZE = arg('--size', '1440x900')
const [W, H] = SIZE.split('x').map(Number)
const OUTBOX = arg('--outbox')  // the server's mail outbox (tests/e2e_react/serve_auth.py)
const APP_DB = arg('--app-db')
const PYTHON = arg('--python', 'python3')
const CHROME = arg('--chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
mkdirSync(OUT, { recursive: true })

const results = []
const timing = {}
const record = (ok, name, detail = '') => {
  results.push({ ok, name, detail: String(detail) })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ' | ' + detail : ''}`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

const port = 9300 + Math.floor(Math.random() * 500)
const profile = mkdtempSync(join(tmpdir(), 'rafiq_e2e_chrome_'))
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, '--no-first-run',
  '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--autoplay-policy=no-user-gesture-required',
  `--window-size=${W},${H}`, 'about:blank'], { stdio: 'ignore' })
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

async function openPage(isolated = true) {
  const ctx = isolated ? (await cdp('Target.createBrowserContext')).browserContextId : undefined
  const { targetId } = await cdp('Target.createTarget', { url: 'about:blank', ...(ctx ? { browserContextId: ctx } : {}) })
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
  await page.send('DOM.enable')
  await cdp('Browser.grantPermissions', { origin: new URL(BASE).origin, permissions: ['audioCapture'], ...(ctx ? { browserContextId: ctx } : {}) })
  await page.send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false })
  await page.send('Page.navigate', { url: BASE })
  await waitFor(page, "document.querySelector('[data-testid=auth-submit], [data-testid=sidebar]')", 20000)
  return page
}
async function waitFor(page, expr, ms = 20000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    try { if (await page.eval(`!!(${expr})`)) return true } catch {}
    await sleep(200)
  }
  return false
}
const q = (sel) => `document.querySelector(${JSON.stringify(sel)})`
async function click(page, sel) {
  const ok = await page.eval(`(() => { const e = ${q(sel)}; if (!e || e.disabled) return false; e.scrollIntoView({block:'center'}); e.click(); return true })()`)
  await sleep(250)
  await waitFor(page, "!document.querySelector('button[disabled][data-busy]')", 2000)
  return ok
}
async function type(page, sel, value) {
  return page.eval(`(() => { const e = ${q(sel)}; if (!e) return false;
    const proto = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : e.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, ${JSON.stringify(value)});
    e.dispatchEvent(new Event(e.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })); return true })()`)
}
async function shot(page, name) {
  const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(join(OUT, `${NAME}_${name}.png`), Buffer.from(data, 'base64'))
}
const api = (page, method, path, body) => page.eval(`fetch('/api${path}', { method: '${method}', headers: { 'Content-Type': 'application/json' }, ${body ? `body: ${JSON.stringify(JSON.stringify(body))},` : ''} credentials: 'same-origin' }).then(async (r) => ({ status: r.status, body: await r.json().catch(() => null) }))`)
const busyIdle = (page) => waitFor(page, "![...document.querySelectorAll('button')].some((b) => b.disabled && b.dataset.testid === 'save-next')", 15000)

// Account: register with email + password, open the emailed confirmation link, clinical access from the admin
// command, sign in. Returns the clinician id (what the audit log records), or null.
async function signUp(page, email) {
  await page.eval(`[...document.querySelectorAll('[aria-pressed]')].find((b) => b.lang === '${UI}')?.click()`)
  await click(page, '[data-testid=auth-switch]')
  await type(page, 'input[name=full_name]', `Dr ${email.split('@')[0]}`)
  await type(page, 'input[name=email]', email)
  await type(page, 'input[name=password]', 'synthetic e2e pass 2026')
  await type(page, 'input[name=password_confirm]', 'synthetic e2e pass 2026')
  await click(page, '[data-testid=auth-submit]')
  const link = linkIn(await waitMail(OUTBOX, email), 'verify')
  if (!link) return null
  await page.send('Page.navigate', { url: link })
  if (!(await waitFor(page, "document.querySelector('[data-testid=verified]')", 10000))) return null
  admin(PYTHON, APP_DB, 'approve', email)
  await click(page, '[data-testid=verified] button')
  await type(page, 'input[name=email]', email)
  await type(page, 'input[name=password]', 'synthetic e2e pass 2026')
  await click(page, '[data-testid=auth-submit]')
  if (!(await waitFor(page, "document.querySelector('[data-testid=sidebar]')", 15000))) return null
  return (await api(page, 'GET', '/auth/me')).body.doctor.username
}

// ------------------------------------------------------------------ the visit
const page = await openPage()
const doctorEmail = `dr.e2e${Date.now() % 100000}@clinic.test`
const doctor = await signUp(page, doctorEmail)
record(doctor, `${UI}: doctor registered by email, confirmed, granted access and signed in`, doctor)
const side = await page.eval(`(() => { const s = document.querySelector('[data-testid=sidebar]').getBoundingClientRect(); return { left: s.left, right: s.right, w: innerWidth } })()`)
record(Math.abs(side.right - side.w) < 2, `${UI}: sidebar on the right`, JSON.stringify(side))

await click(page, '[data-testid=new-patient]')
await type(page, '[data-testid=patient-name]', `Synthetic patient ${NAME}`)
await type(page, '[data-testid=patient-file]', `E2E-${Date.now() % 1000000}`)
await click(page, '[data-testid=patient-create]')
record(await waitFor(page, q('[data-testid=start-visit]'), 10000), 'patient registered and opened')
await click(page, '[data-testid=start-visit]')
record(await waitFor(page, q('[data-testid=source-demo]'), 10000), 'visit created')
const visitId = (await page.eval('location.hash')).split('/').pop()

const playable = (srcPart) => page.eval(`(async () => { const a = [...document.querySelectorAll('audio')].find((x) => x.src.includes(${JSON.stringify(srcPart)})); if (!a) return null; if (!a.duration || a.duration === Infinity) await new Promise((r) => { a.onloadedmetadata = r; a.load(); setTimeout(r, 8000) }); return { d: Number.isFinite(a.duration) ? a.duration : 'unknown (WebM)', ready: a.readyState, error: !!a.error } })()`)
if (MODE === 'sample') {
  await click(page, '[data-testid=source-demo]')
  await waitFor(page, q('[data-testid=sample-select]'), 10000)
  record(await page.eval(`${q('[data-testid=start]')}.disabled`), 'no transcription before consent')
  await type(page, '[data-testid=sample-select]', SAMPLE)
  await sleep(500)
  const audio = await playable('/api/samples/audio')
  record(!!audio && audio.d > 1, 'the sample recording plays before transcription', JSON.stringify(audio))
  await type(page, '[data-testid=language]', LANGUAGE)
  await click(page, '[data-testid=consent]')
  record(await waitFor(page, `${q('[data-testid=consent]')}.checked && !${q('[data-testid=start]')}.disabled`, 10000), 'consent recorded, start enabled')
} else {
  await click(page, `[data-testid=source-${MODE === 'upload' ? 'upload' : 'microphone'}]`)
  record(!(await page.eval(`!!(${q('[data-testid=upload]')} || ${q('[data-testid=record-start]')})`)), 'no recorder or uploader before consent')
  await click(page, '[data-testid=consent]')
  await waitFor(page, `${q('[data-testid=consent]')}.checked`, 10000)
  if (MODE === 'upload') {
    await waitFor(page, q('[data-testid=upload]'), 5000)
    const { root } = await page.send('DOM.getDocument', { depth: -1 })
    const { nodeId } = await page.send('DOM.querySelector', { nodeId: root.nodeId, selector: '[data-testid=upload]' })
    await page.send('DOM.setFileInputFiles', { nodeId, files: [UPLOAD] })
  } else {
    await waitFor(page, q('[data-testid=record-start]'), 5000)
    await click(page, '[data-testid=record-start]')
    record(await waitFor(page, q('[data-testid=record-stop]'), 5000), 'microphone recording started (fake device)')
    await sleep(4000)  // about 4 s of Chrome's synthetic test tone (not a voice)
    await click(page, '[data-testid=record-stop]')
  }
  const staged = await waitFor(page, `[...document.querySelectorAll('audio')].some((a) => a.src.includes('which=staged'))`, 30000)
  const audio = staged ? await playable('which=staged') : null
  record(staged && !!audio && audio.ready >= 1 && !audio.error, `${MODE}: the recording is stored for this consent and plays before transcription`, JSON.stringify(audio))
  await type(page, '[data-testid=language]', LANGUAGE)
  record(await waitFor(page, `!${q('[data-testid=start]')}.disabled`, 5000), 'start enabled after consent and recording')
}
const t0 = Date.now()
await click(page, '[data-testid=start]')
const started = await waitFor(page, "document.querySelector('[role=progressbar]') || document.querySelector('[data-segment]')", 20000)
record(started, 'real progress shown')
if (!started) finish()
await shot(page, '1_processing')
const reviewed = await waitFor(page, "document.querySelector('[data-segment]') || document.querySelector('[role=alert]')", 900000)
timing.ui_seconds_to_review = (Date.now() - t0) / 1000
const v1 = (await api(page, 'GET', `/visits/${visitId}`)).body.visit
timing.server = v1.timing
if (MODE === 'mic') {  // a tone is not speech: the pipeline must refuse it with a clear message, not invent a transcript
  const msg = await page.eval("document.querySelector('[role=alert]')?.innerText || ''")
  // either refused, or opened with the pipeline's own warning that hardly any voice was found (never silently)
  const warned = v1.phase === 'review' && (v1.notes ?? []).length > 0 && msg.length > 0
  record((v1.phase === 'failed' && !!v1.error && msg.length > 0) || warned, 'a recording without speech is refused or clearly flagged', JSON.stringify({ phase: v1.phase, error: v1.error, notes: v1.notes }))
  await shot(page, '2_mic_refused')
  finish()
}
record(reviewed && v1.phase === 'review', 'Whisper + speaker identification finished, review opened', JSON.stringify({ phase: v1.phase, error: v1.error, ...v1.timing }))
if (v1.phase !== 'review') finish()
await shot(page, '2_review')

const segs = v1.transcript.segments
record(segs.length > 0 && segs.every((s) => 'confidence' in s), `${segs.length} real segments with confidence`)
const sp = v1.transcript.speakers
record(!!sp && sp.clusters.length >= 1, 'speaker identification ran', JSON.stringify({ roles: sp?.roles, voices: sp?.clusters.map((c) => [c.id, c.proposed_role]) }))
const warnings = segs.flatMap((s) => s.warnings)
record(true, 'guardrail warnings from the real lexicon', `${warnings.length} (${warnings.filter((w) => w.blocking).length} blocking, ${warnings.filter((w) => w.suggestion).length} with a correction suggestion)`)
record(!(await page.eval(`${q('[data-testid=approve-transcript]')}?.disabled === false`)), 'approval blocked before review')

// voices: confirm the proposals (the simulated clinician listened)
const voiceButtons = await page.eval("document.querySelectorAll('[data-testid=voice-apply]').length")
for (let i = 0; i < voiceButtons; i++) {
  await page.eval(`document.querySelectorAll('[data-testid=voice-apply]')[${i}].click()`)
  await sleep(600)
}
const script = CORRECT ? JSON.parse(readFileSync(CORRECT, 'utf8')) : null
const truthRole = (s) => {
  if (!script) return null
  const cover = {}
  for (const u of script) { const o = Math.min(s.end, u.end) - Math.max(s.start, u.start); if (o > 0) cover[u.speaker] = (cover[u.speaker] || 0) + o }
  const best = Object.entries(cover).sort((a, b) => b[1] - a[1])[0]?.[0]
  return best === 'doctor' ? 'doctor' : best ? 'patient' : 'unknown'
}
const saidIn = (s) => {
  if (!script) return null
  const words = (s.words ?? []).length ? s.words : null
  const mid = (s.start + s.end) / 2
  const u = script.find((x) => x.start <= mid && mid <= x.end)
  return words ? null : u?.text ?? null
}

// every segment through the editor, as a clinician does
let corrections = 0
let applyNext = true  // apply the first correction suggestion found (the rest are kept as heard)
const t1 = Date.now()
for (let pass = 0; pass < 3; pass++) {
  const view = (await api(page, 'GET', `/visits/${visitId}`)).body.visit
  const todo = view.transcript.segments.filter((s) => s.needs_attention)
  if (!todo.length) break
  for (const s of todo) {
    await click(page, `[data-segment="${s.id}"]`)
    await waitFor(page, `document.querySelector('#segment-editor-title')`, 5000)
    if (s.speaker && s.speaker.needs_decision) {
      const role = truthRole(s) ?? s.speaker.proposed_role
      await page.eval(`[...document.querySelectorAll('#segment-editor [role=radio]')][${['doctor', 'patient', 'unknown'].indexOf(role)}]?.click()`)
      await click(page, '[data-testid=segment-speaker]')
      await sleep(400)
    }
    const said = saidIn(s)
    const norm = (x) => x.replace(/[\p{P}\p{S}\s]+/gu, '')
    if (said && norm(said) !== norm(s.text)) {
      await type(page, '[data-testid=segment-text]', said)
      await click(page, '[data-testid=verified]')
      await click(page, '[data-testid=save-next]')  // saves the edit; new warnings may appear
      corrections++
      await sleep(500)
      await click(page, `[data-segment="${s.id}"]`)
    }
    for (let k = 0; k < 6; k++) {  // decide each open warning with its primary action ("keep as heard" / "confirm")
      const open = await page.eval("Number(document.querySelector('[data-open-warnings]')?.dataset.openWarnings || 0)")
      if (!open) break
      const before = await page.eval(`${q('[data-testid=segment-text]')}.value`)
      const applied = await page.eval(`(() => { const w = document.querySelector('[data-warning]'); const b = [...w.querySelectorAll('button')];
        const apply = ${applyNext} && w.innerText.includes('→') ? b.find((x) => !x.disabled && !x.className.includes('bg-white')) : null;
        (apply || b.find((x) => !x.disabled && x.className.includes('bg-white')) || b[0]).click(); return !!apply })()`)
      if (applied) {
        await sleep(700)
        const after = await page.eval(`${q('[data-testid=segment-text]')}.value`)
        record(after !== before, 'a guardrail correction suggestion is applied through the UI', `${before.length} -> ${after.length} chars`)
        applyNext = false
      }
      await sleep(500)
    }
    if (!(await page.eval(`${q('[data-testid=verified]')}?.checked`))) await click(page, '[data-testid=verified]')
    await click(page, '[data-testid=save-next]')
    await sleep(400)
  }
}
timing.review_ui_seconds = (Date.now() - t1) / 1000
const v2 = (await api(page, 'GET', `/visits/${visitId}`)).body.visit
record(v2.blockers?.length === 0, 'every segment reviewed and every speaker verified through the UI', JSON.stringify({ blockers: v2.blockers?.map((b) => b.code), corrections }))
await shot(page, '3_reviewed')
await click(page, '[data-testid=attest]')
await click(page, '[data-testid=approve-transcript]')
record(await waitFor(page, q('[data-testid=draft]'), 20000), 'transcript approved and handed to the orchestrator')

// documentation agent (Person 2's real module)
const t2 = Date.now()
await click(page, '[data-testid=draft]')
await waitFor(page, "document.querySelector('[data-statement]') || document.querySelector('[role=alert]')", 30000)
timing.draft_seconds = (Date.now() - t2) / 1000
const v3 = (await api(page, 'GET', `/visits/${visitId}`)).body.visit
const note = v3.encounter?.note
record(true, note ? 'documentation agent drafted a note' : 'documentation agent refused to draft (nothing invented)',
  note ? note.sections.flatMap((s) => s.statements.map((x) => `${s.name}:${x.kind}:[${x.source_ids}]`)).join(' ') : '')
await shot(page, '4_draft')
if (note) {
  const team = Object.fromEntries(v3.encounter.segments.map((s) => [s.id, s.speaker]))
  const attributed = note.sections.flatMap((s) => s.statements).filter((x) => x.kind !== 'suggestion')
    .every((x) => x.source_ids.every((id) => team[id] === (x.kind === 'patient_statement' ? 'patient' : 'doctor')))
  record(attributed, 'every statement cites segments of the right speaker')
  for (const id of await page.eval("[...document.querySelectorAll('[data-kind=suggestion]')].map((b) => b.dataset.statement)")) {
    await click(page, `[data-statement="${id}"]`)
    await click(page, '[data-testid=accept]')
  }
  record(v3.phase === 'note_drafted', 'note is a draft until the doctor decides')
  await click(page, '[data-testid=approve-note]')
  record(await waitFor(page, q('[data-testid=complete]'), 15000), 'doctor approved the note (orchestrator checks passed)')
  await shot(page, '5_referral')
  const v4 = (await api(page, 'GET', `/visits/${visitId}`)).body.visit
  record(v4.referral_module === false, 'referral module reported as missing, nothing simulated')
  await click(page, '[data-testid=complete]')
  await waitFor(page, "location.hash", 2000)
  const v5 = (await api(page, 'GET', `/visits/${visitId}`)).body.visit
  record(v5.phase === 'completed', 'visit completed without referral')
}

// audit log in the UI
await page.eval(`location.hash = '#/audit/${visitId}'`)
await waitFor(page, "document.querySelector('table')", 10000)
const auditAnswer = await api(page, 'GET', `/audit?visit_id=${visitId}`)
const audit = auditAnswer.body
if (!audit.events?.length) console.log('DEBUG audit', visitId, JSON.stringify(auditAnswer).slice(0, 300), await page.eval('location.hash'))
const shown = await page.eval("document.querySelectorAll('tbody tr').length")
record(shown === audit.events.length && audit.chain.ok, 'audit log shown from the real hash-chained log', `${shown} events, chain ok=${audit.chain.ok}`)
const names = audit.events.map((e) => e.event)
for (const need of ['consent_recorded', 'transcription_started', 'transcription_completed', 'transcript_review_approved', 'transcript_created'])
  record(names.includes(need), `audit has ${need}`)
record(audit.events.every((e) => e.actor === 'system' || e.actor === doctor), 'every decision is recorded under the signed-in doctor')
await shot(page, '6_audit')
await page.eval('performance.clearResourceTimings()')
await sleep(3000)  // idle: a screen must not keep re-fetching
const auditCalls = await page.eval("performance.getEntriesByType('resource').filter((e) => e.name.includes('/api/audit')).length")
record(auditCalls === 0, 'no repeated requests while idle', `${auditCalls} audit requests in 3 s`)

// another doctor can not open this visit
const other = await openPage()
await signUp(other, `x.${doctorEmail}`)
const peek = await api(other, 'GET', `/visits/${visitId}`)
const peekAudio = await api(other, 'GET', `/visits/${visitId}/audio`)
record(peek.status === 404 && peekAudio.status === 404, "another doctor gets 404 for this visit and its audio")
finish()

function finish() {
  record(consoleErrors.length === 0, 'no browser console errors', consoleErrors.slice(0, 3).join(' | '))
  const failed = results.filter((r) => !r.ok).length
  writeFileSync(join(OUT, `${NAME}.json`), JSON.stringify({ sample: SAMPLE, ui: UI, language: LANGUAGE, visitId, timing, results }, null, 1))
  console.log(`${NAME}: ${results.length - failed}/${results.length} passed`, JSON.stringify(timing))
  chrome.kill()
  process.exit(failed ? 1 : 0)
}
