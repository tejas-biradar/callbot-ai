// Validation-page check: drives /ui in a REAL headless Chrome over the DevTools protocol - no npm packages, Node >= 22.
// It plays the domain team's second review call (feedback4); the rep LISTENS - each reply is their own words for the
// question the bot is actually asking (read from the turn response the page receives). It checks the page end to end:
// targets, a whole call with per-turn annotations, a reviewer note, the end-of-call log, and the export the page offers.
//
//   start the API (DIALOGUE_CORE=debrief), then:   node callbot/apps/ui_check.js [out-dir]
//   env: UI_URL (default http://127.0.0.1:8000/ui), CHROME (path to chrome / chromium)
// Writes <out-dir>/ui_call.png (the page after the call) and <out-dir>/ui_export.md. Exit code 1 on any failure or
// JavaScript error on the page.
const { spawn } = require("child_process");
const fs = require("fs");
const path = require("path");
const os = require("os");

const OUT = process.argv[2] || ".";
const CHROME = process.env.CHROME || [
  "C:/Program Files/Google/Chrome/Application/chrome.exe", "/usr/bin/google-chrome", "/usr/bin/chromium",
  "/usr/bin/chromium-browser", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].find((p) => fs.existsSync(p));
const PORT = 9223;
const UI = process.env.UI_URL || "http://127.0.0.1:8000/ui";

// The domain team's second review call (feedback4), keyed by the question the bot asks.
const CALL_2 = {
  greet_ready: ["yes just a momnet"], pause: ["I have met with dr shah"], id_who: ["I have met with dr shah"],
  id_name: ["shah gouse"], id_spell_last: ["s-h-a-h"], id_city_state: ["boston medical center"],
  id_confirm_as_provided: ["yes"],
  opener_broad: ["Doctor Shah has one possible INLEXZO patient. The patient is BCG-unresponsive, but the main issue right now is coverage change. The office wasn't ready to put anything on the calendar until that step is clearer."],
  decision_status: ["He is delayed until the access step is resolved. He wants to move forward after the approval comes through."],
  access_blocker: ["Coverage changed recently, so the office is rechecking what the patient responsibility will look like. They were not ready to lock procedure timing until that is resolved."],
  insertion_scheduled: ["no they want to schedule once the approval comes"], site_and_support: ["not at the moment"],
  insertion_support: ["not at the moment"],
  profile_criteria: ["he said he uses the indication and NCCN guidance when deciding. He was talking about the appropriate post-BCG patient, not a wider patient group."],
  profile_post_bcg: ["we did not get into that"], challenge_sweep: ["no we havent discussed"],
  challenge_sweep_besides: ["no we havent discussed"], close: ["yes"],
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws, seq = 0;
const pending = new Map();
const problems = [];

function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

async function evaluate(expression) {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error("page error: " + JSON.stringify(r.exceptionDetails).slice(0, 400));
  return r.result.value;
}

async function until(expression, what, timeoutMs = 120000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    if (await evaluate(expression)) return;
    await sleep(300);
  }
  throw new Error("timed out waiting for: " + what);
}

(async () => {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "cdp-"));
  const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
    "--no-first-run", "--no-default-browser-check", "--window-size=1280,1000", "about:blank"], { stdio: "ignore" });
  try {
    let target;
    for (let i = 0; i < 50 && !target; i++) {
      try { target = await (await fetch(`http://127.0.0.1:${PORT}/json/new?${UI}`, { method: "PUT" })).json(); }
      catch (_) { await sleep(200); }
    }
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((r) => ws.addEventListener("open", r, { once: true }));
    ws.addEventListener("message", (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && pending.has(m.id)) {
        const p = pending.get(m.id); pending.delete(m.id);
        m.error ? p.reject(new Error(m.error.message)) : p.resolve(m.result);
      } else if (m.method === "Runtime.exceptionThrown") {
        problems.push("JS exception: " + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
      } else if (m.method === "Runtime.consoleAPICalled" && m.params.type === "error") {
        problems.push("console.error: " + m.params.args.map((a) => a.value ?? a.description).join(" "));
      }
    });
    await send("Runtime.enable");
    await send("Page.enable");
    await until("document.readyState === 'complete'", "page load");
    await until("document.querySelectorAll('#target option').length > 0 && !document.getElementById('start').disabled",
                "the target list and an enabled Start button");
    const meta = await evaluate("document.getElementById('build').textContent + ' | ' + document.getElementById('models').textContent");
    const targetText = await evaluate("document.getElementById('target').selectedOptions[0].textContent");

    // record what the page receives, without changing the page
    await evaluate(`window.__turns = []; const __f = window.fetch;
      window.fetch = async (...a) => { const r = await __f(...a);
        if (String(a[0]).endsWith('/turn')) r.clone().json().then(j => window.__turns.push(j)); return r; }; true`);
    await evaluate("document.getElementById('reviewer').value = 'browser-check'; document.getElementById('start').click(); true");
    await until("document.querySelectorAll('.msg.bot').length === 1", "the greeting");

    const used = {};
    let node = "greet_ready", turns = 0, noted = false;
    for (; turns < 30; turns++) {
      const closed = await evaluate("document.getElementById('state').textContent.startsWith('Call ended')");
      if (closed) break;
      const pool = CALL_2[node] || ["Nothing more on that."];
      const reply = pool[Math.min(used[node] || 0, pool.length - 1)];
      used[node] = (used[node] || 0) + 1;
      const before = await evaluate("window.__turns.length");
      await evaluate(`document.getElementById('say').value = ${JSON.stringify(reply)};
        document.getElementById('composer').requestSubmit(); true`);
      await until(`window.__turns.length > ${before} && !document.getElementById('send').disabled
                   || document.getElementById('state').textContent.startsWith('Call ended')`, "the bot's reply");
      const last = await evaluate("window.__turns.at(-1)");
      node = (last && last.debrief && last.debrief.node) || node;
      if (!noted && node === "access_blocker") {        // a reviewer note mid-call, as a domain reviewer would
        await evaluate(`document.getElementById('note').value = 'check that the blocker question builds on the coverage change';
          document.getElementById('addnote').click(); true`);
        await until("document.querySelectorAll('.reviewer-note').length === 1", "the reviewer note");
        noted = true;
      }
    }
    await until("document.querySelector('#logged dl') !== null", "what would be logged", 60000);

    // the export the page offers, fetched the way its Download buttons do
    const exp = await evaluate(`(async () => {
      const r = await fetch('/calls/' + state.sid + '/export?fmt=md'); const md = await r.text();
      const j = await (await fetch('/calls/' + state.sid + '/export?fmt=json')).json();
      return { md, client: j.meta.client, reviewer: j.meta.reviewer, types: j.events.map(e => e.type) };
    })()`);
    fs.writeFileSync(path.join(OUT, "ui_export.md"), exp.md);

    const transcript = await evaluate(`[...document.querySelectorAll('#log > *')].map(n =>
      n.classList.contains('bot') ? 'BOT: ' + n.textContent.replace(/^BOT/, '') :
      n.classList.contains('rep') ? 'REP: ' + n.textContent.replace(/^REP/, '') :
      n.classList.contains('notes') ? '     ' + [...n.children].map(c => c.textContent).join(' | ') :
      n.classList.contains('reviewer-note') ? 'NOTE: ' + n.textContent : n.textContent).join('\\n')`);
    const logged = await evaluate("document.getElementById('logged').innerText");
    const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
    fs.writeFileSync(path.join(OUT, "ui_call.png"), Buffer.from(shot.data, "base64"));

    console.log("page header :", meta);
    console.log("called as   :", targetText);
    console.log("turns       :", turns, "| reviewer note added:", noted);
    console.log("export      : client=" + exp.client + " reviewer=" + exp.reviewer + " events=" + JSON.stringify(exp.types));
    console.log("export has the note and the log:", exp.md.includes("REVIEWER NOTE"), exp.md.includes("What would be logged"));
    console.log("\n--- TRANSCRIPT AS SHOWN ON THE PAGE ---\n" + transcript);
    console.log("\n--- WHAT WOULD BE LOGGED (page panel) ---\n" + logged);
    console.log("\n--- PAGE PROBLEMS ---\n" + (problems.length ? problems.join("\n") : "none"));
    if (problems.length || !noted || !exp.md.includes("What would be logged")) process.exitCode = 1;
  } catch (e) {
    console.log("FAILED:", e.message);
    console.log("PAGE PROBLEMS:", problems.join("\n") || "none");
    process.exitCode = 1;
  } finally {
    try { ws && ws.close(); } catch (_) {}
    chrome.kill();
  }
})();
