#!/usr/bin/env node
// Checks the dashboard on an emulated Android phone (360×800, touch), on the demo server. No dependencies: Chrome over the DevTools protocol.
//
//   node docs/check_mobile.mjs                  # prints OK and exits 0, or one problem per line and exits 1
//   node docs/check_mobile.mjs --inject-small   # adds a 20×20 button first (proves the check reports it)
//   CHROME_PATH=/path/to/chrome PYTHON=python3 node docs/check_mobile.mjs
//
// What it checks, on Today (cards open, questions form included), the «⋯» menu, «New request» and «Settings»:
// no sideways scroll; every visible control at least 44×44 px; text at least 12 px; header at most 64 px high with the six menu controls;
// with a 300 px keyboard the dialog's action row stays on screen and a toast sits above it. Needs Node 22+, Python, and Chrome/Chromium/Edge.
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { Cdp, findChrome, sleep, waitHttp } from "./cdp.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const W = 360, H = 800, KEYBOARD_H = 500, TARGET = 44, MIN_TEXT = 12, MAX_HEADER = 64;
const MENU_IDS = ["addProjBtn", "notifBtn", "setBtn", "langSw", "curInfo", "curBtn", "costsBtn"];
const PYTHON = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
const INJECT = process.argv.includes("--inject-small");

// Runs in the page. `scope` is a CSS selector of the part to measure (an open dialog, or main and the header); returns problem strings.
const MEASURE = `window.__measure = (view, scope) => {
  const out = [], T = ${TARGET}, MIN = ${MIN_TEXT};
  const name = (e) => e.id ? "#" + e.id : e.tagName.toLowerCase() + (e.className && typeof e.className === "string" ? "." + e.className.trim().split(/\\s+/).join(".") : "")
    + (e.textContent.trim() ? ' "' + e.textContent.trim().slice(0, 24) + '"' : "");
  const shown = (e) => { if (!e.isConnected) return false; const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return s.visibility !== "hidden" && s.display !== "none" && r.width > 0 && r.height > 0 && (e.offsetParent !== null || s.position === "fixed" || e.closest("dialog[open],[popover]")); };
  const roots = [...document.querySelectorAll(scope)];
  if (document.documentElement.scrollWidth > innerWidth) out.push(view + ": page scrolls sideways (" + document.documentElement.scrollWidth + " > " + innerWidth + ")");
  for (const d of document.querySelectorAll("dialog[open]")) if (d.scrollWidth > d.clientWidth + 1) out.push(view + ": dialog #" + d.id + " scrolls sideways");
  for (const root of roots) {
    for (const e of root.querySelectorAll("button,a[href],input,select,textarea,summary,[role=button]")) {
      if (!shown(e) || e.closest("[hidden],details:not([open]) > :not(summary)")) continue;
      const s = getComputedStyle(e);
      if (s.pointerEvents === "none" || e.type === "hidden") continue;
      const parentText = (e.parentElement?.textContent || "").trim().length, own = e.textContent.trim().length;
      if (s.display === "inline" || (s.display === "inline-block" && !e.classList.contains("btn") && parentText > own + 20)) continue;   // a link in a sentence
      let r = e.getBoundingClientRect();
      const pa = getComputedStyle(e, "::after");     // a link whose ::after covers its whole row (the Projects list): the row is the target
      if (pa.content !== "none" && pa.position === "absolute" && e.offsetParent && e.offsetParent !== document.body) r = e.offsetParent.getBoundingClientRect();
      const lab = e.matches("input,select") && e.closest("label");
      if (lab) { const lr = lab.getBoundingClientRect(); if (lr.height >= T && lr.width >= T) continue; }
      if (r.width < T - 0.5 || r.height < T - 0.5) out.push(view + ": small target " + name(e) + " (" + Math.round(r.width) + "×" + Math.round(r.height) + ")");
    }
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, { acceptNode: (n) => n.nodeValue.trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT });
    const small = new Set();
    while (walk.nextNode()) { const p = walk.currentNode.parentElement; if (!p || small.has(p) || ["SCRIPT", "STYLE", "OPTION"].includes(p.tagName) || !shown(p)) continue;
      const fs = parseFloat(getComputedStyle(p).fontSize); if (fs < MIN - 0.01) { small.add(p); out.push(view + ": small text " + name(p) + " (" + fs + "px)"); } }
  }
  return out;
};`;

const visible = (sel) => `(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return false; const r = e.getBoundingClientRect();
  return getComputedStyle(e).display !== "none" && r.width > 0 && r.height > 0; })()`;

// Settings → «Models», on the demo's `qwen` profile (its server is off): what is not saved survives another load of Settings; a save warns
// about the server that is off and is what «New request» shows next.
async function checkModels(page, measure) {
  const problems = [], menu = (phase) => `document.querySelector('#setModels select[data-md="pm"][data-key="${phase}"]')`;
  const reviewDefault = async () => {
    await page.eval(`(() => { document.querySelector("#setD").close(); openNewRequest(); document.querySelector("#nfModels").open = true; })()`);
    await sleep(600);
    const text = await page.eval(`document.querySelector('#nfModelRows select[data-phase="review"] option').textContent`);
    await page.eval(`(() => { document.querySelector("#newF").close(); document.querySelector("#setBtn").click(); })()`);
    await page.waitFor(`document.querySelector("#setD").open && !!${menu("review")}`);
    return text;
  };
  const before = await reviewDefault();
  await page.eval(`(() => { const s = ${menu("review")}; s.value = "=qwen"; s.dispatchEvent(new Event("change", { bubbles: true })); })()`);
  await page.eval(`loadSettings()`);
  if (await page.eval(`${menu("review")}.value`) !== "=qwen") problems.push("models: a choice that is not saved is lost when Settings loads again");
  await page.eval(`document.querySelector('#setModels [data-mdb="save"]').click()`);
  await page.waitFor(`!!document.querySelector("#setModels .mdwarn") && !document.querySelector('#setModels [data-mdb="discard"]')`);
  await page.eval(`document.querySelector("#setModels .mdadv > summary").click()`);
  await page.eval(`document.querySelector('#setModels [data-mdb="add"]').click()`);   // an exception, not saved: its line is measured too
  await sleep(300);
  if (!(await page.eval(`document.querySelector("#setModels .mdadv").open && !!document.querySelector("#setModels .mdexc.chg")`)))
    problems.push("models: the new exception is not shown in «Advanced»");
  await measure("settings, models", "#setD");
  for (const o of await page.eval(`[...document.querySelectorAll("#setModels *")].filter((e) => { const r = e.getBoundingClientRect();
      return r.width > 0 && r.right > innerWidth + 0.5; }).slice(0, 3).map((e) => e.tagName.toLowerCase() + "." + e.className)`))
    problems.push(`settings, models: ${o} sticks out of the screen`);
  await page.eval(`document.querySelector('#setModels [data-mdb="discard"]').click()`);
  const after = await reviewDefault();
  if (before.includes("qwen") || !after.includes("qwen")) problems.push(`models: «New request» shows «${after}» after the save (before: «${before}»)`);
  return problems;
}

// «Model profiles»: the form of a new one and the one of `qwen`, both measured. The demo refuses to save, so «Save» is not pressed.
async function checkProfiles(page, measure) {
  const problems = [], click = (sel) => page.eval(`document.querySelector('#setProfiles ${sel}').click()`);
  const look = async (view) => {
    await sleep(200);
    await measure(view, "#setD");
    for (const o of await page.eval(`[...document.querySelectorAll("#setProfiles *")].filter((e) => { const r = e.getBoundingClientRect();
        return r.width > 0 && r.right > innerWidth + 0.5; }).slice(0, 3).map((e) => e.tagName.toLowerCase() + "." + e.className)`))
      problems.push(`${view}: ${o} sticks out of the screen`);
  };
  await click('[data-pfb="new"]');
  await page.eval(`(() => { const set = (k, v) => { const i = document.querySelector('#setProfiles [data-pf="' + k + '"]'); i.value = v; i.dispatchEvent(new Event("input", { bubbles: true })); };
    set("base_url", "http://a-rather-long-server-name.example.internal:4000/anthropic"); set("cost", "prices"); set("name", "typed"); })()`);
  await page.eval(`loadSettings()`);
  if (await page.eval(`document.querySelector('#setProfiles [data-pf="name"]').value`) !== "typed") problems.push("profiles: what was typed is lost when Settings loads again");
  if (!(await page.eval(`document.querySelector('#setProfiles [data-pf="health"]').value.endsWith("/anthropic/v1/models")`))) problems.push("profiles: the health address did not follow the API's");
  await look("settings, new profile");
  await click('[data-pfb="cancel"]');
  await click('[data-pfb="edit"][data-name="qwen"]');
  if (!(await page.eval(`!!document.querySelector('#setProfiles [data-pf="settings"]')`))) problems.push("profiles: the form of qwen did not open");
  await look("settings, edit profile");
  await click('[data-pfb="cancel"]');
  return problems;
}

async function check(page) {
  const problems = [];
  const measure = async (view, scope) => problems.push(...await page.eval(`__measure(${JSON.stringify(view)}, ${JSON.stringify(scope)})`));
  await page.eval(MEASURE);
  if (INJECT) await page.eval(`(() => { const b = document.createElement("button"); b.id = "x"; b.style.cssText = "width:20px;height:20px;min-width:0;min-height:0;padding:0";
    const w = document.createElement("div"); w.append(b); document.querySelector("main").append(w); })()`);   // its own box: not «a link in a sentence»

  // Today, every card open (the «Two-factor login» card carries the questions form)
  if (await page.eval(`document.querySelectorAll("#feats article.feat:not(.collapsed)").length`)) problems.push("cards: one is open when the page opens");
  await page.eval(`document.querySelector("#collAll").click()`);
  if (await page.eval(`document.querySelectorAll("#feats article.feat.collapsed").length`)) problems.push("cards: one stays collapsed after «Expand all»");
  await sleep(300);
  await measure("today", ".top, main");

  // the tabs can be seen and tapped (a header item that grows must not squeeze them to nothing), and nothing in the header row
  // sticks out of the screen
  for (const t of await page.eval(`[...document.querySelectorAll(".tabs a")].map((a) => { const r = a.getBoundingClientRect(), p = a.parentElement.getBoundingClientRect();
      return { id: a.id, w: Math.round(Math.min(r.right, p.right, innerWidth) - Math.max(r.left, p.left, 0)) }; })`))
    if (t.w < TARGET - 0.5) problems.push(`header: tab #${t.id} shows ${t.w} px of its width (at least ${TARGET})`);
  for (const id of await page.eval(`[...document.querySelectorAll(".top-in > *, .stats > *")].filter((e) => { const r = e.getBoundingClientRect();
      return r.width > 0 && r.right > innerWidth + 0.5; }).map((e) => e.id || e.className)`))
    problems.push(`header: ${id} sticks out of the screen`);
  // cards: the collapse toggle sits at the top of its card, not on a line of its own
  for (const n of await page.eval(`[...document.querySelectorAll("article.feat")].filter((a) => { const b = a.querySelector(".cardtg");
      return b && b.getBoundingClientRect().top - a.getBoundingClientRect().top > 24; }).length`) ? [1] : [])
    problems.push("cards: the collapse toggle is on a line of its own, not in the card's corner");
  // workers: no table wider than its box (the 5-column table does not fit a phone)
  if (await page.eval(`[...document.querySelectorAll("#workers .wrap")].some((w) => w.scrollWidth > w.clientWidth + 1)`))
    problems.push("workers: the table is wider than the screen");

  // the other pages: Projects, one project, Pipelines
  for (const [view, hash, ready] of [["projects", "#/projects", `document.querySelectorAll("#projectsView .prow").length >= 3`],
                                     ["project", "#/project/Storefront", `!!document.querySelector("#projectView .pj")`],
                                     ["pipelines", "#/pipelines", `document.querySelectorAll("#pipelinesView .prow").length >= 3`]]) {
    await page.eval(`location.hash = ${JSON.stringify(hash)}`);
    await page.waitFor(ready);
    await sleep(400);
    await measure(view, ".top, main");
    const out = await page.eval(`[...document.querySelectorAll("main *")].filter((e) => { const r = e.getBoundingClientRect();
        return r.width > 0 && r.right > innerWidth + 0.5 && !e.closest("pre,.wrap,.tw,.tabs"); }).slice(0, 3).map((e) => e.tagName.toLowerCase() + "." + String(e.className).trim().replace(/\\s+/g, "."))`);
    for (const o of out) problems.push(`${view}: ${o} sticks out of the screen`);
  }
  // Pipelines: in each row the buttons are under the name, not squeezed beside it
  if (await page.eval(`[...document.querySelectorAll("#pipelinesView .prow")].some((r) => { const a = r.querySelector(".pacts .btn"), n = r.querySelector(".pc");
      return a && a.getBoundingClientRect().top < n.getBoundingClientRect().bottom - 1; })`))
    problems.push("pipelines: a row's buttons sit beside the name instead of under it");
  await page.eval(`location.hash = ""`);
  await page.waitFor(`document.querySelectorAll("article.feat").length >= 5`);
  await sleep(300);

  // header and the «⋯» menu
  const header = await page.eval(`Math.round(document.querySelector(".top").getBoundingClientRect().height)`);
  if (header > MAX_HEADER) problems.push(`header: ${header} px high (at most ${MAX_HEADER})`);
  if (await page.eval(visible("#topBar"))) problems.push("menu: the toolbar shows before «⋯» is tapped");
  await page.eval(`document.querySelector("#moreBtn").click()`);
  await sleep(200);
  const missing = await page.eval(`${JSON.stringify(MENU_IDS)}.filter((id) => { const e = document.getElementById(id);
    if (!e) return true; if (e.hidden || (id === "curInfo" && !e.textContent.trim())) return false; const r = e.getBoundingClientRect(); return !(r.width > 0 && r.height > 0); })`);
  for (const id of missing) problems.push(`menu: #${id} is not shown in the «⋯» menu`);
  await measure("menu", "#topBar");
  await page.eval(`document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))`);
  await sleep(150);
  if (await page.eval(visible("#topBar"))) problems.push("menu: Esc does not close it");
  await page.eval(`document.querySelector("#moreBtn").click()`);
  await page.eval(`document.querySelector("#moreBtn").click()`);
  await sleep(150);
  if (await page.eval(visible("#topBar"))) problems.push("menu: a second tap on «⋯» does not close it");
  await page.eval(`document.querySelector("#moreBtn").click()`);
  await page.eval(`document.querySelector("#tabProjects").click()`);
  await sleep(200);
  if (await page.eval(visible("#topBar"))) problems.push("menu: tapping a tab does not close it");
  await page.eval(`document.querySelector("#tabToday").click()`);
  await page.waitFor(`document.querySelectorAll("article.feat").length >= 5`);

  // the project filter: opens, ticks two projects, shows only their requests, closes with a tap outside, clears
  await page.eval(`document.querySelector("#pickBtn").click()`);
  await sleep(150);
  await measure("project filter", "#searchBox");
  const picks = await page.eval(`(() => { const b = document.querySelector("#picks").getBoundingClientRect(), want = [...new Set(S.features.filter(isOpen).map((f) => f.project))].slice(0, 2);
    want.forEach((n) => [...document.querySelectorAll("#picks input")].find((i) => i.value === n).click());
    const wrong = lastFs.filter((f) => !want.includes(f.project)).length;
    return { fits: b.left >= 0 && b.right <= innerWidth, open: !document.querySelector("#picks").hidden, wrong, shown: lastFs.length, hash: location.hash, want }; })()`);
  if (!picks.fits || !picks.open) problems.push("filter: the list does not fit the screen, or closes on a tick");
  if (picks.wrong || !picks.shown || picks.want.length !== 2) problems.push(`filter: ${picks.wrong} request(s) of other projects are shown (${picks.shown} in all)`);
  if ((picks.hash.match(/p=/g) || []).length !== 2) problems.push(`filter: the address does not keep the choice (${picks.hash})`);
  await page.eval(`document.querySelector("main h2").click()`);
  if (await page.eval(visible("#picks"))) problems.push("filter: a tap outside does not close the list");
  await page.eval(`document.querySelector("#clear").click()`);
  if (await page.eval(`location.hash.length > 1 || lastFs.length !== S.features.length`)) problems.push("filter: «Clear filter» leaves a filter");

  // no connection: the message stays in the header, which still fits
  await page.eval(`(async () => { window.__fetch = window.fetch; window.fetch = () => Promise.reject(new Error("offline")); await load(); })()`);
  await sleep(150);
  if (!(await page.eval(visible("#stats .stat.off")))) problems.push("offline: «No connection to the server» is not shown");
  await measure("offline", ".top");
  const offH = await page.eval(`Math.round(document.querySelector(".top").getBoundingClientRect().height)`);
  if (offH > MAX_HEADER) problems.push(`offline: header ${offH} px high (at most ${MAX_HEADER})`);
  await page.eval(`(async () => { window.fetch = window.__fetch; await load(); })()`);
  await sleep(150);

  // New request, then with the keyboard up
  await page.eval(`document.querySelector("#newBtn").click()`);
  await page.waitFor(`document.querySelector("#newF").open`);
  await sleep(500);
  await measure("new request", "#newF");
  await page.send("Emulation.setDeviceMetricsOverride", { width: W, height: KEYBOARD_H, deviceScaleFactor: 3, mobile: true });
  await sleep(400);
  const row = await page.eval(`(() => { const r = document.querySelector("#newF form > .end:last-child").getBoundingClientRect(); return { top: r.top, bottom: r.bottom, h: innerHeight }; })()`);
  if (row.bottom > row.h + 0.5) problems.push(`keyboard: the action row ends at ${Math.round(row.bottom)} px, below the ${row.h} px left by the keyboard`);
  await page.eval(`toast("Click again to confirm")`);
  await sleep(200);
  const toastBottom = await page.eval(`document.querySelector("#toast").getBoundingClientRect().bottom`);
  if (toastBottom > row.top + 0.5) problems.push(`toast: it ends at ${Math.round(toastBottom)} px, over the action row (top ${Math.round(row.top)} px)`);
  await page.send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 3, mobile: true });
  await page.eval(`document.querySelector("#newF").close()`);

  // Settings
  await page.eval(`document.querySelector("#setBtn").click()`);
  await page.waitFor(`document.querySelector("#setD").open && document.querySelectorAll("#setBody section.sset").length >= 3`);
  await sleep(500);
  await measure("settings", "#setD");
  problems.push(...await checkModels(page, measure));
  problems.push(...await checkProfiles(page, measure));
  await page.eval(`document.querySelector("#setD").close()`);
  problems.push(...await checkPlace(page));
  return problems;
}

// Approving from inside a long card sends it down the list: the card that followed it is then read from its start, not from its middle.
async function checkPlace(page) {
  const problems = [], edge = `document.querySelector(".top").getBoundingClientRect().bottom`;
  const from = await page.eval(`(() => { const all = [...document.querySelectorAll("#feats article.feat")];
    const card = all.find((c, i) => i < all.length - 1 && c.querySelector('[data-act="approve"]') && c.offsetHeight > innerHeight * 1.5 && !((S.features.find((f) => f.id === c.dataset.fid) || {}).stage === "review"));
    if (!card) return null;
    card.querySelector('[data-act="approve"]').scrollIntoView({ block: "center" });
    return { id: card.dataset.fid, next: card.nextElementSibling.dataset.fid, y: scrollY }; })()`);
  if (!from) return ["place: the demo has no long card to approve"];
  const click = `document.querySelector('#feats article[data-fid="${from.id}"] [data-act="approve"]')`;
  await page.eval(`${click}.click()`);
  await sleep(300);
  await page.eval(`if (armedKey) ${click}.click()`);      // the second click, when it asks for one
  await page.waitFor(`document.querySelector("#feats article.feat").dataset.fid !== "${from.id}" && !actedOn`);
  const top = await page.eval(`Math.round(document.querySelector('#feats article[data-fid="${from.next}"]').getBoundingClientRect().top - ${edge})`);
  if (top < 0 || top > 200) problems.push(`place: after an approval the next card starts ${top} px from the header`);
  return problems;
}

// A free port each time: with a fixed one, a server left behind by another checkout would be the one that is checked.
const freePort = () => new Promise((ok, fail) => { const s = createServer(); s.once("error", fail); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => ok(port)); }); });

async function main() {
  const SERVER_PORT = await freePort(), DEBUG_PORT = await freePort();
  const chromePath = findChrome();   // before anything is started, so a missing Chrome leaves nothing running
  const profile = mkdtempSync(join(tmpdir(), "chief-mobile-"));
  const demo = join(mkdtempSync(join(tmpdir(), "chief-mobile-demo-")), "demo");
  const server = spawn(PYTHON, [join(ROOT, "app", "server.py"), "--demo", "--port", String(SERVER_PORT)],
    { stdio: "ignore", env: { ...process.env, CHIEF_DEMO_DIR: demo } });
  const chrome = spawn(chromePath, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
    `--remote-debugging-port=${DEBUG_PORT}`, `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
  const cleanup = () => { try { chrome.kill(); } catch {} try { server.kill(); } catch {} try { rmSync(profile, { recursive: true, force: true }); } catch {}
    if (existsSync(join(demo, ".chief-demo"))) { try { rmSync(dirname(demo), { recursive: true, force: true }); } catch {} } };
  process.on("exit", cleanup);
  let ws;
  try {
    await waitHttp(`http://127.0.0.1:${SERVER_PORT}/`);
    await waitHttp(`http://127.0.0.1:${DEBUG_PORT}/json/version`);
    const target = await (await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/new?about:blank`, { method: "PUT" })).json();
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((r) => (ws.onopen = r));
    const page = new Cdp(ws);
    await page.send("Page.enable");
    await page.send("Runtime.enable");
    await page.send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 3, mobile: true });
    await page.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
    await page.send("Emulation.setEmulatedMedia", { features: [{ name: "pointer", value: "coarse" }, { name: "hover", value: "none" }] });
    await page.send("Page.navigate", { url: `http://127.0.0.1:${SERVER_PORT}/?lang=en` });
    await page.waitFor(`document.querySelectorAll("article.feat").length >= 5`);
    await sleep(600);
    const problems = await check(page);
    if (problems.length) { for (const p of problems) console.log(p); process.exitCode = 1; }
    else console.log("OK");
  } finally {
    try { ws?.close(); } catch {}
    cleanup();
  }
}

main().catch((e) => { console.error(e); process.exit(2); });
