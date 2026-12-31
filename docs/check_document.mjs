#!/usr/bin/env node
// Opens a document of «Diagrams and analysis» in a real Chrome and says, as one line of JSON, what its page managed to do.
//
//   node docs/check_document.mjs <address of a project page> <width> [diagram]
//
// Clicks the first «Open», waits for what the document posts to the dashboard, measures the dialog, waits for the document's attempts
// to leave, closes the dialog and looks at the dashboard again. With «diagram» it first measures the «New diagram» window, and then clicks in
// the middle of the open document, as a person would on a link of the drawing. Used by tests/test_document_sandbox.py. Needs Node 22+ and Chrome.
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Cdp, findChrome, sleep } from "./cdp.mjs";

const [url, width, diagram] = [process.argv[2], Number(process.argv[3]), process.argv[4] === "diagram"];
if (!url || !(width > 0)) { console.error("usage: node docs/check_document.mjs <address> <width>"); process.exit(2); }
const HEIGHT = 800, LEAVE_MS = 2500;

const LAYOUT = `(() => {
  const d = document.querySelector("#dgmD"), box = (e) => { const r = e.getBoundingClientRect(); return { w: r.width, h: r.height, left: r.left, right: r.right, top: r.top, bottom: r.bottom }; };
  const block = document.querySelector("#pj-diagrams").closest("section");
  return { width: innerWidth, free: document.documentElement.clientWidth, height: innerHeight, pageWidth: document.documentElement.scrollWidth, dialogWidth: d.scrollWidth, frame: box(d.querySelector("iframe")), close: box(document.querySelector("#dgmClose")),
    sandbox: d.querySelector("iframe").getAttribute("sandbox"), buttons: [...block.querySelectorAll("button,summary")].filter((e) => e.offsetParent).map(box) };
})()`;

const FORM = `(() => {
  const d = document.querySelector("#dgmNewD"), box = (e) => { const r = e.getBoundingClientRect(); return { w: r.width, h: r.height, left: r.left, right: r.right, top: r.top, bottom: r.bottom }; };
  return { ...box(d), inner: d.scrollWidth, outer: d.clientWidth, text: d.innerText, fields: [...d.querySelectorAll("select,input,button")].map(box) };
})()`;

async function form(page) {
  await page.eval(`document.querySelector('[data-dgmact="new"]').click()`);
  await page.waitFor(`document.querySelector("#dgmNewD").open && !!document.querySelector("#dgmModel select")`);
  const got = await page.eval(FORM);
  await page.eval(`document.querySelector("#dgmCancel").click()`);
  return got;
}

// again until the document says it was clicked: right after it loads, the frame may not be on the screen yet
async function clickInside(page, frame) {
  const at = { x: frame.left + frame.w / 2, y: frame.top + frame.h / 2, button: "left", clickCount: 1 };
  for (let i = 0; i < 20 && (await page.eval(`window.__said.length`)) < 2; i++) {
    for (const type of ["mousePressed", "mouseReleased"]) await page.send("Input.dispatchMouseEvent", { type, ...at });
    await sleep(200);
  }
}

async function check(page) {
  await page.send("Page.navigate", { url });
  await page.waitFor(`!!document.querySelector('[data-dgmact="open"]')`);
  const asked = diagram ? { form: await form(page) } : {};
  await page.eval(`(window.__said = [], addEventListener("message", (e) => __said.push({ origin: e.origin, data: e.data })), document.querySelector('[data-dgmact="open"]').click())`);
  await page.waitFor(`window.__said.length > 0`);
  const layout = await page.eval(LAYOUT);
  if (diagram) {
    asked.note = await page.eval(`document.querySelector("#dgmNote").innerText`);
    await clickInside(page, layout.frame);
  }
  await sleep(LEAVE_MS);
  const said = await page.eval(`window.__said`);
  await page.eval(`document.querySelector("#dgmClose").click()`);
  await page.waitFor(`!document.querySelector("#dgmD").open && !document.querySelector("iframe")`, 20);
  return { ...asked, said, layout, address: await page.eval(`location.href`), history: await page.eval(`history.length`) };
}

async function main() {
  const profile = mkdtempSync(join(tmpdir(), "chief-doc-")), portFile = join(profile, "DevToolsActivePort");
  const chrome = spawn(findChrome(), ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--remote-debugging-port=0",
    `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
  const ended = new Promise((r) => chrome.on("exit", r));
  let ws;
  try {
    for (let i = 0; i < 100 && !(existsSync(portFile) && readFileSync(portFile, "utf8").includes("\n")); i++) await sleep(100);
    const port = readFileSync(portFile, "utf8").split("\n")[0];
    const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" })).json();
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((r) => (ws.onopen = r));
    const page = new Cdp(ws);
    await page.send("Page.enable");
    await page.send("Emulation.setDeviceMetricsOverride", { width, height: HEIGHT, deviceScaleFactor: 2, mobile: width <= 640 });
    if (width <= 640) await page.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
    if (width <= 640) await page.send("Emulation.setEmulatedMedia", { features: [{ name: "pointer", value: "coarse" }, { name: "hover", value: "none" }] });
    const out = await check(page), open = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    console.log(JSON.stringify({ ...out, tabs: open.filter((t) => t.type === "page" && t.url !== "about:blank").length }));
  } finally {
    try { ws.send(JSON.stringify({ id: 0, method: "Browser.close" })); } catch { chrome.kill(); }
    if ((await Promise.race([ended, sleep(5000).then(() => "late")])) === "late") chrome.kill("SIGKILL");
    for (let i = 0; i < 20 && existsSync(profile); i++) {        // its helper processes may still be writing for a moment
      try { rmSync(profile, { recursive: true, force: true }); } catch { await sleep(200); }
    }
  }
}

main().then(() => process.exit(0), (e) => { console.error(e); process.exit(1); });
