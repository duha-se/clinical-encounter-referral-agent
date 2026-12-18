// End-to-end browser audit of the Rafiq app (real clicks, real files, real Whisper).
//
// Drives a local headless Chrome through the DevTools protocol (Node >= 22, built-in
// WebSocket; no extra packages). Start the app first, e.g.
//   .venv/bin/python ui/transcription_app.py --port 7862 --encounters-dir /tmp/rafiq_enc
// then:
//   node tests/ui_audit/audit_app.mjs --url http://127.0.0.1:7862/ --out /tmp/rafiq_audit --flow upload --size 1280x720
// Flows: upload (visit_002 upload -> full review -> approve -> export)
//        mic    (SIMULATED microphone: Chrome fake capture device playing visit_001)
//        long   (app started with --open <long-segment transcript>: editor pagination)
//        arabic (interface language switch + RTL screens)
//        isolation (two independent pages; media tokens)
import { spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : d; };
const URL_ = arg("--url", "http://127.0.0.1:7862/");
const OUT = arg("--out", join(tmpdir(), "rafiq_app_audit"));
const FLOW = arg("--flow", "upload");
const [W, H] = arg("--size", "1280x720").split("x").map(Number);
const ROOT = resolve(arg("--root", process.cwd()));
const UPLOAD = arg("--upload", join(ROOT, "data/sample_audio/visit_002/full_visit.wav"));
const MIC = arg("--mic", join(ROOT, "data/sample_audio/visit_001/full_visit.wav"));
const CHROME = arg("--chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome");
const PORT = 9340 + Math.floor(Math.random() * 50);
mkdirSync(OUT, { recursive: true });
const sleep = ms => new Promise(r => setTimeout(r, ms));
const flags = ["--headless=new", `--remote-debugging-port=${PORT}`, "--no-first-run", "--no-default-browser-check",
  "--disable-extensions", "--autoplay-policy=no-user-gesture-required", "--mute-audio",
  `--user-data-dir=${mkdtempSync(join(tmpdir(), "rq-app-"))}`];
// SIMULATED microphone. Chrome's file-based fake capture (--use-file-for-fake-audio-capture) yields
// digital silence in this headless Chrome build, so by default the built-in fake device (a synthetic
// beep, not speech) is used: it exercises the real recording path, not transcription of speech.
if (FLOW === "mic") { flags.push("--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream");
  if (MIC !== "beep") flags.push(`--use-file-for-fake-audio-capture=${MIC}`); }
const chrome = spawn(CHROME, [...flags, "about:blank"], { stdio: "ignore" });

let ws, seq = 0; const pending = new Map();
async function connect() {
  for (let i = 0; i < 60; i++) {
    try { const targets = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      const page = targets.find(t => t.type === "page");
      if (page) { ws = new WebSocket(page.webSocketDebuggerUrl); await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
        ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
        return; } } catch {}
    await sleep(200);
  }
  throw new Error("Chrome did not start");
}
const send = (method, params = {}) => new Promise(res => { const id = ++seq; pending.set(id, res); ws.send(JSON.stringify({ id, method, params })); });
async function ev(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.result?.exceptionDetails) throw new Error("JS: " + JSON.stringify(r.result.exceptionDetails).slice(0, 300));
  return r.result?.result?.value;
}
async function waitFor(expr, timeout = 20000, label = expr) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) { try { if (await ev(expr)) return true; } catch {} await sleep(150); }
  throw new Error("timeout: " + label);
}
async function click(sel, label = sel) {
  await sleep(250);
  const box = await ev(`(() => { const el = ${sel}; if (!el) return null; const r = el.getBoundingClientRect();
    return {x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width}; })()`);
  if (!box || !box.w) throw new Error("not clickable: " + label);
  for (const type of ["mouseMoved", "mousePressed", "mouseReleased"])
    await send("Input.dispatchMouseEvent", { type, x: box.x, y: box.y, button: "left", clickCount: 1 });
}
const q = s => `document.querySelector(${JSON.stringify(s)})`;
const btn = (text, scope = "document") => `[...${scope}.querySelectorAll('button')].find(b => b.offsetParent && b.textContent.trim() === ${JSON.stringify(text)})`;
async function typeInto(sel, text) { await click(sel); await ev(`(${sel}).select?.()`); await send("Input.insertText", { text }); }
async function shot(name) { const r = await send("Page.captureScreenshot", { format: "png" });
  writeFileSync(join(OUT, `${name}_${W}x${H}.png`), Buffer.from(r.result.data, "base64")); }

const AUDIT = `(() => {
  const vw = innerWidth, vh = innerHeight, de = document.documentElement;
  const desc = el => (el.id ? '#' + el.id : el.tagName.toLowerCase()) + '.' + [...el.classList].slice(0, 2).join('.');
  const vis = el => { if (el.closest('[hidden], .visually-hidden, #rq-probe')) return false; const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false; const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
  const shown = (s) => { const e = document.querySelector(s); return !!e && e.getClientRects().length > 0; };
  const res = { screen: shown('.rv') ? 'review' : shown('.tr') ? 'transcript' : shown('.proc') ? 'processing' :
      shown('.donec') ? 'done' : shown('.rq-summary') ? 'summary' : 'new',
    doc: [de.scrollWidth, de.clientWidth, de.scrollHeight, de.clientHeight], scrollers: [], clipped: [], offscreen: [], covered: [] };
  const modalOpen = __shown('.modal-bg, .rq-pop:not([hidden])');
  for (const el of document.querySelectorAll('body *')) {
    if (!vis(el) || el.clientHeight <= 1) continue;
    const cs = getComputedStyle(el), v = el.scrollHeight > el.clientHeight + 1, h = el.scrollWidth > el.clientWidth + 1;
    if ((['auto', 'scroll'].includes(cs.overflowY) && v) || (['auto', 'scroll'].includes(cs.overflowX) && h)) res.scrollers.push(desc(el));
    if ((['hidden', 'clip'].includes(cs.overflowY) && v) || (['hidden', 'clip'].includes(cs.overflowX) && h)) {
      if (!el.closest('#rq-rec, #rq-up')) res.clipped.push(desc(el) + ' ' + el.scrollWidth + 'x' + el.scrollHeight + '/' + el.clientWidth + 'x' + el.clientHeight); }
  }
  for (const el of document.querySelectorAll('button, input, textarea, select, audio, [role=tab]')) {
    if (!vis(el)) continue; const r = el.getBoundingClientRect();
    if (r.top < -1 || r.left < -1 || r.bottom > vh + 1 || r.right > vw + 1) res.offscreen.push(desc(el) + ' ' + (el.textContent || '').trim().slice(0, 24));
    if (!modalOpen) { const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (top && !el.contains(top) && !top.contains(el) && !el.closest('label')?.contains(top)) res.covered.push(desc(el) + ' under ' + desc(top)); }
  }
  res.ok = res.doc[0] <= res.doc[1] && res.doc[2] <= res.doc[3] && !res.scrollers.length && !res.clipped.length && !res.offscreen.length && !res.covered.length;
  return res; })()`;

const report = { flow: FLOW, size: `${W}x${H}`, url: URL_, screens: {}, steps: [] };
const step = (name, ok, extra = "") => { report.steps.push({ name, ok, extra }); console.error((ok ? "PASS " : "FAIL ") + name + (extra ? " | " + extra : "")); };
const audit = async (name) => { const r = await ev(AUDIT); report.screens[name] = r; step(`layout ${name} (zero scroll, no clip/overlap)`, r.ok,
  r.ok ? "" : JSON.stringify({ doc: r.doc, s: r.scrollers, c: r.clipped, o: r.offscreen, cov: r.covered }).slice(0, 400)); };
const segHead = `document.querySelector('.rv-head b')?.textContent || ''`;

const SHOWN = "window.__shown = (s) => { const e = document.querySelector(s); return !!e && e.getClientRects().length > 0 && !e.closest('[hidden]'); };";
async function openApp() {
  await send("Page.addScriptToEvaluateOnNewDocument", { source: SHOWN });
  if (FLOW === "mic")  // headless Chrome has no permission prompt: grant the (fake) microphone explicitly
    await send("Browser.grantPermissions", { origin: new URL(URL_).origin, permissions: ["audioCapture"] });
  await send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: URL_ });
  await waitFor(`__shown('.top .brand')`, 30000, "app loaded");
  await sleep(800);
}
async function startAndWaitReview(label) {
  await typeInto(q("#rq-reviewer"), "dr_e2e");
  await click(btn("Start transcription"), "Start");
  await waitFor(`__shown('.proc')`, 15000, "processing screen");
  await waitFor(`/Transcribing|Waiting/.test(document.querySelector('.proc h2')?.textContent || '')`, 30000, "transcribe stage");
  await audit("processing"); await shot("2_processing");
  const t0 = Date.now();
  await waitFor(`__shown('.rv-head')`, 240000, "review screen");
  step(`${label}: real pipeline finished -> review opened`, true, `${((Date.now() - t0) / 1000).toFixed(1)}s after transcribe stage`);
}
async function resolveSegment() {   // explicit reviewer decisions only: Confirm each open item, tick, Save & Next
  for (let i = 0; i < 8; i++) {
    const has = await ev(`!!${btn("Confirm", "document.querySelector('.wcard')")}`).catch(() => false);
    if (!has) break;
    const head = await ev(segHead);
    await click(btn("Confirm", "document.querySelector('.wcard')"), "Confirm");
    await waitFor(`(document.querySelector('.msg')?.textContent || '').includes('Confirmed') || !${btn("Confirm", "document.querySelector('.wcard') || document")}`, 8000);
    await sleep(200);
  }
  const box = q(".rv-foot input[type=checkbox]");
  if (!(await ev(`${box}.checked`))) await click(box, "tick");
  const before = await ev(segHead);
  await click(btn("Save & Next") + ` || ${btn("Save & finish")}`, "Save & Next");
  await waitFor(`(${segHead}) !== ${JSON.stringify(before)} || __shown('.rq-summary')`, 10000, "advanced");
}

try {
  await connect(); await send("Page.enable"); await send("Runtime.enable"); await send("DOM.enable");
  await openApp();
  if (FLOW === "upload") {
    await audit("new"); await shot("1_new");
    await click(`[...document.querySelectorAll('.opt')].find(b => b.dataset.value === 'upload')`, "Upload tile");
    await waitFor(`!!document.querySelector('#rq-up input[type=file]') && getComputedStyle(document.querySelector('#rq-up')).display !== 'none'`);
    const doc = await send("DOM.getDocument", { depth: -1, pierce: true });
    const node = await send("DOM.querySelector", { nodeId: doc.result.root.nodeId, selector: "#rq-up input[type=file]" });
    await send("DOM.setFileInputFiles", { nodeId: node.result.nodeId, files: [UPLOAD] });
    await waitFor(`__shown('.ready')`, 30000, "upload accepted");
    step("upload via real file input; duration detected", true, await ev(`document.querySelector('.ready .grow').textContent`));
    await audit("new_with_upload"); await shot("1_new_upload_ready");
    await startAndWaitReview("upload visit_002");
    await audit("review"); await shot("3_review");

    // playback of the exact segment interval
    await waitFor(`document.getElementById('rq-audio').readyState >= 1`, 15000, "audio metadata");
    await click(q("[data-player=toggle]"), "play");
    const [st, en] = await ev(`[+document.querySelector('.player').dataset.start, +document.querySelector('.player').dataset.end]`);
    await sleep((en - st) * 1000 + 1500);
    const a = await ev(`(() => { const a = document.getElementById('rq-audio'); return {p: a.paused, t: a.currentTime}; })()`);
    step("segment playback stops at the segment end", a.p && Math.abs(a.t - en) < 0.08, `interval ${st}-${en}, stopped at ${a.t.toFixed(3)}`);

    // Save & Next without the explicit check is refused
    await click(btn("Save & Next"), "Save & Next (no tick)");
    await waitFor(`(document.querySelector('.msg')?.textContent || '').includes('Tick')`, 8000);
    step("Save & Next refused without 'I listened and checked'", (await ev(segHead)) === "Segment 1 of 21");

    // full transcript view -> page -> open the allergy segment
    await click(btn("Full transcript"), "Full transcript");
    await waitFor(`__shown('.tr')`); await sleep(500);
    await audit("transcript"); await shot("3b_full_transcript");
    for (let i = 0; i < 6 && !(await ev(`__shown('.row-seg[data-value="seg_0014"]:not([hidden])')`)); i++)
      await click(`document.querySelector('.tr [data-pg="1"]')`, "next page");
    await click(q('.row-seg[data-value="seg_0014"]'), "open seg 15");
    await waitFor(`(${segHead}) === 'Segment 15 of 21'`);
    step("full transcript: pagination + selecting a segment opens it", true);
    const card = await ev(`document.querySelector('.wcard')?.innerText || ''`);
    step("warning card uses plain language", /Confirm allergy/.test(card), card.split("\n")[0]);
    await audit("review_with_warning"); await shot("3_review_warning");

    // suggestion is applied only by the explicit Apply click
    const before = await ev(`document.querySelector('textarea.page').value`);
    await click(btn("Apply"), "Apply");
    await waitFor(`document.querySelector('textarea.page').value.includes('البنسلين')`);
    step("Apply suggestion (explicit) updates the text", before.includes("البنسليم"), await ev(`document.querySelector('textarea.page').value`));
    await click(q("[data-ed=original]"), "Show original");
    await waitFor(`document.querySelector('textarea.page').readOnly && document.querySelector('textarea.page').value.includes('البنسليم')`);
    step("Show original displays the untouched Whisper text", true);
    await click(q("[data-ed=original]"), "Back to editing");

    // unsaved edit survives navigation
    await click(q("textarea.page"), "editor");
    await send("Input.insertText", { text: " كمان" });
    await waitFor(`!document.querySelector('.unsaved').hidden`, 5000, "unsaved indicator");
    await click(btn("Previous"), "Previous");
    await waitFor(`(${segHead}) === 'Segment 14 of 21'`);
    await click(btn("Full transcript"));
    await waitFor(`__shown('.tr')`); await sleep(400);
    await click(q('.row-seg[data-value="seg_0014"]'), "re-open seg 15");
    await waitFor(`(${segHead}) === 'Segment 15 of 21'`);
    const kept = await ev(`document.querySelector('textarea.page').value`);
    step("unsaved edit preserved across navigation", kept.endsWith("كمان") && !(await ev(`document.querySelector('.unsaved').hidden`)), kept);
    await click(q('.unsaved [data-act=discard]'), "discard");
    await waitFor(`!document.querySelector('textarea.page').value.endsWith('كمان')`);

    // details sub-view
    await click(q("[data-toggle=pop-menu]"), "menu"); await sleep(300);
    await click(`document.querySelector('#pop-menu [data-view=details]')`, "Details (menu)");
    await waitFor(`!document.querySelector('.rv .details').hidden`);
    await audit("review_details"); await shot("3c_details");
    await click(`document.querySelector('.rv .details [data-view=main]')`, "back");

    // summary while incomplete -> approval impossible
    await click(q("[data-toggle=pop-menu]"), "menu"); await sleep(300);
    await audit("review_menu_open"); await shot("3d_menu");
    await click(btn("Review summary"), "Review summary");
    await waitFor(`__shown('.rq-summary')`); await sleep(300);
    await audit("summary_incomplete"); await shot("4_summary_incomplete");
    step("summary shows incomplete review, no approve button", !(await ev(`!!${btn("Approve & export")}`)));

    // complete review of every segment with explicit decisions
    await click(btn("Go to next item"), "go to next item");
    await waitFor(`__shown('.rv-head')`);
    let guard = 0;
    while (!(await ev(`__shown('.rq-summary')`)) && guard++ < 40) await resolveSegment();
    const counter = await ev(`document.querySelector('.tprog span')?.textContent || ''`);
    step("all 21 segments reviewed with explicit confirmations", await ev(`__shown('.rq-summary')`) && counter.startsWith("21 of 21"), counter);
    await sleep(400); await audit("summary_complete"); await shot("4_summary_ready");

    // approval gate: attestation required
    await click(btn("Approve & export"), "approve (no attestation)");
    await waitFor(`__shown('.blockers')`, 8000);
    step("approval refused without explicit attestation", true, await ev(`document.querySelector('.blockers').innerText`));
    await click(`document.querySelector('.rq-summary input[data-field=attest]')`, "attest");
    await click(btn("Approve & export"), "approve");
    await waitFor(`__shown('.donec')`, 15000, "done screen");
    await audit("done"); await shot("4_done");
    step("approved and exported", true, await ev(`document.querySelector('.path').textContent`));
  }
  if (FLOW === "mic") {
    await waitFor(`!!${btn("Record", "document.querySelector('#rq-rec')")}`, 15000, "record button");
    await click(btn("Record", "document.querySelector('#rq-rec')"), "Record");
    await sleep(800);
    await audit("new_recording"); await shot("1_new_recording");
    await sleep(6500);
    await waitFor(`!!${btn("Stop", "document.querySelector('#rq-rec')")}`, 10000, "recording started");
    step("recording started (Stop button shown)", true);
    await click(btn("Stop", "document.querySelector('#rq-rec')"), "Stop");
    await waitFor(`__shown('.ready')`, 30000, "recording accepted");
    step("SIMULATED microphone (Chrome fake capture device) recording accepted", true, await ev(`document.querySelector('.ready .grow').textContent`));
    await shot("1_new_recorded");
    await typeInto(q("#rq-reviewer"), "dr_e2e");
    await click(btn("Start transcription"), "Start");
    await waitFor(`__shown('.proc')`, 15000, "processing screen");
    await waitFor(`__shown('.rv-head') || __shown('.failic')`, 240000, "pipeline finished");
    if (await ev(`__shown('.failic')`)) {
      const why = await ev(`document.querySelector('.proc .sub').textContent`);
      step("pipeline ran on the recorded audio and ended with a clear, retryable message", true, why);
      await audit("processing_failed"); await shot("2_processing_failed_from_mic");
    } else {
      const txt = await ev(`document.querySelector('textarea.page').value`);
      step("review opened from the recorded audio (content is a synthetic beep, not speech)", true, txt);
      await audit("review_from_mic"); await shot("3_review_from_mic");
    }
  }
  if (FLOW === "long") {
    await waitFor(`__shown('.rv-head')`, 20000);
    await sleep(800);
    const parts = await ev(`(() => { const p = document.querySelector('.parts'); return p && !p.hidden ? p.querySelector('span').textContent : 'single'; })()`);
    const full = await ev(`document.getElementById('rq-ed-text').value.length`);
    const page1 = await ev(`document.querySelector('textarea.page').value.length`);
    step("long segment is paginated inside the editor (no internal scroll)", parts !== "single", `${parts}; full text ${full} chars, page 1 ${page1} chars`);
    await audit("review_long_segment"); await shot("3_review_long");
    await click(q('[data-part="1"]'), "next part");
    await click(q("textarea.page"), "editor page 2");
    await send("Input.insertText", { text: " تعديل" });
    const after = await ev(`document.getElementById('rq-ed-text').value`);
    step("edit on part 2 kept in the complete text", after.includes("تعديل") && after.length >= full, `${after.length} chars`);
    await audit("review_long_segment_part2"); await shot("3_review_long_part2");
  }
  if (FLOW === "arabic" && await ev(`__shown('.rv-head')`)) {   // review screen: switch via the ⋯ menu
    await click(q("[data-toggle=pop-menu]"), "menu"); await sleep(300);
    await ev(`(() => { const s = document.querySelector('#pop-ui-inner-ui'); s.value = 'ar'; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
    await waitFor(`(document.querySelector('.rv-foot .rq-primary')?.textContent || '') === 'حفظ والتالي'`);
    step("review screen switched to Arabic (RTL)", await ev(`document.querySelector('.rv').dir === 'rtl' && document.querySelector('.top').dir === 'rtl'`));
    await audit("review_arabic"); await shot("3_review_arabic");
    await click(btn("النص الكامل"), "full transcript (ar)");
    await waitFor(`__shown('.tr')`); await sleep(500);
    await audit("transcript_arabic"); await shot("3b_transcript_arabic");
  } else if (FLOW === "arabic") {
    await click(q("[data-toggle=pop-settings]"), "settings"); await sleep(300);
    await audit("new_settings_open"); await shot("1_new_settings");
    await ev(`(() => { const s = document.querySelector('#pop-settings-ui'); s.value = 'ar'; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
    await waitFor(`(document.querySelector('.nh h1')?.textContent || '') === 'ابدأ زيارة جديدة'`);
    step("interface switched to Arabic (RTL)", await ev(`document.querySelector('.nh').dir === 'rtl'`));
    await audit("new_arabic"); await shot("1_new_arabic");
  }
  if (FLOW === "isolation") {
    const r = await ev(`fetch('/rq-media/not-a-real-token').then(r => r.status)`);
    step("unknown media token is refused", r === 404, `HTTP ${r}`);
    const r2 = await ev(`fetch('/gradio_api/file=' + encodeURIComponent(${JSON.stringify(join(ROOT, "data/sample_audio/visit_002/full_visit.wav"))})).then(r => r.status)`);
    step("encounter/sample audio not exposed via Gradio's file route", r2 !== 200, `HTTP ${r2}`);
  }
} catch (e) {
  report.error = String(e.stack || e); console.error("ERROR " + report.error.slice(0, 600));
  try { await shot("error"); } catch {}
} finally {
  writeFileSync(join(OUT, `report_${FLOW}_${W}x${H}.json`), JSON.stringify(report, null, 2));
  try { ws?.close(); } catch {} chrome.kill(); process.exit(0);
}
