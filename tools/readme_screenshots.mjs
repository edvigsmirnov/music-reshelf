// Saves the README screenshots docs/images/playlist.png and docs/images/discography.png from the demo app.
// Needs Node 22 or newer (global fetch and WebSocket), the demo app (`music-reshelf --demo`) and a headless
// Chromium with a DevTools port and a fresh profile, for example:
//   chromium --headless=new --remote-debugging-port=9333 --user-data-dir=<scratch> --hide-scrollbars about:blank
// Usage: node tools/readme_screenshots.mjs <devtools-port> <app-url> <out-dir>
// Closes that Chromium when done. The shots depend on the playlists of FakeBackend's default seed.
import { writeFileSync } from "node:fs";

const [port, appUrl, outDir] = process.argv.slice(2);
const CSS_WIDTH = 1120, CSS_HEIGHT = 860, SCALE = 1.3;   // 1456 px wide, like docs/images/sign-in.png

async function pageSocketUrl() {
  for (const host of ["127.0.0.1", "[::1]"]) {
    try {
      const targets = await (await fetch(`http://${host}:${port}/json`)).json();
      const page = targets.find((t) => t.type === "page");
      if (page) return page.webSocketDebuggerUrl;
    } catch { /* try the next host */ }
  }
  throw new Error("no DevTools page target");
}

const ws = new WebSocket(await pageSocketUrl());
await new Promise((resolve) => ws.addEventListener("open", resolve, { once: true }));
let nextId = 1;
const pending = new Map();
ws.addEventListener("message", (e) => {
  const msg = JSON.parse(e.data);
  if (msg.id && pending.has(msg.id)) {
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
  }
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = nextId++;
  pending.set(id, { resolve, reject });
  ws.send(JSON.stringify({ id, method, params }));
});

async function evaluate(expression) {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(`${expression}: ${r.exceptionDetails.exception?.description}`);
  return r.result.value;
}

async function waitFor(expression, what, timeoutMs = 15000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (await evaluate(expression)) return;
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`timed out waiting for ${what}`);
}

// Center of the first element matching the selector whose text contains `text` (any text when empty).
async function centerOf(selector, text = "") {
  const box = await evaluate(`(() => {
    const el = [...document.querySelectorAll(${JSON.stringify(selector)})]
      .find((e) => e.offsetParent !== null && e.textContent.includes(${JSON.stringify(text)}));
    if (!el) return null;
    el.scrollIntoView({ block: "nearest" });
    const r = el.getBoundingClientRect();
    return { x: r.left + Math.min(r.width / 2, 60), y: r.top + r.height / 2 };
  })()`);
  if (!box) throw new Error(`no visible ${selector} with text "${text}"`);
  return box;
}

const MODIFIER = { none: 0, ctrl: 2, shift: 8 };
async function click(selector, text = "", modifier = "none") {
  const { x, y } = await centerOf(selector, text);
  const common = { x, y, button: "left", clickCount: 1, modifiers: MODIFIER[modifier] };
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
  await send("Input.dispatchMouseEvent", { type: "mousePressed", ...common });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", ...common });
  await new Promise((r) => setTimeout(r, 250));
}

async function shoot(name) {
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: 150, y: 900 });   // empty sidebar space
  await new Promise((r) => setTimeout(r, 400));
  const { data } = await send("Page.captureScreenshot", { format: "png" });
  writeFileSync(`${outDir}/${name}.png`, Buffer.from(data, "base64"));
  console.log(`saved ${name}.png`);
}

const panelShown = `!document.querySelector("#panel").hidden && getComputedStyle(document.querySelector("#panel")).display !== "none"`;

await send("Emulation.setDeviceMetricsOverride",
  { width: CSS_WIDTH, height: CSS_HEIGHT, deviceScaleFactor: SCALE, mobile: false });
await send("Page.navigate", { url: appUrl });
await waitFor(`document.querySelectorAll(".pl-item").length > 3`, "playlist list");

// Shot 1: a playlist with a selection, panel closed.
if (await evaluate(panelShown)) await click("#btn-panel");
await click(".pl-item", "Electronic gems");
await waitFor(`document.querySelectorAll("#tbody tr.row").length > 20`, "track rows");
await new Promise((r) => setTimeout(r, 4000));   // background year lookups fill the Year column
await click("#tbody tr.row[data-i='3'] td.c-artist");
await click("#tbody tr.row[data-i='5'] td.c-artist", "", "shift");
await click("#tbody tr.row[data-i='1'] td.c-artist", "", "ctrl");
await waitFor(`document.querySelectorAll("#tbody tr.row.sel").length === 4`, "four selected rows");
await waitFor(`!document.querySelector("#selbar").hidden`, "selection bar");
await shoot("playlist");

// Shot 2: an artist discography next to the playlist it is compared with.
if (!(await evaluate(panelShown))) await click("#btn-panel");
await click(".pl-item", "Best of 90s");
await waitFor(`document.querySelector("#pl-title").textContent.includes("Best of 90s")`, "Best of 90s");
await click("#panel button", "Artists");
await evaluate(`(() => { const q = document.querySelector("#search-q"); q.value = "Massive Attack";
  document.querySelector("#search-form").requestSubmit(); })()`);
await waitFor(`[...document.querySelectorAll("#results *")].some((e) => e.textContent.trim() === "Massive Attack")`, "artist result");
await click("#results [class]", "Massive Attack");
await waitFor(`document.querySelector("#results").textContent.includes("Add all missing")`, "discography");
await click("#results button", "Unfolded");
await waitFor(`document.querySelector("#results").textContent.includes("other version")`, "unfolded tracks");
await shoot("discography");

// The Chromium snap ignores outside signals, so close it through the browser target.
const version = await (await fetch(new URL("/json/version", ws.url.replace("ws:", "http:")))).json();
const browserWs = new WebSocket(version.webSocketDebuggerUrl);
await new Promise((resolve) => browserWs.addEventListener("open", resolve, { once: true }));
browserWs.send(JSON.stringify({ id: 1, method: "Browser.close" }));
await new Promise((r) => setTimeout(r, 500));
process.exit(0);
