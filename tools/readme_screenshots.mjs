// Saves the README screenshots docs/images/playlist.png and docs/images/discography.png from the demo app, and
// docs/images/sign-in.png from a signed-out app. Needs Node 22 or newer (global fetch and WebSocket) and a headless
// Chromium with a DevTools port and a fresh profile, for example:
//   chromium --headless=new --remote-debugging-port=9333 --user-data-dir=<scratch> --hide-scrollbars about:blank
// Usage: node tools/readme_screenshots.mjs <devtools-port> <out-dir> [--demo <app-url>] [--sign-in <app-url>]
// --demo takes `music-reshelf --demo`; the shots depend on the playlists of FakeBackend's default seed.
// --sign-in takes `music-reshelf` started with a scratch --home and HOME whose only browser is Chrome with one
// empty profile (`$HOME/.config/google-chrome/Default`), and without --no-update-check, so the intro names the
// version check. Closes that Chromium when done.
import { writeFileSync } from "node:fs";

const [port, outDir, ...options] = process.argv.slice(2);
const optionValue = (name) => {
  const at = options.indexOf(name);
  return at >= 0 ? options[at + 1] : undefined;
};
const demoUrl = optionValue("--demo"), signInUrl = optionValue("--sign-in");
if (!port || !outDir || (!demoUrl && !signInUrl)) {
  console.error("usage: node tools/readme_screenshots.mjs <devtools-port> <out-dir> [--demo <app-url>] [--sign-in <app-url>]");
  process.exit(2);
}
const CSS_WIDTH = 1120, CSS_HEIGHT = 860, SCALE = 1.3;   // 1456 px wide
const SIGN_IN_SCALE = 2;   // the sign-in card is about 736 CSS px wide, so its shot is about 1470 px wide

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

const EMPTY_SIDEBAR_SPOT = { x: 150, y: 900 };

// Saves the page as <name>.png; `clip` ({x, y, width, height} in CSS px) limits it to that area. The pointer rests
// on `pointer` ({x, y} in CSS px), so an element there shows its hover look.
async function shoot(name, clip, pointer = EMPTY_SIDEBAR_SPOT) {
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", ...pointer });
  await new Promise((r) => setTimeout(r, 400));
  const { data } = await send("Page.captureScreenshot", { format: "png", ...(clip && { clip: { ...clip, scale: 1 } }) });
  writeFileSync(`${outDir}/${name}.png`, Buffer.from(data, "base64"));
  console.log(`saved ${name}.png`);
}

const panelShown = `!document.querySelector("#panel").hidden && getComputedStyle(document.querySelector("#panel")).display !== "none"`;

if (demoUrl) {
  await send("Emulation.setDeviceMetricsOverride",
    { width: CSS_WIDTH, height: CSS_HEIGHT, deviceScaleFactor: SCALE, mobile: false });
  await send("Page.navigate", { url: demoUrl });
  await waitFor(`document.querySelectorAll(".pl-item").length > 3`, "playlist list");

  // Shot 1: a playlist with a selection, panel closed.
  if (await evaluate(panelShown)) await click("#btn-panel");
  // the playlist list does not say who owns a playlist, so the sidebar's RO mark shows only once it has been read
  await click(".pl-item", "Someone else's mix");
  await waitFor(`[...document.querySelectorAll(".pl-item")].some((e) => e.textContent.includes("Someone else's mix") && e.querySelector(".ro"))`,
    "read-only mark");
  await click(".pl-item", "Electronic gems");
  await waitFor(`document.querySelectorAll("#tbody tr.row").length > 20`, "track rows");
  await new Promise((r) => setTimeout(r, 4000));   // background year lookups fill the Year column
  // on the title, since a click on an artist or album name opens it instead of selecting the row
  await click("#tbody tr.row[data-i='3'] .t-title");
  await click("#tbody tr.row[data-i='5'] .t-title", "", "shift");
  await click("#tbody tr.row[data-i='1'] .t-title", "", "ctrl");
  await waitFor(`document.querySelectorAll("#tbody tr.row.sel").length === 4`, "four selected rows");
  await waitFor(`!document.querySelector("#selbar").hidden`, "selection bar");
  // the hovered artist name shows that names are links
  await shoot("playlist", undefined, await centerOf("#tbody tr.row[data-i='8'] td.c-artist .ref"));

  // Shot 2: an artist discography, opened from an artist name in the playlist it is compared with.
  await click(".pl-item", "Best of 90s");
  await waitFor(`document.querySelector("#pl-title").textContent.includes("Best of 90s")`, "Best of 90s");
  const artistLink = `#tbody tr.row td.c-artist .ref`;
  await click(artistLink, "Massive Attack");
  await waitFor(panelShown, "panel");
  await waitFor(`document.querySelector("#results").textContent.includes("Add all missing")`, "discography");
  await click("#results button", "Unfolded");
  await waitFor(`document.querySelector("#results").textContent.includes("other version")`, "unfolded tracks");
  // the playlist's artist column is under the panel, so the hovered name is one of the panel's own links
  await shoot("discography", undefined, await centerOf("#results .r-sub .ref", "Massive Attack"));
}

// Shot 3: the sign-in card as a new user sees it, down to the "Other ways to sign in" line.
if (signInUrl) {
  await send("Emulation.setDeviceMetricsOverride",
    { width: CSS_WIDTH, height: CSS_HEIGHT, deviceScaleFactor: SIGN_IN_SCALE, mobile: false });
  await send("Page.navigate", { url: signInUrl });
  await waitFor(`document.querySelector("#auth")?.hidden === false && document.querySelector("#auth-browser").options.length > 0`,
    "sign-in screen with a browser");
  const margin = 8;
  const clip = await evaluate(`(() => {
    const card = document.querySelector("#auth .auth-card").getBoundingClientRect();
    const other = document.querySelector("#auth-other summary").getBoundingClientRect();
    return { x: card.left - ${margin}, y: card.top - ${margin}, width: card.width + 2 * ${margin},
             height: other.bottom - card.top + 2 * ${margin} };
  })()`);
  await shoot("sign-in", clip);
}

// The Chromium snap ignores outside signals, so close it through the browser target.
const version = await (await fetch(new URL("/json/version", ws.url.replace("ws:", "http:")))).json();
const browserWs = new WebSocket(version.webSocketDebuggerUrl);
await new Promise((resolve) => browserWs.addEventListener("open", resolve, { once: true }));
browserWs.send(JSON.stringify({ id: 1, method: "Browser.close" }));
await new Promise((r) => setTimeout(r, 500));
process.exit(0);
