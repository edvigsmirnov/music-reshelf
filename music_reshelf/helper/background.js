// Hands the music.youtube.com Cookie header to a Music ReShelf page on this computer, only after the user
// allows it in the helper's own window. Pages on localhost and 127.0.0.1 (any port) can ask; any other local
// server can too, so the window names the asking origin and nothing is sent without the user's click.

const APP_ORIGIN = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/;
const SESSION_COOKIE = "__Secure-3PAPISID";
// Well under the 5 minutes after which Chrome ends a service worker request.
const PROMPT_TIMEOUT_MS = 120_000;

// The request waiting for the user's answer: {origin, windowId, respond, timer}, or null.
let pending = null;

chrome.runtime.onMessageExternal.addListener((message, sender, sendResponse) => {
  if (!APP_ORIGIN.test(sender.origin || "")) {
    sendResponse({ ok: false, error: "This page may not use the Music ReShelf helper." });
    return false;
  }
  if (message?.type === "ping") {
    sendResponse({ ok: true, version: chrome.runtime.getManifest().version });
    return false;
  }
  if (message?.type === "getSignIn") {
    askUser(sender.origin, sendResponse);
    return true; // answers later, from finish()
  }
  sendResponse({ ok: false, error: "Unknown request." });
  return false;
});

// Messages from confirm.html, the helper's own window.
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id) return false;
  if (message?.type === "prompt") {
    // Also keeps this worker alive while the window waits for the user.
    sendResponse({ origin: pending ? pending.origin : "" });
    return false;
  }
  if (message?.type === "answer" && pending) {
    if (message.allow) {
      youtubeCookie().then(
        (cookie) => finish(cookie
          ? { ok: true, cookie }
          : { ok: false, signedOut: true,
              error: "This browser is not signed in to YouTube Music. Sign in there, then try again." }),
        (e) => finish({ ok: false, error: `The helper could not read the cookies: ${e.message || e}` }));
    } else {
      finish({ ok: false, error: "Sign-in was not allowed in the helper window." });
    }
  }
  sendResponse({});
  return false;
});

chrome.windows.onRemoved.addListener((windowId) => {
  if (pending && pending.windowId === windowId) {
    finish({ ok: false, error: "Sign-in was not allowed in the helper window." });
  }
});

async function askUser(origin, respond) {
  if (pending) {
    respond({ ok: false, error: "The helper is already asking. Answer its window first." });
    return;
  }
  pending = { origin, windowId: null, respond, timer: null };
  pending.timer = setTimeout(
    () => finish({ ok: false, error: "No answer in the helper window. Try again." }), PROMPT_TIMEOUT_MS);
  try {
    const win = await chrome.windows.create({
      url: chrome.runtime.getURL("confirm.html"), type: "popup", width: 480, height: 340, focused: true,
    });
    if (pending) pending.windowId = win.id;
  } catch (e) {
    finish({ ok: false, error: `The helper could not open its window: ${e.message || e}` });
  }
}

function finish(result) {
  if (!pending) return;
  const { respond, timer, windowId } = pending;
  pending = null;
  clearTimeout(timer);
  respond(result);
  if (windowId !== null) chrome.windows.remove(windowId).catch(() => {});
}

// The Cookie header the browser sends to music.youtube.com: one value per name, host cookies and longer paths
// first, as browsers order them.
async function youtubeCookie() {
  const cookies = await chrome.cookies.getAll({ url: "https://music.youtube.com/" });
  cookies.sort((a, b) => b.path.length - a.path.length || b.domain.length - a.domain.length);
  const byName = new Map();
  for (const c of cookies) {
    if (c.value && !byName.has(c.name)) byName.set(c.name, c.value);
  }
  if (!byName.has(SESSION_COOKIE)) return "";
  return [...byName].map(([name, value]) => `${name}=${value}`).join("; ");
}
