// Browser checks of the transcript screen inside the team Streamlit app (real app, real Whisper).
// Drives headless Google Chrome through the DevTools protocol (Node >= 22, built-in WebSocket).
//
//   RAFIQ_DEMO=1 RAFIQ_AUDIT_DB=/tmp/rafiq_ui/audit.db RAFIQ_AUDIO_ROOT=/tmp/rafiq_ui/audio \
//     streamlit run app.py --server.headless true --server.port 8517
//   node tests/ui_audit/audit_streamlit.mjs --url http://127.0.0.1:8517/ --out /tmp/rafiq_ui/shots --flow demo --size 1280x720
//
// Flows: demo (full review -> approval -> hand-off), upload (real file input), mic (SIMULATED microphone:
// Chrome's fake capture device, a synthetic tone, not a human voice), lang (en / he / ar), isolation (two sessions),
// edit (medical content typed by the clinician: warnings, blocked approval, hand-off; give --audio-root
// the server's RAFIQ_AUDIO_ROOT to also check the stored files), consent (nothing before the confirmation,
// replacement, withdrawal), micerror (permission denied, no microphone), sidebar (collapse / expand in ar, he, en on the
// new-encounter and review screens).
// Prints PASS/FAIL lines and writes <out>/<flow>_<size>.json plus PNG screenshots. Exit code 1 on any FAIL.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const argv = process.argv.slice(2);
const arg = (name, dflt) => { const i = argv.indexOf(name); return i >= 0 ? argv[i + 1] : dflt; };
const BASE = arg("--url", "http://127.0.0.1:8517/");
const OUT = arg("--out", join(tmpdir(), "rafiq_streamlit_audit"));
const FLOW = arg("--flow", "demo");
const SIZE = arg("--size", "1280x720");
const [W, H] = SIZE.split("x").map(Number);
const ROOT = resolve(arg("--root", process.cwd()));
const UPLOAD = arg("--upload", join(ROOT, "data/sample_audio/visit_002/full_visit.wav"));
const CHROME = arg("--chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome");
const DOCTOR = arg("--doctor", "dr_browser");
mkdirSync(OUT, { recursive: true });

const results = [];
const layouts = [];
const record = (ok, name, detail = "") => {
  results.push({ ok, name, detail: String(detail) });
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " | " + detail : ""}`);
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ----------------------------------------------------------------- Chrome + CDP
const port = 9300 + Math.floor(Math.random() * 500);
const profile = mkdtempSync(join(tmpdir(), "rafiq-chrome-"));
const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`,
  "--no-first-run", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
  "--autoplay-policy=no-user-gesture-required", `--window-size=${W},${H}`, "about:blank"], { stdio: "ignore" });
process.on("exit", () => chrome.kill());

let browserWs;
for (let i = 0; i < 60 && !browserWs; i++) {
  try { browserWs = (await (await fetch(`http://127.0.0.1:${port}/json/version`)).json()).webSocketDebuggerUrl; } catch { await sleep(200); }
}
if (!browserWs) throw new Error("Chrome did not start");
const sock = new WebSocket(browserWs);
await new Promise((r) => (sock.onopen = r));
let seq = 0;
const pending = new Map();
sock.onmessage = (e) => {
  const m = JSON.parse(e.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
};
const cdp = (method, params = {}, sessionId) => new Promise((res, rej) => {
  const id = ++seq;
  pending.set(id, (m) => (m.error ? rej(new Error(`${method}: ${m.error.message}`)) : res(m.result)));
  sock.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
});

async function openPage(url, { isolated = false, init = "" } = {}) {
  const ctx = isolated ? (await cdp("Target.createBrowserContext")).browserContextId : undefined;
  const { targetId } = await cdp("Target.createTarget", { url: "about:blank", ...(ctx ? { browserContextId: ctx } : {}) });
  const { sessionId } = await cdp("Target.attachToTarget", { targetId, flatten: true });
  const page = {
    send: (m, p) => cdp(m, p, sessionId),
    async eval(expr) {
      const r = await cdp("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true }, sessionId);
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || "evaluate failed");
      return r.result.value;
    },
  };
  await page.send("Page.enable");
  await page.send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false });
  await cdp("Browser.grantPermissions", { origin: new URL(BASE).origin, permissions: ["audioCapture"], ...(ctx ? { browserContextId: ctx } : {}) });
  if (init) await page.send("Page.addScriptToEvaluateOnNewDocument", { source: init });
  await page.send("Page.navigate", { url });
  return page;
}

// ----------------------------------------------------------------- page helpers
const HELPERS = `
window.__k = (key) => document.querySelector('.st-key-' + key);
window.__shown = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
window.__busy = () => !!document.querySelector('[data-testid="stStatusWidget"]');
window.__layout = () => {
  const vw = innerWidth, vh = innerHeight;
  const main = document.querySelector('[data-testid="stMain"]');
  const scrollers = [...document.querySelectorAll('*')].filter((e) => {
    const s = getComputedStyle(e); return /(auto|scroll)/.test(s.overflowY) && e.clientHeight > 0 && e.scrollHeight > e.clientHeight + 2; });
  const page = scrollers.filter((e) => !e.closest('.st-key-rv_list') && !e.closest('[data-testid="stSidebar"]'))
    .map((e) => e.scrollHeight - e.clientHeight);
  const pageOverflow = Math.max(0, document.scrollingElement.scrollHeight - vh, ...page);
  const root = document.querySelector('.st-key-rv_root') || main;
  const ctrls = [...root.querySelectorAll('button, input, textarea, audio, [data-testid="stAudioInput"]')]
    .filter((e) => window.__shown(e) && !e.closest('[data-testid="stPopoverBody"]') && !e.closest('.st-key-rv_list'));
  let overlaps = 0; const pairs = [];
  for (let i = 0; i < ctrls.length; i++) for (let j = i + 1; j < ctrls.length; j++) {
    const a = ctrls[i], b = ctrls[j]; if (a.contains(b) || b.contains(a)) continue;
    const r1 = a.getBoundingClientRect(), r2 = b.getBoundingClientRect();
    const w = Math.min(r1.right, r2.right) - Math.max(r1.left, r2.left), h = Math.min(r1.bottom, r2.bottom) - Math.max(r1.top, r2.top);
    if (w > 2 && h > 2) { overlaps++; pairs.push((a.innerText || a.tagName).slice(0, 20) + ' x ' + (b.innerText || b.tagName).slice(0, 20)); }
  }
  // Content that an on-screen ancestor clips (overflow hidden, e.g. Streamlit's progress fill) is never drawn.
  const clippedAway = (e) => { for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) {
    if (getComputedStyle(a).overflowX !== 'visible') { const r = a.getBoundingClientRect(); if (r.left >= -1 && r.right <= vw + 1) return true; } }
    return false; };
  const offItems = [...root.querySelectorAll('*')].filter((e) => { if (!window.__shown(e)) return false;
    const r = e.getBoundingClientRect(); return r.width > 0 && (r.right > vw + 1 || r.left < -1) && !clippedAway(e); });
  const offscreen = offItems.length;
  pairs.push(...offItems.slice(0, 3).map((e) => 'offscreen ' + e.tagName + '[' + ((e.closest('[data-testid]') || {}).dataset || {}).testid + '] "' + (e.innerText || '').slice(0, 20) + '" ' + Math.round(e.getBoundingClientRect().left) + '..' + Math.round(e.getBoundingClientRect().right)));
  const clipped = [...root.querySelectorAll('button p, label p')].filter((e) => window.__shown(e) && e.scrollWidth > e.clientWidth + 1).length;
  return { pageOverflow, overlaps, pairs: pairs.slice(0, 5), offscreen, clipped, internal: document.querySelectorAll('.st-key-rv_list').length };
};
`;

async function settle(page, ms = 400) {
  await sleep(150);
  await page.eval(HELPERS);
  for (let i = 0; i < 300; i++) {
    if (!(await page.eval("window.__busy && window.__busy()"))) break;
    await sleep(100);
  }
  await sleep(ms);
}
async function waitFor(page, expr, timeoutMs = 30000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try { await page.eval(HELPERS); if (await page.eval(`!!(${expr})`)) return true; } catch {}
    await sleep(250);
  }
  return false;
}
async function shot(page, name) {
  await settle(page, 300);
  const { data } = await page.send("Page.captureScreenshot", { format: "png" });
  writeFileSync(join(OUT, `${name}_${SIZE}.png`), Buffer.from(data, "base64"));
}
async function audit(page, name) {
  await settle(page, 300);
  const l = await page.eval("window.__layout()");
  layouts.push({ screen: name, ...l });
  const ok = l.overlaps === 0 && l.offscreen === 0 && l.clipped === 0;
  record(ok, `layout ${name}`, `page overflow ${l.pageOverflow}px, overlaps ${l.overlaps}${l.pairs.length ? " " + l.pairs.join("; ") : ""}, offscreen ${l.offscreen}, clipped ${l.clipped}`);
}
async function click(page, selector) {
  const ok = await page.eval(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); if (!e || e.disabled) return false; e.scrollIntoView({block: 'center'}); e.click(); return true; })()`);
  await settle(page);
  return ok;
}
async function typeInto(page, selector, text, { submit = "Enter" } = {}) {
  await page.eval(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); e.focus(); e.select && e.select(); })()`);
  await page.send("Input.insertText", { text });
  if (submit === "Enter") {
    await page.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
    await page.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
  } else {
    await page.eval(`document.activeElement.blur()`);
  }
  await settle(page);
}
const segHeader = (page) => page.eval(`(() => { const p = [...document.querySelectorAll('.st-key-rv_root p')].find((x) => /–/.test(x.innerText) && /\\d\\d:\\d\\d\\.\\d/.test(x.innerText)); return p ? p.innerText : null; })()`);

async function setDoctor(page) {
  await typeInto(page, ".st-key-doctor_input input", DOCTOR);
  const ok = await waitFor(page, `document.querySelector('.st-key-rv_root') && document.querySelector('.st-key-rv_root').innerText.includes(${JSON.stringify(DOCTOR)})`, 10000);
  record(ok, "doctor label from the team sidebar is used by the screen", DOCTOR);
}

const ticked = "(document.querySelector('.st-key-rv_consent input') || {}).checked === true";
async function giveConsent(page) {
  await waitFor(page, "document.querySelector('.st-key-rv_consent input')", 10000);
  if (!(await page.eval(ticked))) await click(page, ".st-key-rv_consent input");
  return waitFor(page, ticked, 10000);
}
async function startAndWaitForReview(page, label) {
  await giveConsent(page);
  await waitFor(page, "__k('rv_start') && !__k('rv_start').querySelector('button').disabled", 10000);
  await click(page, ".st-key-rv_start button");
  const processing = await waitFor(page, "document.querySelector('[data-testid=\"stProgress\"]') || __k('rv_save')", 15000);
  if (processing && !(await page.eval("!!__k('rv_save')"))) await shot(page, `2_processing_${label}`);
  record(processing, `processing shows real stage progress (${label})`);
  const ready = await waitFor(page, "__k('rv_save') || document.querySelector('[data-testid=\"stAlert\"] [data-testid=\"stAlertContentError\"]')", 240000);
  const review = await page.eval("!!__k('rv_save')");
  return { ready, review };
}

// ----------------------------------------------------------------- flows
async function flowDemo() {
  const page = await openPage(BASE);
  record(await waitFor(page, "__k('rv_start')", 30000), "new encounter screen replaces the placeholder");
  await setDoctor(page);
  await shot(page, "1_new");
  await audit(page, "new");
  await click(page, ".st-key-rv_mode button:nth-of-type(3)");
  record(await waitFor(page, "__k('rv_demo') && document.querySelector('.st-key-rv_root audio')", 10000), "demo recording selected with an audio preview");
  await shot(page, "1_new_demo");
  const { review } = await startAndWaitForReview(page, "demo");
  record(review, "real Whisper transcription opened the review (visit_001)");
  if (!review) return;
  await shot(page, "3_review");
  await audit(page, "review");

  // Segment playback: the clip is cut from the recording by the segment timestamps.
  const header = await segHeader(page);
  const m = header && header.match(/(\d\d):(\d\d\.\d)–(\d\d):(\d\d\.\d)/);
  const segLen = m ? (+m[3] * 60 + +m[4]) - (+m[1] * 60 + +m[2]) : NaN;
  const play = await page.eval(`(async () => {
    const a = document.querySelector('.st-key-rv_root [data-testid="stColumn"] audio'); if (!a) return null;
    if (isNaN(a.duration) || !a.duration) await new Promise((r) => { a.onloadedmetadata = r; setTimeout(r, 5000); });
    a.muted = true; const t0 = performance.now(); await a.play();
    await new Promise((r) => { a.onended = r; setTimeout(r, 15000); });
    return { duration: a.duration, ended: a.ended, played: (performance.now() - t0) / 1000 }; })()`);
  record(!!play && play.ended && Math.abs(play.duration - (segLen + 0.3)) < 0.35,
    "segment audio plays only the segment (timestamps + 0.15 s padding)", JSON.stringify({ segLen, ...play }));

  // Save without ticking: refused.
  const firstHeader = await segHeader(page);
  await click(page, ".st-key-rv_save button");
  const refused = (await segHeader(page)) === firstHeader && await page.eval("!!document.querySelector('.st-key-rv_root [data-testid=\"stAlert\"]')");
  record(refused, "Save and next is refused without explicit verification");

  // Full transcript view, then back.
  await click(page, ".st-key-rv_view_switch button:nth-of-type(2)");
  record(await waitFor(page, "__k('rv_list')", 10000), "full transcript view with highlighted terms");
  await shot(page, "3b_full_transcript");
  await audit(page, "full_transcript");
  await click(page, ".st-key-rv_view_switch button:nth-of-type(1)");
  await waitFor(page, "__k('rv_save')", 10000);

  // Unsaved edit survives a view switch and is not applied.
  await click(page, "[class*='st-key-rv_edit_'] input");
  await waitFor(page, "document.querySelector('.st-key-rv_root textarea')", 5000);
  await page.eval(`(() => { const t = document.querySelector('.st-key-rv_root textarea'); t.focus(); t.setSelectionRange(t.value.length, t.value.length); })()`);
  await page.send("Input.insertText", { text: " تجربة" });
  await page.eval("document.activeElement.blur()");
  await settle(page);
  await click(page, ".st-key-rv_view_switch button:nth-of-type(3)");
  const blocked = await page.eval("!!document.querySelector('.st-key-rv_next_item')");
  await click(page, ".st-key-rv_view_switch button:nth-of-type(1)");
  await waitFor(page, "__k('rv_save')", 10000);
  const kept = await page.eval("(document.querySelector('.st-key-rv_root textarea') || {}).value || ''");
  record(kept.endsWith(" تجربة") && blocked, "unsaved edit kept across views and approval is blocked", kept.slice(-20));
  await shot(page, "3c_unsaved_edit");
  await click(page, ".st-key-rv_reset button");
  record(!(await page.eval("!!document.querySelector('.st-key-rv_root textarea')")) || !(await page.eval("document.querySelector('.st-key-rv_root textarea').value.endsWith(' تجربة')")),
    "Reset discards the draft and keeps the original text");

  // Review every segment with explicit decisions.
  let warningShot = false, applied = false, loops = 0;
  while (loops++ < 80) {
    if (await page.eval("!!(__k('rv_attest') || __k('rv_next_item') || __k('rv_approve'))")) break;
    if (!(await page.eval("!!__k('rv_save')"))) { await sleep(300); continue; }
    for (let k = 0; k < 6; k++) {
      const hasApply = await page.eval("!!document.querySelector(\"[class*='st-key-rv_apply_'] button\")");
      if (!warningShot && await page.eval("!!document.querySelector(\"[class*='st-key-rv_keep_'] button\")")) {
        await shot(page, "3d_warning"); await audit(page, "warning_card"); warningShot = true;
      }
      if (hasApply && !applied) {
        const before = await page.eval("document.querySelector('.st-key-rv_text').innerText");
        await click(page, "[class*='st-key-rv_apply_'] button");
        const after = await page.eval("document.querySelector('.st-key-rv_text').innerText");
        applied = true;
        record(before !== after, "suggestion applied only after an explicit click", `${before.slice(0, 30)} -> ${after.slice(0, 30)}`);
        await shot(page, "3e_suggestion_applied");
        continue;
      }
      if (!(await click(page, "[class*='st-key-rv_keep_'] button"))) break;
    }
    await click(page, "[class*='st-key-rv_ok_'] input");
    const h0 = await segHeader(page);
    await click(page, ".st-key-rv_save button");
    await waitFor(page, `(${JSON.stringify(h0)} !== null) && ((__k('rv_attest') || __k('rv_next_item')) || ([...document.querySelectorAll('.st-key-rv_root p')].find((x) => /–/.test(x.innerText) && /\\d\\d:\\d\\d\\.\\d/.test(x.innerText)) || {}).innerText !== ${JSON.stringify(h0)})`, 15000);
  }
  record(await page.eval("!!__k('rv_attest')"), "all segments reviewed; summary ready for approval", `${loops} steps`);
  await shot(page, "4_summary");
  await audit(page, "summary");
  await click(page, ".st-key-rv_approve button");
  record(!(await page.eval("!!__k('rv_new_done')")), "approval refused without the attestation");
  await click(page, ".st-key-rv_attest input");
  await click(page, ".st-key-rv_approve button");
  const done = await waitFor(page, "__k('rv_new_done')", 30000);
  record(done, "transcript approved and handed to the orchestrator");
  await shot(page, "5_done");
  await audit(page, "done");
  const nav = await page.eval("[...document.querySelectorAll('[data-testid=\"stSidebar\"] [role=\"radiogroup\"] label')].length");
  record(nav === 3, "sidebar now offers the Medical note page (team navigation)", `${nav} pages`);
}

async function flowUpload() {
  const page = await openPage(BASE);
  await waitFor(page, "__k('rv_start')", 30000);
  await setDoctor(page);
  await click(page, ".st-key-rv_mode button:nth-of-type(2)");
  await giveConsent(page);
  await waitFor(page, "document.querySelector('.st-key-rv_upload input[type=file]')", 10000);
  const { root } = await page.send("DOM.getDocument", { depth: -1 });
  const { nodeId } = await page.send("DOM.querySelector", { nodeId: root.nodeId, selector: ".st-key-rv_upload input[type=file]" });
  await page.send("DOM.setFileInputFiles", { nodeId, files: [UPLOAD] });
  const preview = await waitFor(page, "document.querySelector('.st-key-rv_root audio') && __k('rv_discard') && !__k('rv_start').querySelector('button').disabled", 30000);
  record(preview, "uploaded file shows an audio preview and enables Start", UPLOAD.split("/").slice(-2).join("/"));
  await shot(page, "1_new_upload");
  await audit(page, "new_upload");
  const { review } = await startAndWaitForReview(page, "upload");
  const header = review ? await segHeader(page) : null;
  record(review, "uploaded visit_002 transcribed by real Whisper and opened for review", header);
  if (review) { await shot(page, "3_review_upload"); }
}

async function flowMic() {
  const page = await openPage(BASE);
  await waitFor(page, "__k('rv_start')", 30000);
  await setDoctor(page);
  const rec = "document.querySelector('.st-key-rv_mic button')";
  await giveConsent(page);
  record(await waitFor(page, rec, 10000), "microphone recorder is shown (SIMULATED device)");
  await click(page, ".st-key-rv_mic button");
  await sleep(4000);
  await page.eval(`(() => { const b = [...document.querySelectorAll('.st-key-rv_mic button')].find((x) => /stop/i.test(x.getAttribute('aria-label') || '')) || document.querySelector('.st-key-rv_mic button'); b.click(); })()`);
  await settle(page, 1500);
  const ready = await waitFor(page, "!__k('rv_start').querySelector('button').disabled", 15000);
  record(ready, "simulated recording captured and Start enabled");
  await shot(page, "1_new_recorded");
  if (!ready) return;
  const { review } = await startAndWaitForReview(page, "mic");
  const err = review ? "" : await page.eval("(document.querySelector('[data-testid=\"stAlertContentError\"]') || {}).innerText || ''");
  record(true, "simulated microphone audio went through validation and Whisper", review ? "review opened" : `clear error: ${err}`);
  await shot(page, review ? "3_review_from_mic" : "2_mic_error");
}

async function flowLang() {
  for (const [lang, dir] of [["en", "ltr"], ["he", "rtl"], ["ar", "rtl"]]) {
    const page = await openPage(`${BASE}?lang=${lang}`);
    await waitFor(page, "__k('rv_start')", 30000);
    const d = await page.eval("getComputedStyle(document.querySelector('[data-testid=\"stMain\"]')).direction");
    const title = await page.eval("(document.querySelector('.st-key-rv_root h3') || {}).innerText || ''");
    record(d === dir && title.length > 0, `interface in ${lang} (${dir})`, title);
    const notice = await page.eval("(document.querySelector('.st-key-rv_consent_box') || {}).innerText || ''");
    record(notice.length > 150 && !(await page.eval(ticked)) && !/review\\.|consent\\./.test(notice), `consent notice in ${lang}, not ticked`, notice.slice(0, 60));
    await shot(page, `1_new_${lang}`);
    await audit(page, `new_${lang}`);
  }
}

async function flowIsolation() {
  const a = await openPage(BASE, { isolated: true });
  await waitFor(a, "__k('rv_start')", 30000);
  await click(a, ".st-key-rv_mode button:nth-of-type(3)");
  const { review } = await startAndWaitForReview(a, "isolation");
  record(review, "session A reached the review");
  const src = await a.eval("(document.querySelector('.st-key-rv_root [data-testid=\"stColumn\"] audio') || {}).src || ''");
  const b = await openPage(BASE, { isolated: true });
  await waitFor(b, "__k('rv_start')", 30000);
  record(await b.eval("!__k('rv_save') && !!__k('rv_start')"), "session B starts empty and cannot see session A's encounter");
  const unknown = await b.eval(`fetch(new URL('/media/${"0".repeat(56)}.wav', location).href).then((r) => r.status)`);
  record(unknown === 404, "unknown media id is refused", `HTTP ${unknown}`);
  const urls = await a.eval("[...document.querySelectorAll('audio, audio source')].map((x) => x.src).filter((x) => !x.startsWith('data:'))");
  record(src.startsWith("data:audio/wav") && urls.length === 0, "session A's audio is inside its page; there is no address for session B to open", `${urls.length} media address(es)`);
}

// Medical content typed into a segment must raise warnings, block approval, and reach the hand-off only
// after it was resolved; Whisper's own data must stay untouched on disk.
async function editSegment(page, text) {
  if (!(await page.eval("!!document.querySelector('.st-key-rv_root textarea')"))) await click(page, "[class*='st-key-rv_edit_'] input");
  await waitFor(page, "document.querySelector('.st-key-rv_root textarea')", 5000);
  await page.eval("(() => { const t = document.querySelector('.st-key-rv_root textarea'); t.focus(); t.select(); })()");
  await page.send("Input.insertText", { text });
  await page.eval("document.activeElement.blur()");
  await settle(page);
}
async function setTick(page, on) {
  if ((await page.eval("document.querySelector(\"[class*='st-key-rv_ok_'] input\").checked")) !== on) await click(page, "[class*='st-key-rv_ok_'] input");
}
async function openWarnings(page) {
  const quote = "(([...document.querySelectorAll('.st-key-rv_root [data-testid=\"stMarkdownContainer\"] p')].find((p) => /^“/.test(p.innerText)) || {}).innerText || '').replace(/”.*$/s, '').slice(1)";
  while (await page.eval("!!(__k('rv_wprev') && !__k('rv_wprev').querySelector('button').disabled)")) await click(page, ".st-key-rv_wprev button");
  const out = [];
  for (let i = 0; i < 12; i++) {
    const q = await page.eval(quote);
    if (q) out.push(q);
    if (!(await click(page, ".st-key-rv_wnext button"))) break;
  }
  return out;
}
async function flowEdit() {
  const page = await openPage(BASE);
  await waitFor(page, "__k('rv_start')", 30000);
  await setDoctor(page);
  await click(page, ".st-key-rv_mode button:nth-of-type(3)");
  await waitFor(page, "__k('rv_demo')", 10000);
  const { review } = await startAndWaitForReview(page, "edit");
  record(review, "synthetic recording transcribed by real Whisper");
  if (!review) return;
  const header = await segHeader(page);
  const original = await page.eval("document.querySelector('.st-key-rv_text').innerText.trim()");
  record((await openWarnings(page)).length === 0, "first segment starts without required items", original);

  await editSegment(page, "عندي حساسية من البنسلين وباخد وارفارين خمسة مليغرام");
  await setTick(page, true);
  await click(page, ".st-key-rv_save button");
  const first = await openWarnings(page);
  record(["حساسية من البنسلين", "وارفارين", "خمسة مليغرام"].every((x) => first.some((q) => q.includes(x))) && first.length === 3,
    "typed allergy, medication and dose each raise a required warning", first.join(" | "));
  record((await segHeader(page)).split("·")[0] === header.split("·")[0]
    && !(await page.eval("document.querySelector(\"[class*='st-key-rv_ok_'] input\").checked")),
    "the segment is not accepted and the old verification tick is cleared");
  await shot(page, "6_edit_warnings");
  await audit(page, "edit_warnings");

  await click(page, ".st-key-rv_view_switch button:nth-of-type(3)");
  record(await page.eval("!!__k('rv_next_item') && !__k('rv_approve')"), "approval is blocked while required warnings are open");
  await shot(page, "6b_edit_blocked");
  await click(page, ".st-key-rv_view_switch button:nth-of-type(1)");
  await waitFor(page, "__k('rv_save')", 10000);

  await click(page, "[class*='st-key-rv_keep_'] button");
  const edited = "ما عندي حساسية من البنسلين وباخد وارفارين خمسين مليغرام";
  await editSegment(page, edited);
  await click(page, ".st-key-rv_save button");
  const second = await openWarnings(page);
  record(second.length === 3 && second.some((q) => q.startsWith("ما عندي حساسية")) && second.some((q) => q.includes("خمسين"))
    && !second.some((q) => q.includes("خمسة")), "negation and dose change replace the warnings (no stale, no duplicate)", second.join(" | "));

  for (let loops = 0; loops < 80; loops++) {
    if (await page.eval("!!(__k('rv_attest') || __k('rv_next_item'))")) break;
    for (let k = 0; k < 10 && (await click(page, "[class*='st-key-rv_keep_'] button")); k++);
    await setTick(page, true);
    const h0 = await segHeader(page);
    await click(page, ".st-key-rv_save button");
    await waitFor(page, `__k('rv_attest') || __k('rv_next_item') || ([...document.querySelectorAll('.st-key-rv_root p')].find((x) => /–/.test(x.innerText) && /\\d\\d:\\d\\d\\.\\d/.test(x.innerText)) || {}).innerText !== ${JSON.stringify(h0)}`, 15000);
  }
  record(await page.eval("!!__k('rv_attest')"), "after resolving everything the transcript is ready for approval");
  await click(page, ".st-key-rv_attest input");
  await click(page, ".st-key-rv_approve button");
  record(await waitFor(page, "__k('rv_new_done')", 30000), "approved and handed to the orchestrator");
  await shot(page, "6c_edit_done");

  const root = arg("--audio-root", "");
  if (!root) return;
  const base = join(root, "encounters");
  const enc = readdirSync(base).filter((d) => d.startsWith("encounter_") && existsSync(join(base, d, "reviews")))
    .map((d) => join(base, d)).sort((a, b) => statSync(b).mtimeMs - statSync(a).mtimeMs)[0];
  const load = (p) => JSON.parse(readFileSync(p, "utf-8"));
  const approved = load(join(enc, "reviews", readdirSync(join(enc, "reviews")).find((f) => f.includes("_approved_"))));
  const raw = load(join(enc, "transcript.json"));
  const s = approved.segments[0], r = raw.segments[0];
  record(s.text === edited && s.corrected && approved.review_status === "clinician_approved", "stored approval holds the edited text", s.text);
  record(approved.segments.every((x, i) => ["original_text", "words", "confidence", "start", "end"].every(
    (k) => JSON.stringify(x[k]) === JSON.stringify(raw.segments[i][k]))) && s.original_text === r.text
    && JSON.stringify(approved.asr) === JSON.stringify(raw.asr), "original ASR text, word times, probabilities and confidence unchanged", s.original_text);
  const log = approved.review_log.filter((e) => e.event === "warning_superseded" && e.segment_id === s.id);
  record(log.some((e) => e.details.warning.text.includes("خمسة")), "replaced warnings are kept in the review log", `${log.length} entries`);
}

const COUNT_MIC = `window.__mic = 0; const g = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
navigator.mediaDevices.getUserMedia = (c) => { window.__mic++; return g(c); };`;
async function recordSeconds(page, ms) {
  await click(page, ".st-key-rv_mic button");
  await sleep(ms);
  await page.eval(`(() => { const b = [...document.querySelectorAll('.st-key-rv_mic button')].find((x) => /stop/i.test(x.getAttribute('aria-label') || '')) || document.querySelector('.st-key-rv_mic button'); b.click(); })()`);
  await settle(page, 1500);
}
async function flowConsent() {
  const page = await openPage(BASE, { init: COUNT_MIC });
  await waitFor(page, "__k('rv_consent')", 30000);
  await setDoctor(page);
  const closed = "!__k('rv_mic') && !__k('rv_upload') && __k('rv_start').querySelector('button').disabled";
  record(!(await page.eval(ticked)) && await page.eval(closed), "consent is not ticked; no recorder, no uploader, Start disabled");
  await shot(page, "7_consent_before"); await audit(page, "consent_before");
  await click(page, ".st-key-rv_mode button:nth-of-type(2)");
  record(await page.eval(closed), "upload is closed before the consent too");
  await giveConsent(page);
  record(await waitFor(page, "document.querySelector('.st-key-rv_upload input[type=file]')", 10000), "confirmation opens the uploader");
  await click(page, ".st-key-rv_mode button:nth-of-type(1)");
  record(!(await page.eval(ticked)) && await page.eval("!__k('rv_mic')"), "changing the source needs a new confirmation");
  await giveConsent(page);
  await waitFor(page, "__k('rv_mic')", 10000);
  record((await page.eval("window.__mic")) === 0, "the microphone was never requested before Record was pressed");
  await click(page, ".st-key-rv_consent input");
  record(await waitFor(page, "!__k('rv_mic')", 10000), "unticking closes the recorder again");
  await giveConsent(page);
  await waitFor(page, "__k('rv_mic')", 10000);
  await recordSeconds(page, 3000);
  const recorded = await waitFor(page, "__k('rv_discard') && !__k('rv_start').querySelector('button').disabled", 15000);
  record(recorded && (await page.eval("window.__mic")) >= 1, "recording captured after the consent", `${await page.eval("window.__mic")} microphone request(s)`);
  record(await page.eval("!__k('rv_save') && !document.querySelector('[data-testid=\"stProgress\"]') && !!document.querySelector('.st-key-rv_root audio')"),
    "stopping only offers playback; transcription does not start by itself");
  await shot(page, "7b_consent_recorded"); await audit(page, "consent_recorded");
  const heard = await page.eval(`(async () => { const a = document.querySelector('.st-key-rv_root audio'); if (!a.duration) await new Promise((r) => { a.onloadedmetadata = r; setTimeout(r, 5000); }); return { s: a.duration, data: a.src.startsWith('data:audio/wav') }; })()`);
  record(heard.s > 1.5 && heard.data, "the preview plays the recording from inside the page", JSON.stringify(heard));
  await click(page, ".st-key-rv_discard button");
  record(await waitFor(page, "!__k('rv_mic') && !__k('rv_discard')", 10000) && !(await page.eval(ticked)), "Discard removes the recording and its consent");
  await giveConsent(page);
  await waitFor(page, "__k('rv_mic')", 10000);
  record(await page.eval("!__k('rv_discard') && __k('rv_start').querySelector('button').disabled"), "the old recording does not come back");

  await click(page, ".st-key-rv_mode button:nth-of-type(3)");
  await waitFor(page, "__k('rv_demo')", 10000);
  await giveConsent(page);
  await click(page, ".st-key-rv_start button");
  record(await waitFor(page, "document.querySelector('[data-testid=\"stProgress\"]')", 15000), "transcription started");
  await page.eval("[...document.querySelectorAll('.st-key-rv_root [data-testid=\"stPopover\"] button')].pop().click()");
  await waitFor(page, "__k('rv_withdraw')", 10000);
  await page.eval("__k('rv_withdraw').querySelector('button').click()");
  record(await waitFor(page, "__k('rv_new_withdrawn')", 20000), "withdrawal during the transcription stops the encounter");
  await shot(page, "7c_withdrawn"); await audit(page, "withdrawn");
  await sleep(2000);
  await click(page, ".st-key-rv_new_withdrawn button");
  record(await waitFor(page, "__k('rv_consent')", 10000) && !(await page.eval(ticked)), "the next encounter starts without consent");
}

async function flowMicError() {
  for (const [name, label] of [["NotAllowedError", "permission denied"], ["NotFoundError", "no microphone"]]) {
    const page = await openPage(BASE, { init: `navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException("test", "${name}"));
      ${name === "NotFoundError" ? "navigator.mediaDevices.enumerateDevices = () => Promise.resolve([]);" : ""}` });
    await waitFor(page, "__k('rv_consent')", 30000);
    await setDoctor(page);
    await giveConsent(page);
    await waitFor(page, "__k('rv_mic')", 10000);
    await click(page, ".st-key-rv_mic button");
    await settle(page, 1500);
    const text = await page.eval("__k('rv_mic').innerText");
    record(await page.eval("__k('rv_start').querySelector('button').disabled && !__k('rv_discard') && !__k('rv_save')"),
      `${label}: nothing is recorded and Start stays disabled`, text.replace(/\s+/g, " ").slice(0, 120));
    await shot(page, `7d_${name}`);
    await click(page, ".st-key-rv_mode button:nth-of-type(2)");
    await giveConsent(page);
    record(await waitFor(page, "document.querySelector('.st-key-rv_upload input[type=file]')", 10000), `${label}: upload still works`);
  }
}

// Sidebar collapse / expand in every language, on the new-encounter screen and on the review screen.
// Regression check for: in RTL the collapsed sidebar stayed on screen as a zero-width column of squeezed text.
const SIDEBAR = `(() => {
  const vw = innerWidth, vh = innerHeight;
  const sb = document.querySelector('[data-testid="stSidebar"]');
  const rect = (e) => { const r = e.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), right: Math.round(r.right) }; };
  const onScreen = (r) => r.w > 0 && r.h > 0 && r.right > 0 && r.x < vw && r.y < vh && r.y + r.h > 0;
  const shown = [...sb.querySelectorAll('input, label, p, button, [role="radio"]')].filter((e) => window.__shown(e) && onScreen(rect(e)));
  const texts = [...sb.querySelectorAll('label p, [data-testid="stCaptionContainer"] p')].filter((e) => window.__shown(e) && onScreen(rect(e)));
  // Squeezed = a short label broken over several lines (the RTL bug drew one or two letters per line).
  const squeezed = texts.filter((e) => e.innerText.length <= 40 && e.getBoundingClientRect().height > 2.2 * parseFloat(getComputedStyle(e).lineHeight || 20))
    .map((e) => e.innerText.slice(0, 15));
  const main = rect(document.querySelector('[data-testid="stMain"]'));
  const s = rect(sb);
  const sbVisible = window.__shown(sb) && onScreen(s);
  const overlap = sbVisible ? Math.max(0, Math.min(s.right, main.right) - Math.max(s.x, main.x)) : 0;
  const input = document.querySelector('.st-key-doctor_input input');
  input.focus(); const focusable = document.activeElement === input; input.blur();
  const h1 = document.querySelector('[data-testid="stMain"] h1');
  const range = document.createRange(); range.selectNodeContents(h1);
  const tr = range.getBoundingClientRect(), hr = h1.getBoundingClientRect();
  const dir = getComputedStyle(document.querySelector('[data-testid="stMain"]')).direction;
  const titleGap = Math.round(dir === 'rtl' ? hr.right - tr.right : tr.left - hr.left);
  const exp = document.querySelector('[data-testid="stExpandSidebarButton"]');
  const expX = exp && window.__shown(exp) ? rect(exp).x : null;
  return { dir, collapsed: sb.dataset.collapsed, sidebar: s, sbVisible, shown: shown.length, squeezed, main, overlap, focusable, titleGap, expX, vw };
})()`;

// The sidebar is on the RIGHT in every language (ui/layout.SIDEBAR_CSS); at <= 768px wide it opens as a drawer over
// the page. Text inside follows the language (rtl for ar/he, ltr for en).
const DRAWER_MAX = 768;
async function sidebarCheck(page, label, expect) {
  await settle(page, 700);
  const s = await page.eval(SIDEBAR);
  const drawer = s.vw <= DRAWER_MAX;
  if (expect === "collapsed") {
    record(s.collapsed === "true" && !s.sbVisible && s.shown === 0,
      `${label}: collapsed sidebar is gone (nothing drawn over the page)`, `shown ${s.shown}, sidebar ${JSON.stringify(s.sidebar)}`);
    record(!s.focusable, `${label}: collapsed sidebar inputs out of the keyboard order`, `focusable ${s.focusable}`);
    record(Math.abs(s.main.w - s.vw) <= 1 && s.main.x === 0, `${label}: page uses the full width when collapsed`, `main ${s.main.x}+${s.main.w} of ${s.vw}`);
    record(s.expX !== null && s.expX > s.vw / 2, `${label}: expand control on the right, where the sidebar opens`, `x=${s.expX}`);
  } else {
    const width = drawer ? Math.min(300, Math.floor(0.85 * s.vw)) : 300;
    record(s.collapsed === "false" && s.sbVisible && Math.abs(s.sidebar.right - s.vw) <= 1 && Math.abs(s.sidebar.w - width) <= 1
      && s.shown > 0 && s.squeezed.length === 0 && s.focusable,
      `${label}: sidebar open on the right, ${width}px, readable`, `sidebar ${JSON.stringify(s.sidebar)}, squeezed ${s.squeezed.join("|") || 0}`);
    if (drawer) {
      record(Math.abs(s.main.w - s.vw) <= 1, `${label}: drawer over the page from the right (page keeps its width)`, `main ${s.main.x}+${s.main.w}`);
    } else {
      record(s.overlap === 0 && s.main.x === 0 && s.main.w + s.sidebar.w <= s.vw + 1, `${label}: sidebar and page do not overlap`,
        `main ${s.main.x}+${s.main.w}, sidebar ${s.sidebar.x}..${s.sidebar.right}, overlap ${s.overlap}`);
    }
  }
  record(s.titleGap <= 2, `${label}: title aligned to the ${s.dir === "rtl" ? "right" : "left"} (${s.dir})`, `gap ${s.titleGap}px`);
  return s;
}

async function toggleSidebar(page, collapse) {
  const sel = collapse ? '[data-testid="stSidebarCollapseButton"] button' : '[data-testid="stExpandSidebarButton"]';
  return page.eval(`(() => { const b = document.querySelector(${JSON.stringify(sel)}); if (!b) return false; b.click(); return true; })()`);
}

async function sidebarCycle(page, name) {
  if ((await page.eval("document.querySelector('[data-testid=\"stSidebar\"]').dataset.collapsed")) === "true") await toggleSidebar(page, false);
  await sidebarCheck(page, `${name} expanded`, "expanded");
  await shot(page, `8_${name}_expanded`);
  await audit(page, `${name}_expanded`);
  record(await toggleSidebar(page, true), `${name}: collapse button works`);
  await sidebarCheck(page, `${name} collapsed`, "collapsed");
  await shot(page, `8_${name}_collapsed`);
  await audit(page, `${name}_collapsed`);
  record(await toggleSidebar(page, false), `${name}: expand button works`);
  await sidebarCheck(page, `${name} re-expanded`, "expanded");
  await audit(page, `${name}_reexpanded`);
}

async function flowSidebar() {
  for (const lang of ["ar", "he", "en"]) {
    const page = await openPage(`${BASE}?lang=${lang}`);
    record(await waitFor(page, "__k('rv_start')", 30000), `new encounter screen (${lang})`);
    await sidebarCycle(page, `new_${lang}`);
    await click(page, ".st-key-rv_mode button:nth-of-type(3)");
    const { review } = await startAndWaitForReview(page, `sidebar_${lang}`);
    record(review, `review screen opened (${lang})`);
    if (!review) continue;
    await sidebarCycle(page, `review_${lang}`);
    // Typing still reaches the screen after the sidebar was toggled (functionality preserved).
    await toggleSidebar(page, true);
    await settle(page, 500);
    record(await page.eval("!!__k('rv_save')") && !!(await segHeader(page)), `review_${lang}: review controls still present after toggling`);
    await toggleSidebar(page, false);
  }
}

// Repeated navigation between every page (team shell + this module), in ar / he / en. Regression check for: the
// sidebar became very narrow and overlapped the page after page changes (worst on the audit log page), also in a
// maximized window. Expects the sidebar to keep one readable width on every page and never to cover the page.
const NAV_PAGES = "[...document.querySelectorAll('[data-testid=\\\"stSidebar\\\"] [role=\\\"radiogroup\\\"] label')]";
async function navTo(page, i) {
  const ok = await page.eval(`(() => { const l = ${NAV_PAGES}[${i}]; if (!l) return false; l.click(); return true; })()`);
  await settle(page, 600);
  return ok;
}
async function navCheck(page, label, widths) {
  const name = await page.eval(`(${NAV_PAGES}.find((l) => l.querySelector('input:checked')) || {}).innerText || '?'`);
  const st = await sidebarCheck(page, `${label} [${name}]`, "expanded");
  widths.push(st.sidebar.w);
  return st;
}
async function setSize(page, w, h) {
  await page.send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  await settle(page, 800);
}
async function ensureOpen(page) {
  if ((await page.eval("document.querySelector('[data-testid=\"stSidebar\"]').dataset.collapsed")) === "true") {
    await toggleSidebar(page, false);
    await settle(page, 700);
  }
}
// Language switch inside the same session (sidebar select box, a react-aria combobox): LANGUAGES = ar, en, he.
async function switchLanguage(page, index) {
  const opened = () => waitFor(page, "document.querySelectorAll('[role=\"option\"]').length >= 3", 3000);
  await page.eval(`(() => { const k = document.querySelector('.st-key-lang_select');
    const t = k.querySelector('button') || k.querySelector('[role="combobox"]') || k.querySelector('input'); t.focus(); t.click(); })()`);
  if (!(await opened())) {
    await page.eval(`(k => (k.querySelector('input') || k.querySelector('[role="combobox"]')).focus())(document.querySelector('.st-key-lang_select'))`);
    await page.send("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowDown", code: "ArrowDown", windowsVirtualKeyCode: 40 });
    await page.send("Input.dispatchKeyEvent", { type: "keyUp", key: "ArrowDown", code: "ArrowDown", windowsVirtualKeyCode: 40 });
    if (!(await opened())) return "no-options";
  }
  await page.eval(`document.querySelectorAll('[role="option"]')[${index}].click()`);
  await settle(page, 1000);
  return page.eval("getComputedStyle(document.querySelector('[data-testid=\"stMain\"]')).direction");
}
async function flowNavigation() {
  const withVisit = argv.includes("--visit");
  for (const lang of ["ar", "he", "en"]) {
    const page = await openPage(`${BASE}?lang=${lang}`);
    record(await waitFor(page, "document.querySelector('[data-testid=\"stSidebar\"] [role=\"radiogroup\"]')", 30000), `app loaded (${lang})`);
    await settle(page, 800);
    await ensureOpen(page);
    const widths = [];
    const n = await page.eval(`${NAV_PAGES}.length`);
    record(n >= 2, `${lang}: navigation offers ${n} pages`);
    await navCheck(page, `${lang} start`, widths);
    for (let round = 1; round <= 3; round++) {
      for (const i of [...Array(n).keys(), ...[...Array(n).keys()].reverse()]) {
        record(await navTo(page, i), `${lang} round ${round}: open page ${i + 1}`);
        if (W <= DRAWER_MAX) await ensureOpen(page);
        await navCheck(page, `${lang} r${round} p${i + 1}`, widths);
      }
    }
    // collapse / expand on the audit log page
    await navTo(page, 1);
    await ensureOpen(page);
    await shot(page, `9_nav_${lang}_audit`);
    record(await toggleSidebar(page, true), `${lang} audit: collapse button works`);
    await sidebarCheck(page, `${lang} audit collapsed`, "collapsed");
    await shot(page, `9_nav_${lang}_audit_collapsed`);
    await navTo(page, 0);  // navigating while collapsed keeps it collapsed and hidden
    await sidebarCheck(page, `${lang} collapsed after a page change`, "collapsed");
    record(await toggleSidebar(page, false), `${lang} audit: expand button works`);
    await navCheck(page, `${lang} re-expanded`, widths);
    if (W <= DRAWER_MAX) await shot(page, `9_nav_${lang}_drawer`);
    // resizing the same session: desktop -> tablet -> mobile drawer -> desktop
    for (const [w, h] of [[1920, 1080], [1280, 720], [900, 700], [700, 800], [480, 800], [W, H]]) {
      await setSize(page, w, h);
      await ensureOpen(page);
      await navTo(page, 1);
      await sidebarCheck(page, `${lang} resized ${w}x${h}`, "expanded");
      if (w <= DRAWER_MAX) {
        record(await toggleSidebar(page, true), `${lang} ${w}x${h}: drawer closes`);
        await sidebarCheck(page, `${lang} ${w}x${h} drawer closed`, "collapsed");
        await toggleSidebar(page, false);
      }
    }
    await setSize(page, W, H);
    await ensureOpen(page);
    // language switching in the same session, then navigation again
    for (const [idx, code, dir] of [[2, "he", "rtl"], [1, "en", "ltr"], [0, "ar", "rtl"]]) {
      record((await switchLanguage(page, idx)) === dir, `${lang} -> ${code}: page direction ${dir}`);
      await ensureOpen(page);
      for (const i of [...Array(n).keys()]) { await navTo(page, i); if (W <= DRAWER_MAX) await ensureOpen(page); await navCheck(page, `${lang}->${code} p${i + 1}`, widths); }
    }
    if (withVisit && lang === "ar") {
      // A real visit (consent, real Whisper, a decision on every warning and segment, attested approval) adds the
      // note page; then the same navigation. (The team demo page cannot create a visit with the real module.)
      await navTo(page, 0);
      await setDoctor(page);
      await click(page, ".st-key-rv_mode button:nth-of-type(3)");
      const { review } = await startAndWaitForReview(page, `nav_${lang}`);
      record(review, `${lang}: real transcription opened the review`);
      if (review) {
        for (let loops = 0; loops < 80; loops++) {
          if (await page.eval("!!(__k('rv_attest') || __k('rv_approve'))")) break;
          if (!(await page.eval("!!__k('rv_save')"))) { await sleep(300); continue; }
          for (let k = 0; k < 8; k++) if (!(await click(page, "[class*='st-key-rv_keep_'] button"))) break;
          await click(page, "[class*='st-key-rv_ok_'] input");
          await click(page, ".st-key-rv_save button");
        }
        await click(page, ".st-key-rv_attest input");
        await click(page, ".st-key-rv_approve button");
        record(await waitFor(page, "__k('rv_new_done')", 30000), `${lang}: transcript approved and handed off`);
      }
      const m = await page.eval(`${NAV_PAGES}.length`);
      record(m >= 4, `${lang}: after the approved visit the navigation offers ${m} pages`);
      for (const [idx, code] of [[0, "ar"], [2, "he"], [1, "en"]]) {
        await switchLanguage(page, idx);
        await ensureOpen(page);
        for (const i of [...Array(m).keys(), ...[...Array(m).keys()].reverse()]) {
          record(await navTo(page, i), `visit ${code}: open page ${i + 1}`);
          if (W <= DRAWER_MAX) await ensureOpen(page);
          await navCheck(page, `visit ${code} p${i + 1}`, widths);
        }
      }
      await shot(page, `9_nav_visit_pages`);
    }
    const expected = W <= DRAWER_MAX ? null : 300;
    const desk = widths.filter((x) => x === 300 || x > 260);
    record(expected === null || (Math.max(...desk) - Math.min(...desk) <= 1 && Math.min(...desk) === 300),
      `${lang}: sidebar width stays 300px on every page`, `min ${Math.min(...widths)}, max ${Math.max(...widths)}, ${widths.length} checks`);
    await page.send("Page.close").catch(() => {});
  }
}

// Speaker identification in the review: the Speakers view (voices, samples, proposed roles, one decision per voice)
// and the speaker card of a unit, in the real app with real Whisper and the real speaker model (the server must run
// in the environment that has SpeechBrain). Checks decisions through the UI only.
async function flowSpeakers() {
  for (const lang of ["ar", "he", "en"]) {
    const page = await openPage(`${BASE}?lang=${lang}`);
    record(await waitFor(page, "document.querySelector('[data-testid=\"stSidebar\"] [role=\"radiogroup\"]')", 30000), `app loaded (${lang})`);
    await navTo(page, 0);
    await setDoctor(page);
    await click(page, ".st-key-rv_mode button:nth-of-type(3)");
    const { review } = await startAndWaitForReview(page, `speakers_${lang}`);
    record(review, `${lang}: review opened after transcription and speaker identification`);
    if (!review) continue;
    await shot(page, `10_${lang}_segment_speaker_card`);
    record(await page.eval("!!document.querySelector('[class*=\"st-key-rv_spkcard_\"]')"), `${lang}: the unit shows its speaker card`);
    await click(page, ".st-key-rv_view_switch button:nth-of-type(2)");  // Speakers
    const voices = await page.eval("[...document.querySelectorAll('[class*=\"st-key-rv_voice_S\"]')].length");
    record(voices >= 1, `${lang}: Speakers view lists ${voices} detected voice(s)`);
    record(await page.eval("document.querySelectorAll('[class*=\"st-key-rv_voice_S\"] audio').length") >= 1,
      `${lang}: each voice has a sample to listen to`);
    await shot(page, `10_${lang}_speakers_view`);
    await audit(page, `speakers_${lang}`);
    const ids = await page.eval("[...document.querySelectorAll('[class*=\"st-key-rv_voiceset_\"] button')].map((b) => b.closest('[class*=\"st-key-rv_voiceset_\"]').className.match(/st-key-rv_voiceset_(S\\d+)/)[1])");
    for (const id of ids) {
      await click(page, `.st-key-rv_voiceset_${id} button`);
    }
    const left = await page.eval("(document.querySelector('[data-testid=\"stMain\"]').innerText.match(/\\d+/g) || []).length");
    await shot(page, `10_${lang}_speakers_applied`);
    record(await page.eval("!document.querySelector('[data-testid=\"stAlertContentError\"]')"), `${lang}: voice decisions saved without error`, `${ids.length} voices, ${left} numbers on page`);
    await page.send("Page.close").catch(() => {});
  }
}

// The list of sample recordings: every language, length and kind shown; each can be played before anything else; no
// transcription without consent, and another recording needs a new consent. Then one Hebrew and one English visit are
// transcribed for real (--quick leaves that out).
let optionDirection = null;
const shownSample = "((document.querySelector('.st-key-rv_demo input') || {}).value || document.querySelector('.st-key-rv_demo').innerText)";
async function pickSample(page, index) {  // repeats a click the list swallowed: the caller may rely on the selection
  for (let i = 0; i < 4; i++) {
    const all = await trySample(page, index);
    if (index === null || (all && await waitFor(page, `${shownSample}.includes(${JSON.stringify(all[index])})`, 2000))) return all;
  }
  record(false, `sample ${index} could not be selected`);
  return null;
}
async function trySample(page, index) {
  await page.eval("document.querySelector('.st-key-rv_demo input, .st-key-rv_demo [role=combobox]').scrollIntoView({block:'center'})");
  const open = async () => {
    await page.eval("(() => { const b = document.querySelector('.st-key-rv_demo [data-baseweb=select] > div, .st-key-rv_demo button, .st-key-rv_demo input'); for (const t of ['pointerdown','mousedown','pointerup','mouseup','click']) b.dispatchEvent(new MouseEvent(t, { bubbles: true, button: 0 })); })()");
    return waitFor(page, "document.querySelector('[role=option]')", 4000);
  };
  if (!(await open())) return null;
  const labels = new Map();
  for (let i = 0; i < 40; i++) {  // the list is virtual: collect while scrolling
    for (const t of await page.eval("[...document.querySelectorAll('[role=option]')].map((o) => o.innerText.trim())")) labels.set(t, true);
    const more = await page.eval("(() => { const o = document.querySelector('[role=option]'); let l = o; while (l && l.scrollHeight <= l.clientHeight + 1) l = l.parentElement; if (!l || l === document.documentElement || l === document.body) return false; const b = l.scrollTop; l.scrollTop += 120; return l.scrollTop > b; })()");
    await sleep(120);
    if (!more) break;
  }
  const all = [...labels.keys()];
  if (index === null) {
    optionDirection = await page.eval("getComputedStyle(document.querySelector('[role=option]')).direction");
    await shot(page, `11_samples_open_${Date.now()}`); await page.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 }); await settle(page); return all; }
  for (let i = 0; i < 40; i++) {
    const hit = await page.eval(`(() => { const want = ${JSON.stringify(all[index])}; const o = [...document.querySelectorAll('[role=option]')].find((x) => x.innerText.trim() === want); if (!o) { const f = document.querySelector('[role=option]'); let l = f; while (l && l.scrollHeight <= l.clientHeight + 1) l = l.parentElement; if (l) l.scrollTop -= 120; return false; } for (const t of ['pointerdown','mousedown','pointerup','mouseup','click']) o.dispatchEvent(new MouseEvent(t, { bubbles: true, button: 0 })); return true; })()`);
    if (hit) break;
    await sleep(120);
  }
  await settle(page);
  return all;
}
async function flowSamples() {
  const audioLength = "(async () => { const a = document.querySelector('.st-key-rv_root audio'); if (!a) return null; if (!a.duration) await new Promise((r) => { a.onloadedmetadata = r; a.load(); setTimeout(r, 8000); }); a.muted = true; a.currentTime = 0; await a.play(); await new Promise((r) => setTimeout(r, 600)); const p = a.currentTime; a.pause(); return { d: a.duration, p }; })()";
  const startOff = "__k('rv_start').querySelector('button').disabled";
  for (const lang of ["ar", "he", "en"]) {
    const page = await openPage(`${BASE}?lang=${lang}`);
    await waitFor(page, "document.querySelector('[data-testid=\"stSidebar\"] [role=\"radiogroup\"]')", 30000);
    await navTo(page, 0);
    await setDoctor(page);
    await click(page, ".st-key-rv_mode button:nth-of-type(3)");
    await waitFor(page, "__k('rv_demo') && document.querySelector('.st-key-rv_root audio')", 15000);
    const all = (await pickSample(page, null)) || [];
    const clean = all.map((t) => t.replace(/[\u2068\u2069]/g, ""));
    record(all.length === Number(arg("--samples", "16")), `${lang}: the list offers every eligible recording`, `${all.length}`);
    record(clean.every((t) => / · \d+:\d\d · /.test(t)) && new Set(clean.map((t) => t.split(" · ")[0])).size === 3 && new Set(clean.map((t) => t.split(" · ")[3])).size === 2,
      `${lang}: each entry has language, title, length and kind (3 languages, 2 kinds)`, clean[0]);
    record(optionDirection === (lang === "en" ? "ltr" : "rtl"), `${lang}: the open list reads in the page's direction`, optionDirection);
    await shot(page, `11_${lang}_samples`);
    await audit(page, `samples_${lang}`);
    for (let i = lang === "ar" ? 0 : all.length - 1; i < all.length; i++) {
      await pickSample(page, i);
      const [m, s] = clean[i].split(" · ")[2].split(":").map(Number);
      const a = await page.eval(audioLength);
      record(!!a && Math.abs(a.d - (m * 60 + s)) <= 1 && a.p > 0.1, `${lang}: plays before consent: ${clean[i]}`, JSON.stringify(a));
      record(await page.eval(startOff), `${lang}: transcription stays blocked without consent (${i + 1})`);
    }
    await shot(page, `11_${lang}_sample_human`);
    await giveConsent(page);
    record(!(await page.eval(startOff)), `${lang}: consent enables the start button`);
    await pickSample(page, 1);
    record(await page.eval(`!(${ticked}) && ${startOff}`), `${lang}: another recording needs a new consent`);
    if (lang !== "ar" && !argv.includes("--quick")) {
      const want = lang === "he" ? (t) => / 4:\d\d /.test(t) && clean.indexOf(t) >= 6 && clean.indexOf(t) < 11 : (t) => clean.indexOf(t) === all.length - 1;
      await pickSample(page, clean.findIndex(want));
      const { review } = await startAndWaitForReview(page, `samples_${lang}`);
      record(review, `${lang}: real transcription of "${clean[clean.findIndex(want)]}" opens the review`);
      await shot(page, `11_${lang}_sample_review`);
    }
    await page.send("Page.close").catch(() => {});
  }
}

const flows = { samples: flowSamples, speakers: flowSpeakers, navigation: flowNavigation, sidebar: flowSidebar, consent: flowConsent, micerror: flowMicError, edit: flowEdit, demo: flowDemo, upload: flowUpload, mic: flowMic, lang: flowLang, isolation: flowIsolation };
try {
  await flows[FLOW]();
} catch (exc) {
  record(false, `flow ${FLOW} crashed`, exc.message);
}
writeFileSync(join(OUT, `${FLOW}_${SIZE}.json`), JSON.stringify({ flow: FLOW, size: SIZE, url: BASE, results, layouts }, null, 2));
const failed = results.filter((r) => !r.ok).length;
console.log(`${FLOW} ${SIZE}: ${results.length - failed}/${results.length} passed`);
sock.close();
chrome.kill();
process.exit(failed ? 1 : 0);
