// Helpers for the browser tests: read the emails the server really sent (SMTP -> tests/smtp_sink.py -> .eml files)
// and grant clinical access with the real admin command (python -m api.admin), as an administrator would.
import { execFileSync } from 'node:child_process'
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function decode(raw) {
  const split = raw.search(/\r?\n\r?\n/)
  const head = raw.slice(0, split)
  let body = raw.slice(split).trim()
  const header = (name) => (head.match(new RegExp(`^${name}:\\s*(.*(?:\\r?\\n[ \\t].*)*)`, 'im'))?.[1] ?? '').replace(/\r?\n[ \t]/g, ' ')
  const cte = header('Content-Transfer-Encoding').toLowerCase()
  if (cte === 'base64') body = Buffer.from(body.replace(/\s+/g, ''), 'base64').toString('utf8')
  else if (cte === 'quoted-printable') {
    body = Buffer.from(body.replace(/=\r?\n/g, '').replace(/=([0-9A-F]{2})/gi, (_, h) => String.fromCharCode(parseInt(h, 16))), 'latin1').toString('utf8')
  }
  const word = (_, kind, text) => kind.toLowerCase() === 'b' ? Buffer.from(text, 'base64').toString('utf8')
    : Buffer.from(text.replace(/_/g, ' ').replace(/=([0-9A-F]{2})/gi, (__, h) => String.fromCharCode(parseInt(h, 16))), 'latin1').toString('utf8')
  // RFC 2047: whitespace between two adjacent encoded words is not part of the text
  const subject = header('Subject').replace(/\?=\s+=\?/g, '?==?').replace(/=\?utf-8\?(b|q)\?([^?]*)\?=/gi, word)
  return { to: header('To'), subject, body, raw }
}

export function mails(outbox, to) {
  if (!existsSync(outbox)) return []
  return readdirSync(outbox).filter((f) => f.endsWith('.eml')).sort()
    .map((f) => decode(readFileSync(join(outbox, f), 'utf8'))).filter((m) => m.to.toLowerCase().includes(to.toLowerCase()))
}

export async function waitMail(outbox, to, count = 1, ms = 15000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    const got = mails(outbox, to)
    if (got.length >= count) return got[count - 1]
    await sleep(200)
  }
  return null
}

export const linkIn = (mail, kind) => mail?.body.match(new RegExp(`(https?://[^\\s]+/#/${kind}/[A-Za-z0-9_-]+)`))?.[1] ?? null

export function admin(python, appDb, ...args) {
  return execFileSync(python, ['-m', 'api.admin', ...args], { env: { ...process.env, RAFIQ_APP_DB: appDb, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' })
}
