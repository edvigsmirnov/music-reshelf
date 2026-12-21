/* Music ReShelf front end: vanilla JS, no build step. */
"use strict";

const TOKEN = window.RESHELF.token;
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const DRAG_MIME = "application/x-music-reshelf";

// Settings saved by the releases named ytmo, under "ytmo." keys, move to "reshelf." once; a newer value wins.
function moveLegacySettings() {
  for (const key of Object.keys(localStorage)) {
    if (!key.startsWith("ytmo.")) continue;
    const newKey = "reshelf." + key.slice("ytmo.".length);
    if (localStorage.getItem(newKey) === null) localStorage.setItem(newKey, localStorage.getItem(key));
    localStorage.removeItem(key);
  }
}
moveLegacySettings();

const S = {
  playlists: [],
  current: null,        // {id,title,owned,fetched_at,tracks:[...]}: `served` with `edits` laid over it
  served: null,         // the server's copy of the shown playlist
  edits: [],            // edits sent that no playlist read has shown yet; see startEdit
  sel: new Set(),       // row keys
  focusKey: null,       // row key of the keyboard focus row; also the anchor of shift-click ranges
  filter: "",
  plFilter: "",
  viewSort: null,       // {key, desc}
  searchKind: "songs",
  artist: null,         // discography shown in the panel: {browseId,name,thumb,releases:[...],fetched_at}
  album: null,          // release shown in the panel: {browseId,title,artists,releaseType,year,thumb,tracks:[...]}
  jobs: new Map(),
  pollTimer: null,
  drag: null,           // payload of the current drag (dataTransfer is unreadable during dragover)
  status: null,
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtDur = (s) => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60; return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`; };
const fmtLong = (s) => { const total = Math.round(s / 60), h = Math.floor(total / 60), m = total % 60; return h ? `${h} h ${m} min` : `${m} min`; };
const ago = (t) => { if (!t) return "never"; const d = Date.now() / 1000 - t; if (d < 60) return "just now"; if (d < 3600) return `${Math.round(d / 60)} min ago`; if (d < 86400) return `${Math.round(d / 3600)} h ago`; return new Date(t * 1000).toLocaleDateString(); };
const fmtTime = (t) => new Date(t * 1000).toLocaleString();
const fold = (s) => String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const img = (src, cls = "") => src ? `<img src="${esc(src)}" loading="lazy" alt="" class="${cls}" referrerpolicy="no-referrer">` : `<span class="noimg ${cls}"></span>`;
const typeBadge = (t) => t === "MUSIC_VIDEO_TYPE_OMV" ? `<span class="badge">video</span>` : t === "MUSIC_VIDEO_TYPE_UGC" ? `<span class="badge">upload</span>` : "";

// Artist names of a track or release as links that open the artist in the panel; a name without an id stays text.
// A track cached without artistNames links its whole artists text when it has exactly one artist id.
function artistLinksHtml(item) {
  const names = item.artistNames?.length ? item.artistNames : [item.artists];
  const ids = item.artistIds || [];
  if (names.length !== ids.length) return esc(item.artists);
  return names.map((name, n) => ids[n] ? `<a class="ref" data-go-artist="${esc(ids[n])}">${esc(name)}</a>` : esc(name)).join(", ");
}
const albumLinkHtml = (t) => t.albumId ? `<a class="ref" data-go-album="${esc(t.albumId)}">${esc(t.album)}</a>` : esc(t.album);

async function api(method, url, body) {
  let r;
  try {
    r = await fetch(url, {
      method,
      headers: { "X-Reshelf-Token": TOKEN, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    // fetch fails without an answer only when the app's own server no longer runs
    showStopped();
    throw new Error("Music ReShelf is not running. Start it again, then reload this page.");
  }
  let data = null;
  try { data = await r.json(); } catch { data = {}; }
  if (!r.ok) {
    const msg = (data && (data.error || (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)))) || r.statusText;
    // the sign-in calls show their own errors and may keep a working sign-in after a failed switch
    if (r.status === 401 && !url.startsWith("/api/auth")) showAuth(msg);
    // signedOut: the browser has no YouTube sign-in, so the sign-in screen offers to open YouTube Music
    throw Object.assign(new Error(msg), { signedOut: data?.signedOut === true });
  }
  return data;
}

// `action` ({label, run}) adds a button; such a toast stays longer and closes when the button is used.
function toast(msg, err = false, action = null) {
  const el = document.createElement("div");
  el.className = "toast" + (err ? " err" : "");
  el.textContent = msg;
  if (action) {
    const b = document.createElement("button");
    b.className = "toast-action";
    b.textContent = action.label;
    b.onclick = () => { el.remove(); action.run(); };
    el.append(b);
  }
  placeNotices();
  $("#toasts").append(el);
  setTimeout(() => el.remove(), action ? 10000 : err ? 7000 : 3500);
  return el;
}

// Job cards and toasts sit in the open panel's footer, below its result list, so they never cover its ＋ buttons.
// With the panel closed or a dialog open they float over the page, where a dialog cannot hide a toast.
function placeNotices() {
  const dialogOpen = !$("#modal-bg").hidden || !$("#confirm-bg").hidden;
  const inPanel = !$("#layout").classList.contains("no-panel") && !dialogOpen;
  const home = inPanel ? $("#panel-foot") : document.body;
  if ($("#dock").parentElement !== home) home.append($("#dock"), $("#toasts"));
}

const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message || String(e), true); } };

async function boot() {
  $("#brand").title = "Music ReShelf " + window.RESHELF.version;
  const st = await api("GET", "/api/status");
  S.status = st;
  $("#demo-badge").hidden = !st.demo;
  $("#auth-home").textContent = st.home;
  showUpdate(st.update);
  announceUpdate(st.update);
  if (!st.authed) return showAuth(st.error);
  $("#account").textContent = st.account || "";
  $("#auth").hidden = true;
  await loadPlaylists(false);
  const last = localStorage.getItem("reshelf.last");
  if (last && S.playlists.some((p) => p.id === last)) openPlaylist(last);
  pollJobs(true);
}

function showAuth(err) {
  $("#auth").hidden = false;
  $("#auth-done").hidden = true;
  $("#auth-browser-flow").hidden = false;
  $("#auth-other").hidden = false;
  const contacts = S.status?.updateCheck === false ? "requests to YouTube Music."
    : "requests to YouTube Music and a daily version check on pypi.org.";
  $("#auth-error").textContent = err && !/Not signed in/.test(err) ? err
    : `Sign in once with the browser you use for YouTube Music. Nothing leaves your computer except ${contacts}`;
  loadBrowsers().catch((e) => authMessage(e.message || String(e)));
  findHelper().then((id) => {
    signin.helper = id;
    $("#auth-helper").hidden = !id;
  });
}

// The sign-in in progress: browser and profile chosen, or the cookie the helper extension handed over; account
// index tried last, account name it gave; id of the helper extension found in this browser, or "".
const signin = { browsers: [], browser: "", profile: null, cookie: "", authuser: 0, account: "", helper: "" };

// Extension id of the Music ReShelf helper, loaded unpacked; the manifest key fixes it in every install.
const HELPER_IDS = ["dpcnnihhpicbifhadpffanmjhnlggiog"];

// The helper's answer to `message`, or null when no helper with this id is installed.
function askHelper(id, message) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage(id, message, (reply) => resolve(chrome.runtime.lastError ? null : reply));
    } catch {
      resolve(null);
    }
  });
}

// The id of the helper installed in this browser, or "". `chrome.runtime.sendMessage` exists on this page only
// when an installed extension accepts messages from it.
async function findHelper() {
  if (!window.chrome?.runtime?.sendMessage) return "";
  for (const id of HELPER_IDS) {
    if ((await askHelper(id, { type: "ping" }))?.ok) return id;
  }
  return "";
}

// The browser this page runs in, as a browser id of /api/auth/browsers.
function currentBrowserId() {
  const ua = navigator.userAgent;
  if (/Firefox\//.test(ua)) return "firefox";
  if (/Edg\//.test(ua)) return "edge";
  if (/OPR\//.test(ua)) return "opera";
  if (/Vivaldi\//.test(ua)) return "vivaldi";
  if (/Chrome\//.test(ua)) return "chrome";
  if (/Safari\//.test(ua)) return "safari";
  return "";
}

// Shows `text` as the sign-in error, with the Open YouTube Music button when the browser is signed out.
function authMessage(text, signedOut = false) {
  $("#auth-msg").textContent = text || "";
  $("#auth-msg").hidden = !text;
  $("#auth-open-row").hidden = !(text && signedOut);
}

async function loadBrowsers() {
  signin.browsers = await api("GET", "/api/auth/browsers");
  const sel = $("#auth-browser");
  sel.replaceChildren(...signin.browsers.map((b) => new Option(b.label, b.id)));
  if (!signin.browsers.length) {
    $("#auth-browser-flow").hidden = true;
    $("#auth-other").open = true;
    $("#auth-error").textContent = "No supported browser found on this computer. Sign in by pasting request headers below.";
    return;
  }
  const current = currentBrowserId();
  if (signin.browsers.some((b) => b.id === current)) sel.value = current;
  showBrowserChoice();
}

function showBrowserChoice() {
  const b = signin.browsers.find((x) => x.id === $("#auth-browser").value);
  const profiles = b ? b.profiles : [];
  const psel = $("#auth-profile");
  psel.replaceChildren(new Option("Most recently used profile", ""), ...profiles.map((p) => new Option(p.name, p.id)));
  psel.hidden = profiles.length < 2;
  $("#auth-note").textContent = b ? b.note : "";
  $("#auth-note").hidden = !(b && b.note);
  authMessage("");
}
$("#auth-browser").onchange = showBrowserChoice;

// Signs in with account index `authuser`, from the helper's cookie when there is one, else from the chosen browser.
async function connectAccount(authuser) {
  const btn = authuser ? $("#auth-next-account") : signin.cookie ? $("#auth-helper") : $("#auth-connect");
  btn.disabled = true;
  authMessage("");
  $("#auth-helper-tip").hidden = true;
  try {
    const st = signin.cookie
      ? await api("POST", "/api/auth/cookie", { cookie: signin.cookie, authuser })
      : await api("POST", "/api/auth/browser", { browser: signin.browser, profile: signin.profile, authuser });
    const sameAsBefore = authuser > 0 && st.account === signin.account;
    signin.authuser = authuser;
    signin.account = st.account;
    $("#auth-account").textContent = st.account || "your account";
    $("#auth-browser-flow").hidden = true;
    $("#auth-other").hidden = true;
    $("#auth-done").hidden = false;
    if (sameAsBefore) toast("Same account again: this browser may have no other account signed in");
  } catch (e) {
    const msg = e.message || String(e);
    if (authuser) toast(msg, true); else authMessage(msg, e.signedOut);
    if (!authuser && !signin.cookie) offerHelper();
  } finally { btn.disabled = false; }
}

// After a failed browser read: point Chrome and Edge users without the helper to it.
function offerHelper() {
  const pageBrowser = currentBrowserId();
  if (signin.helper || !["chrome", "edge"].includes(pageBrowser) || signin.browser !== pageBrowser) return;
  $("#auth-ext-page").textContent = `${pageBrowser}://extensions`;
  $("#auth-helper-dir").textContent = S.status.helper;
  $("#auth-helper-tip").hidden = false;
}

// A [data-copy] button copies the text of the element its value selects, such as a chrome://extensions page that
// no link can open, or a command to run.
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-copy]");
  if (!btn) return;
  const text = $(btn.dataset.copy);
  try {
    await navigator.clipboard.writeText(text.textContent);
    toast("Copied");
  } catch {
    getSelection().selectAllChildren(text);
    toast("Selected: copy it with Ctrl+C (⌘C on a Mac)");
  }
});

$("#auth-connect").onclick = () => {
  const profiles = $("#auth-profile");
  signin.browser = $("#auth-browser").value;
  signin.profile = profiles.hidden ? null : profiles.value || null;
  signin.cookie = "";
  connectAccount(0);
};
$("#auth-helper").onclick = async () => {
  const btn = $("#auth-helper");
  btn.disabled = true;
  authMessage("");
  toast("Answer the Music ReShelf helper window to go on");
  try {
    const reply = await askHelper(signin.helper, { type: "getSignIn" });
    if (!reply) throw new Error("The Music ReShelf helper did not answer. Reload this page and try again.");
    if (!reply.ok) throw Object.assign(new Error(reply.error), { signedOut: reply.signedOut === true });
    signin.cookie = reply.cookie;
  } catch (e) {
    authMessage(e.message || String(e), e.signedOut);
    btn.disabled = false;
    return;
  }
  await connectAccount(0);
};
$("#auth-next-account").onclick = () => connectAccount(signin.authuser + 1);
$("#auth-continue").onclick = guard(async () => {
  toast("Connected to YouTube Music");
  await boot();
});

$("#auth-save").onclick = guard(async () => {
  const raw = $("#auth-headers").value.trim();
  if (!raw) return toast("Paste the request headers first", true);
  $("#auth-save").disabled = true;
  try {
    await api("POST", "/api/auth", { headers_raw: raw });
    $("#auth-headers").value = "";
    toast("Connected to YouTube Music");
    await boot();
  } catch (e) {
    $("#auth-error").textContent = e.message || String(e);
    throw e;
  } finally { $("#auth-save").disabled = false; }
});

async function loadPlaylists(refresh) {
  S.playlists = await api("GET", "/api/playlists" + (refresh ? "?refresh=true" : ""));
  renderPlaylists();
}

// Every rate job changes Liked Music: true until the playlist list re-read after it has landed.
const likesSyncing = () => [...S.jobs.values()].some((j) => (j.kind === "rate" || j.touchesLikes) && !j.settled);

function isEditable(p) { return p && p.owned !== false && p.id !== "LM" && p.id !== "SE"; }

// Sidebar order and pins, kept in this browser. `openedAt`: playlist id -> when it was last opened here (ms).
const SIDEBAR_SORTS = [["youtube", "YouTube Music order"], ["name", "Name"], ["count", "Track count"], ["recent", "Recently opened"]];
const sidebarPrefs = Object.assign({ sort: "youtube", pinned: [], openedAt: {} },
  JSON.parse(localStorage.getItem("reshelf.sidebar") || "{}"));
const saveSidebarPrefs = () => localStorage.setItem("reshelf.sidebar", JSON.stringify(sidebarPrefs));

// Liked Music first, then pinned playlists, then the rest; each group in the chosen sort.
function sidebarOrder(playlists) {
  const compare = {
    youtube: () => 0,  // the sort is stable, so this keeps the order YouTube Music lists them in
    name: (a, b) => a.title.localeCompare(b.title, undefined, { numeric: true, sensitivity: "base" }),
    count: (a, b) => (b.count ?? -1) - (a.count ?? -1),
    recent: (a, b) => (sidebarPrefs.openedAt[b.id] || 0) - (sidebarPrefs.openedAt[a.id] || 0),
  }[sidebarPrefs.sort] || (() => 0);
  const pinned = new Set(sidebarPrefs.pinned);
  const group = (p) => p.id === "LM" ? 0 : pinned.has(p.id) ? 1 : 2;
  return [...playlists].sort((a, b) => group(a) - group(b) || compare(a, b));
}

function renderPlaylists() {
  const q = fold(S.plFilter);
  const pinned = new Set(sidebarPrefs.pinned);
  const items = sidebarOrder(S.playlists.filter((p) => !q || fold(p.title).includes(q)));
  $("#pl-list").innerHTML = items.map((p) => `
    <li class="pl-item${S.current && S.current.id === p.id ? " active" : ""}${pinned.has(p.id) ? " pinned" : ""}" data-id="${esc(p.id)}" title="${esc(p.title)}">
      <span class="pl-name">${esc(p.title)}</span>
      ${p.owned === false || p.id === "LM" ? `<span class="ro" title="Read-only: you can copy from it, not edit it">RO</span>` : ""}
      ${p.id === "LM" && likesSyncing() ? `<span class="spinner" title="Likes are being updated"></span>` : ""}
      ${p.id === "LM" ? "" : `<button class="pin" data-pin="${esc(p.id)}" title="${pinned.has(p.id) ? "Unpin" : "Pin to the top"}">${pinned.has(p.id) ? "★" : "☆"}</button>`}
      <span class="pl-count">${p.count ?? ""}</span>
    </li>`).join("");
}

$("#pl-sort").innerHTML = SIDEBAR_SORTS.map(([v, label]) => `<option value="${v}">${label}</option>`).join("");
$("#pl-sort").value = sidebarPrefs.sort;
$("#pl-sort").onchange = (e) => { sidebarPrefs.sort = e.target.value; saveSidebarPrefs(); renderPlaylists(); };

$("#pl-filter").oninput = (e) => { S.plFilter = e.target.value; renderPlaylists(); };
$("#pl-refresh").onclick = guard(async () => {
  await loadPlaylists(true);
  if (S.current && !await openPlaylist(S.current.id, { refresh: true, keepSel: true })) return;
  toast("Reloaded from YouTube Music");
});

// Coming back from YouTube Music (another tab or the phone) should show what changed there.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible" || !S.status || !S.status.authed) return;
  loadPlaylists(true).catch(() => {});
  revalidatePlaylist();
});
$("#pl-new").onclick = () => newPlaylistDialog();

$("#pl-list").addEventListener("click", (e) => {
  const pin = e.target.closest("[data-pin]");
  if (pin) {
    const id = pin.dataset.pin;
    sidebarPrefs.pinned = sidebarPrefs.pinned.includes(id) ? sidebarPrefs.pinned.filter((x) => x !== id) : [...sidebarPrefs.pinned, id];
    saveSidebarPrefs();
    renderPlaylists();
    return;
  }
  const li = e.target.closest(".pl-item");
  if (li) openPlaylist(li.dataset.id);
});

// drop targets in the sidebar
$("#pl-list").addEventListener("dragover", (e) => {
  const li = e.target.closest(".pl-item");
  if (!li || !S.drag) return;
  const p = S.playlists.find((x) => x.id === li.dataset.id);
  const ok = isEditable(p) && !(S.drag.kind === "entries" && S.drag.source === p.id);
  $$(".pl-item.drop-ok").forEach((x) => x !== li && x.classList.remove("drop-ok"));
  if (ok) {
    e.preventDefault();
    const copy = S.drag.kind !== "entries" || e.ctrlKey || e.altKey || e.metaKey || !S.drag.sourceEditable;
    e.dataTransfer.dropEffect = copy ? "copy" : "move";
    li.classList.add("drop-ok");
  }
});
$("#pl-list").addEventListener("dragleave", (e) => {
  const li = e.target.closest(".pl-item");
  if (li && !li.contains(e.relatedTarget)) li.classList.remove("drop-ok");
});
$("#pl-list").addEventListener("drop", guard(async (e) => {
  const li = e.target.closest(".pl-item");
  if (!li || !S.drag) return;
  e.preventDefault();
  li.classList.remove("drop-ok");
  const target = li.dataset.id;
  const d = S.drag;
  if (d.kind === "entries") {
    const copy = e.ctrlKey || e.altKey || e.metaKey || !d.sourceEditable;
    await transfer(copy ? "copy" : "move", d, target, { type: "end" });
  } else {
    await addTracks(target, await dragTracks(d), { type: "end" }, d.label);
  }
}));

const CACHE_FRESH_SECONDS = 15;

// A reply to an older open is dropped, so a slow one never replaces the playlist opened after it.
// Returns whether it showed the playlist; a failure has already been shown as a toast.
let openPlaylistRun = 0;
async function openPlaylist(id, { refresh = false, keepSel = false } = {}) {
  const run = ++openPlaylistRun;
  const readStartedAt = Date.now();
  const playlist = await api("GET", `/api/playlists/${encodeURIComponent(id)}` + (refresh ? "?refresh=true" : "")).catch((e) => { if (run === openPlaylistRun) toast(e.message, true); return null; });
  if (!playlist || run !== openPlaylistRun) return false;
  showPlaylist(playlist, keepSel, readStartedAt);
  if (Date.now() / 1000 - (playlist.fetched_at || 0) > CACHE_FRESH_SECONDS) revalidatePlaylist();
  return true;
}

const jobsActive = () => [...S.jobs.values()].some((j) => ["queued", "running"].includes(j.status));

// The cache only makes opening instant: this picks up changes made in YouTube Music itself.
async function revalidatePlaylist() {
  const shown = S.served;
  if (!shown || jobsActive()) return;
  const readStartedAt = Date.now();
  const fresh = await api("GET", `/api/playlists/${encodeURIComponent(shown.id)}?refresh=true`).catch(() => null);
  // another playlist or an edit's result may have replaced the view while this was loading
  if (!fresh || S.served !== shown || jobsActive()) return;
  showPlaylist(fresh, true, readStartedAt);
}

// Edits sent to the server that no playlist read has shown yet. Each one changes a track list the way its job
// will, so the table shows an edit when it is made, and showPlaylist lays them, in the order they were sent, over
// every server copy, so a reload after one job keeps the edits queued after it. The first read of its playlist
// that starts after its job ended, done or failed, drops an edit: the table then shows what the server has.
// An edit is {playlist, apply, mark, job, ended}:
//   playlist: the id of the playlist it changes, or null for likes, which show in every playlist
//   apply(tracks): the changed track list; gives the same list when the tracks already show the edit
//   mark(track): "move", "remove", "rate" or "add" when the edit changes that row, else undefined
//   job: the job id once the server took the edit; ended: the time the page saw that job end
function startEdit(edit) {
  S.edits.push({ job: null, ended: null, ...edit });
  if (S.current && editConcerns(edit, S.current.id)) showEdits();
  return S.edits[S.edits.length - 1];
}

function dropEdit(edit) {
  S.edits = S.edits.filter((e) => e !== edit);
  if (S.current && editConcerns(edit, S.current.id)) showEdits();
}

const editConcerns = (edit, playlistId) => edit.playlist === null || edit.playlist === playlistId;

function withEdits(playlist) {
  let tracks = playlist.tracks;
  for (const e of S.edits) if (editConcerns(e, playlist.id)) tracks = e.apply(tracks);
  return tracks === playlist.tracks ? playlist : { ...playlist, tracks };
}

// The kind of the newest unconfirmed edit that changes this row of the shown playlist, or undefined.
function editMark(t) {
  for (let k = S.edits.length - 1; k >= 0; k--) {
    const e = S.edits[k];
    const mark = editConcerns(e, S.current.id) ? e.mark(t) : undefined;
    if (mark) return mark;
  }
  return undefined;
}

// Shows the served copy again with the edits as they stand now.
function showEdits() {
  const before = S.current;
  S.current = withEdits(S.served);
  const newKeyOf = rowKeyMapper(before.tracks, S.current.tracks);
  S.sel = new Set([...S.sel].map(newKeyOf).filter(Boolean));
  if (S.focusKey) S.focusKey = newKeyOf(S.focusKey);
  const p = S.playlists.find((x) => x.id === S.current.id);
  if (p && p.count !== S.current.tracks.length) { p.count = S.current.tracks.length; renderPlaylists(); }
  // the header render empties the release-year lookup progress, which the lookup refills only at its next batch
  const yearsProgress = $("#pl-years").textContent;
  renderPlaylist();
  $("#pl-years").textContent = yearsProgress;
}

// `readStartedAt`: when the read that returned `playlist` started; it drops the edits whose job ended before.
function showPlaylist(playlist, keepSel, readStartedAt) {
  const id = playlist.id;
  const prevScroll = S.current && S.current.id === id ? $("#table-wrap").scrollTop : 0;
  const switched = !S.current || S.current.id !== id;
  const before = S.current;
  S.edits = S.edits.filter((e) => !(e.ended && e.ended <= readStartedAt && editConcerns(e, id)));
  S.served = playlist;
  S.current = withEdits(playlist);
  if (switched) { S.filter = ""; $("#tr-filter").value = ""; S.viewSort = null; S.focusKey = null; }
  const newKeyOf = switched ? null : rowKeyMapper(before.tracks, S.current.tracks);
  if (!keepSel || switched) S.sel.clear();
  else S.sel = new Set([...S.sel].map(newKeyOf).filter(Boolean));
  if (!switched && S.focusKey) S.focusKey = newKeyOf(S.focusKey);
  localStorage.setItem("reshelf.last", id);
  if (switched) { sidebarPrefs.openedAt[id] = Date.now(); saveSidebarPrefs(); }
  const p = S.playlists.find((x) => x.id === id);
  if (p) { p.count = S.current.tracks.length; p.owned = playlist.owned; }
  renderPlaylists();
  renderPlaylist();
  $("#table-wrap").scrollTop = switched ? 0 : prevScroll;
  updatePanelMarks();
  loadYears();
}

// Looks up the albums of the shown playlist whose release year is not cached yet, a batch per request. The server
// reads a batch on connections of its own, several albums side by side, so edits and searches never wait for it.
// Albums stay cached, so each is read once. At most every YEAR_RANKS_RELOAD_MS, and at the end, the cached
// playlist is read again for the server's year-sort ranks; that render, another playlist or a newer reply starts
// a new loop, which ends this one.
const YEAR_LOOKUP_BATCH = 16;
const YEAR_RANKS_RELOAD_MS = 10000;
const YEAR_LOOKUP_MAX_FAILED_BATCHES_IN_ROW = 3;
const failedAlbums = new Set();   // lookups that failed; retried only after a page reload
let yearLookupRun = 0;
async function loadYears() {
  const run = ++yearLookupRun;
  const shown = S.served;
  const pending = (shown.uncachedAlbums || []).filter((id) => !failedAlbums.has(id));
  if (!pending.length) return;
  const started = Date.now();
  let failedBatchesInRow = 0;
  for (let done = 0; done < pending.length; done += YEAR_LOOKUP_BATCH) {
    $("#pl-years").textContent = ` · looking up release years: ${pending.length - done} album(s) left`;
    const batch = pending.slice(done, done + YEAR_LOOKUP_BATCH);
    const reply = await api("POST", "/api/albums/lookup", { ids: batch })
      .catch((e) => ({ years: {}, failed: Object.fromEntries(batch.map((id) => [id, e.message])) }));
    if (run !== yearLookupRun) return;
    for (const [albumId, year] of Object.entries(reply.years)) showAlbumYear(albumId, year);
    const failures = Object.values(reply.failed);
    Object.keys(reply.failed).forEach((id) => failedAlbums.add(id));
    failedBatchesInRow = failures.length === batch.length ? failedBatchesInRow + 1 : 0;
    if (failedBatchesInRow >= YEAR_LOOKUP_MAX_FAILED_BATCHES_IN_ROW) {
      $("#pl-years").textContent = "";
      return toast(`Release year lookup stopped: ${failures[0]}`, true);
    }
    const more = done + YEAR_LOOKUP_BATCH < pending.length;
    if (more && Date.now() - started >= YEAR_RANKS_RELOAD_MS && await showYearRanks(run, shown)) return;
  }
  $("#pl-years").textContent = "";
  await showYearRanks(run, shown);
}

// Shows the playlist again with the server's year-sort ranks, unless an edit or a drag is under way (a finished
// job reloads the playlist anyway). True when it did, which starts a new lookup loop.
async function showYearRanks(run, shown) {
  if (jobsActive() || S.drag) return false;
  const readStartedAt = Date.now();
  const fresh = await api("GET", `/api/playlists/${encodeURIComponent(shown.id)}`).catch(() => null);
  if (!fresh || run !== yearLookupRun || S.served !== shown || jobsActive() || S.drag) return false;
  showPlaylist(fresh, true, readStartedAt);
  return true;
}

// Fills the Year cells of the album's rows with the album's year field until the next reload brings the server's
// parsed year and sort ranks. An edit may have copied a track, so both lists get the year.
function showAlbumYear(albumId, year) {
  for (const t of [...S.served.tracks, ...S.current.tracks]) if (t.albumId === albumId) t.year = year;
  for (const tr of $$("#tbody tr.row")) {
    if (S.current.tracks[+tr.dataset.i].albumId === albumId) tr.querySelector(".c-year").textContent = year;
  }
}

// Maps a row key of the old track list to the key of the same row in the new one, or null when it is gone.
// Read-only playlists key rows by index, so an index key follows its video to wherever it moved.
function rowKeyMapper(oldTracks, newTracks) {
  const keys = new Set(newTracks.map(rowKeyOf));
  const newIndexes = new Map();
  newTracks.forEach((t, i) => { if (!newIndexes.has(t.videoId)) newIndexes.set(t.videoId, []); newIndexes.get(t.videoId).push(i); });
  return (k) => {
    if (!k.startsWith("idx:")) return keys.has(k) ? k : null;
    const oldIndex = +k.slice(4);
    // the same video more than once: take the occurrence nearest to the old position
    let nearest = null;
    for (const i of newIndexes.get(oldTracks[oldIndex]?.videoId) || []) {
      if (nearest === null || Math.abs(i - oldIndex) < Math.abs(nearest - oldIndex)) nearest = i;
    }
    return nearest === null ? null : `idx:${nearest}`;
  };
}

function rowKeyOf(t, i) { return t.setVideoId || `idx:${i ?? S.current.tracks.indexOf(t)}`; }

function visibleRows() {
  const tr = S.current.tracks.map((t, i) => ({ t, i, key: t.setVideoId || `idx:${i}` }));
  const q = fold(S.filter).trim();
  let rows = q ? tr.filter(({ t }) => fold(`${t.title} ${t.artists} ${t.album}`).includes(q)) : tr;
  if (S.viewSort && S.viewSort.key === "year") {
    // ranks come from the server's year sort, so the preview matches what "Apply this order" does
    const rank = S.viewSort.desc ? "yearRankDesc" : "yearRank";
    rows = [...rows].sort((a, b) => a.t[rank] - b.t[rank]);
  } else if (S.viewSort) {
    const { key, desc } = S.viewSort;
    const k = {
      pos: (r) => r.i,
      title: (r) => r.t.title,
      artist: (r) => `${r.t.artists}\u0000${r.t.album}\u0000${r.t.title}`,
      album: (r) => `${r.t.album}\u0000${r.t.artists}\u0000${r.t.title}`,
      duration: (r) => r.t.duration,
    }[key];
    rows = [...rows].sort((a, b) => {
      const x = k(a), y = k(b);
      const c = typeof x === "number" ? x - y : collator.compare(x, y);
      return (desc ? -c : c) || a.i - b.i;
    });
  }
  return rows;
}

function renderPlaylist() {
  const pl = S.current;
  $("#empty-state").hidden = true;
  $("#pl-view").hidden = false;
  $("#pl-title").textContent = pl.title;
  const total = pl.tracks.reduce((a, t) => a + (t.duration || 0), 0);
  const unavailable = pl.tracks.filter((t) => !t.available).length;
  $("#pl-meta").innerHTML = `${pl.tracks.length} tracks · ${fmtLong(total)}` +
    (unavailable ? ` · <span title="Greyed-out rows">${unavailable} unavailable</span>` : "") +
    ` · loaded ${ago(pl.fetched_at)}<span id="pl-years"></span>` +
    (pl.id === "LM" ? ` · <span class="ro-badge">order is fixed — you can copy from it and unlike tracks</span>`
      : pl.owned ? "" : ` · <span class="ro-badge">read-only — you can copy from it</span>`);
  $("#pl-open").href = pl.id === "LM" ? "https://music.youtube.com/playlist?list=LM" : `https://music.youtube.com/playlist?list=${encodeURIComponent(pl.id)}`;
  $("#sort-select").disabled = !pl.owned;
  const editable = isEditable(pl);
  $("#panel").classList.toggle("ro-target", !editable);
  $("#panel-note").textContent = editable ? "" : `“${pl.title}” is read-only: open one of your playlists to add music to it.`;
  renderRows();
}

// A long playlist renders the rows down to the scrolled-to part at once and adds the rest in chunks after
// renderRows returns, so a filter keystroke never blocks the page for the whole table. renderRows reads no
// layout: a read before the old rows are replaced would lay out the whole old table first.
const FIRST_ROWS = 200;
const ROW_CHUNK = 300;
const MIN_ROW_HEIGHT_PX = 26;  // the compact row height in app.css; a lower value only renders more rows at once
let rowRenderRun = 0;
let rowsLeft = [];
let tableScrollTop = 0;
$("#table-wrap").addEventListener("scroll", (e) => { tableScrollTop = e.target.scrollTop; }, { passive: true });

function renderRows() {
  const pl = S.current;
  const rows = visibleRows();
  const firstCount = FIRST_ROWS + Math.ceil((tableScrollTop + innerHeight) / MIN_ROW_HEIGHT_PX);
  const run = ++rowRenderRun;
  rowsLeft = rows.slice(firstCount);
  const html = rows.slice(0, firstCount).map(rowHtml).join("");
  $("#tbody").innerHTML = html || `<tr><td colspan="8" class="muted pad">${S.filter ? "No tracks match the filter." : "This playlist is empty. Search on the right and drag songs here."}</td></tr>`;
  const appendChunk = () => {
    if (run !== rowRenderRun || !rowsLeft.length) return;
    $("#tbody").insertAdjacentHTML("beforeend", rowsLeft.splice(0, ROW_CHUNK).map(rowHtml).join(""));
    setTimeout(appendChunk);
  };
  setTimeout(appendChunk);
  $$(".tracks th.sortable").forEach((th) => {
    const k = th.dataset.k;
    const on = S.viewSort && S.viewSort.key === k;
    th.innerHTML = th.textContent.replace(/[ ▲▼]+$/, "") + (on ? ` <span class="arrow">${S.viewSort.desc ? "▼" : "▲"}</span>` : "");
  });
  $("#viewsort").hidden = !S.viewSort;
  if (S.viewSort) {
    $("#viewsort-label").textContent = `Preview ${viewSortLabel(S.viewSort)}`;
    $("#viewsort-apply").hidden = !pl.owned || isPlaylistOrder(S.viewSort);
  }
  updateSelbar(rows);
}

// Adds the rows renderRows has not added yet; call it before looking up or scrolling to a row by its key.
function finishRows() {
  if (rowsLeft.length) $("#tbody").insertAdjacentHTML("beforeend", rowsLeft.splice(0).map(rowHtml).join(""));
}

function rowHtml({ t, i, key }) {
  const mark = editMark(t);
  return `
    <tr class="row${S.sel.has(key) ? " sel" : ""}${S.focusKey === key ? " focus" : ""}${t.available ? "" : " unavail"}${mark && mark !== "rate" ? " pending" : ""}" data-key="${esc(key)}" data-i="${i}" draggable="${!t.adding}">
      <td class="c-chk"><input type="checkbox" tabindex="-1" ${S.sel.has(key) ? "checked" : ""}${t.adding ? " disabled" : ""}></td>
      <td class="c-n"><span class="n">${i + 1}</span><button class="play" tabindex="-1" title="Play in YouTube Music (new tab)">▶</button></td>
      <td class="c-title"><div class="t-cell">${img(t.thumb)}<span class="t-title" title="${esc(t.title)}">${esc(t.title)}${t.explicit ? `<span class="badge e">E</span>` : ""}${typeBadge(t.videoType)}</span></div></td>
      <td class="c-artist" title="${esc(t.artists)}">${artistLinksHtml(t)}</td>
      <td class="c-album" title="${esc(t.album)}">${albumLinkHtml(t)}</td>
      <td class="c-year">${esc(t.year ?? "")}</td>
      <td class="c-like">${heartCell(t, mark)}</td>
      <td class="c-dur">${t.duration ? fmtDur(t.duration) : ""}</td>
    </tr>`;
}

function heartCell(t, mark) {
  const liked = t.likeStatus === "LIKE";
  const saving = mark === "rate" ? " · saving to YouTube Music" : "";
  return `<button class="heart${liked ? " liked" : ""}${saving ? " saving" : ""}" title="${liked ? "Unlike" : "Like"}${saving}">${liked ? "♥" : "♡"}</button>`;
}

// Toasts sit above the selection bar, which wraps to several rows in narrow windows.
new ResizeObserver(([entry]) => {
  document.body.style.setProperty("--selbar-h", `${entry.target.offsetHeight}px`);
}).observe($("#selbar"));

function updateSelbar(rows = visibleRows()) {
  const n = S.sel.size;
  $("#selbar").hidden = n === 0;
  document.body.classList.toggle("has-selbar", n > 0);
  $("#sel-count").textContent = `${n} selected`;
  const owned = S.current && S.current.owned;
  for (const id of ["#sel-move", "#sel-remove", "#sel-top", "#sel-bottom"]) $(id).disabled = !owned;
  // an unknown status (older cache rows) leaves both enabled; the job skips tracks already in that state
  const likes = n ? selectedEntries().map((r) => r.t.likeStatus) : [];
  $("#sel-like").disabled = likes.every((s) => s === "LIKE");
  $("#sel-unlike").disabled = likes.every((s) => s === "INDIFFERENT" || s === "DISLIKE");
  const vis = rows.length;
  const selVis = rows.filter((r) => S.sel.has(r.key)).length;
  $("#chk-all").checked = vis > 0 && selVis === vis;
  $("#chk-all").indeterminate = selVis > 0 && selVis < vis;
}

function syncSelClasses() {
  // a row still being added has no entry on the server yet, so no action could take it
  for (const t of S.current?.tracks || []) if (t.adding) S.sel.delete(t.setVideoId);
  for (const tr of $$("#tbody tr.row")) {
    const on = S.sel.has(tr.dataset.key);
    tr.classList.toggle("sel", on);
    tr.classList.toggle("focus", tr.dataset.key === S.focusKey);
    const cb = tr.querySelector("input");
    if (cb) cb.checked = on;
  }
  updateSelbar();
}

$("#tr-filter").oninput = (e) => { S.filter = e.target.value; renderRows(); };
$("#pl-reload").onclick = guard(async () => { if (await openPlaylist(S.current.id, { refresh: true, keepSel: true })) toast("Reloaded from YouTube Music"); });

$("#tracks thead").addEventListener("click", (e) => {
  const th = e.target.closest("th.sortable");
  if (!th) return;
  const k = th.dataset.k;
  if (k === "pos") S.viewSort = null;
  else if (S.viewSort && S.viewSort.key === k) S.viewSort = S.viewSort.desc ? null : { key: k, desc: true };
  else S.viewSort = { key: k, desc: false };
  renderRows();
});
// The view sort {key: "pos", desc: true} is the reversed playlist order; the server calls it "reverse".
const isPlaylistOrder = (vs) => vs.key === "pos" && !vs.desc;
function viewSortLabel({ key, desc }) {
  if (key === "pos") return desc ? "reversed order" : "playlist order";
  const names = { title: "title", artist: "artist → album → title", album: "album → artist → title", duration: "duration", year: "release year" };
  const dirs = key === "duration" ? [" (shortest first)", " (longest first)"] : key === "year" ? [" (oldest first)", " (newest first)"] : ["", " (descending)"];
  return `by ${names[key]}${dirs[desc ? 1 : 0]}`;
}

async function confirmReorder(how) {
  const n = S.current.tracks.length;
  return askConfirm({
    title: `Reorder “${S.current.title}” (${n} tracks) ${how}?`,
    text: `The new order is saved to YouTube Music, up to 25 moved tracks per request, so a full re-sort of ${n} tracks takes about ${Math.max(1, Math.ceil(n / 25))} request(s) plus a few seconds to check the result. Already-ordered stretches are left alone. A snapshot is saved first.`,
    ok: "Reorder",
  });
}

$("#viewsort-clear").onclick = () => { S.viewSort = null; renderRows(); };
$("#viewsort-apply").onclick = guard(async () => {
  const vs = S.viewSort;
  if (!await confirmReorder(viewSortLabel(vs))) return;
  const reverse = vs.key === "pos";
  await submit(jobRequest("/api/ops/sort", { playlist: S.current.id, key: reverse ? "reverse" : vs.key, descending: !reverse && vs.desc }));
  S.viewSort = null;
  renderRows();
});

$("#chk-all").onclick = (e) => {
  const rows = visibleRows();
  if (e.target.checked) rows.forEach((r) => S.sel.add(r.key));
  else rows.forEach((r) => S.sel.delete(r.key));
  syncSelClasses();
};

// row selection: click, ctrl/cmd-click toggle, shift-click range, checkbox toggle
$("#tbody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr.row");
  if (!tr) return;
  const key = tr.dataset.key;
  e.target.closest("button")?.blur();  // a focused button would keep arrow keys and Space from the rows
  if (e.target.closest(".heart")) { S.focusKey = key; rateTrack(+tr.dataset.i); return; }
  if (e.target.closest(".play")) { S.focusKey = key; playTrack(+tr.dataset.i); return; }
  const isBox = e.target.matches("input[type=checkbox]");
  if (e.shiftKey && S.focusKey) {
    const keys = visibleRows().map((r) => r.key);
    const a = keys.indexOf(S.focusKey), b = keys.indexOf(key);
    if (a >= 0 && b >= 0) {
      if (!(e.ctrlKey || e.metaKey)) S.sel.clear();
      keys.slice(Math.min(a, b), Math.max(a, b) + 1).forEach((k) => S.sel.add(k));
    }
  } else if (isBox || e.ctrlKey || e.metaKey) {
    S.sel.has(key) ? S.sel.delete(key) : S.sel.add(key);
    S.focusKey = key;
  } else {
    const only = S.sel.size === 1 && S.sel.has(key);
    S.sel.clear();
    if (!only) S.sel.add(key);
    S.focusKey = key;
  }
  syncSelClasses();
});
$("#tbody").addEventListener("dblclick", (e) => {
  const tr = e.target.closest("tr.row");
  if (!tr || e.target.closest(".heart, .play, .ref")) return;
  playTrack(+tr.dataset.i);
});

function playTrack(index) {
  const t = S.current.tracks[index];
  window.open(`https://music.youtube.com/watch?v=${encodeURIComponent(t.videoId)}`, "_blank", "noopener");
}

// Arrow keys, Home and End move the focus row; with Shift they also select every row passed over.
function moveFocus(key, extend) {
  const keys = visibleRows().map((r) => r.key);
  if (!keys.length) return;
  const at = keys.indexOf(S.focusKey);
  const wanted = { ArrowDown: at + 1, ArrowUp: at < 0 ? 0 : at - 1, Home: 0, End: keys.length - 1 }[key];
  const to = Math.max(0, Math.min(keys.length - 1, wanted));
  if (extend) {
    const from = at < 0 ? to : at;
    keys.slice(Math.min(from, to), Math.max(from, to) + 1).forEach((k) => S.sel.add(k));
  }
  S.focusKey = keys[to];
  syncSelClasses();
  finishRows();
  $(`#tbody tr.row[data-key="${CSS.escape(S.focusKey)}"]`)?.scrollIntoView({ block: "nearest" });
}

// The focus row is outlined only while the keyboard is in use.
document.addEventListener("mousedown", () => document.body.classList.remove("kbd-nav"));

function showShortcuts() {
  const keys = [
    ["Click", "select one track"], ["Ctrl / ⌘ + click", "add or remove one track"], ["Shift + click", "select a range"],
    ["↑ ↓", "move the focus row"], ["Shift + ↑ ↓", "select while moving"], ["Home / End", "first / last track"],
    ["Space", "select or unselect the focus row"], ["Ctrl / ⌘ + A", "select all shown tracks"],
    ["Esc", "clear the selection"], ["Delete", "remove the selected tracks"],
    ["▶ or double-click", "play in YouTube Music"], ["Drag", "move to a playlist or position"],
    ["Ctrl / Alt + drag", "copy instead of move"], ["?", "this help"],
  ];
  openModal(`
    <div class="modal-head"><h2>Keyboard and mouse</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body"><table class="shortcuts">${keys.map(([k, what]) => `<tr><td><kbd>${k}</kbd></td><td>${what}</td></tr>`).join("")}</table></div>
    <div class="modal-foot"><button class="btn primary" data-close>Close</button></div>`, "narrow");
}

function selectedEntries() {
  // in playlist order, regardless of view sort
  return S.current.tracks.map((t, i) => ({ t, i, key: t.setVideoId || `idx:${i}` })).filter((r) => S.sel.has(r.key));
}

document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, textarea, select") || !$("#modal-bg").hidden || !$("#confirm-bg").hidden) return;
  if (e.key === "?") { e.preventDefault(); showShortcuts(); return; }
  if (!S.current) return;
  const onControl = e.target.closest("button, a");  // Space and arrows keep their own meaning there
  if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key) && !onControl && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault();
    document.body.classList.add("kbd-nav");
    moveFocus(e.key, e.shiftKey);
  } else if (e.key === " " && !onControl && S.focusKey) {
    e.preventDefault();
    document.body.classList.add("kbd-nav");
    S.sel.has(S.focusKey) ? S.sel.delete(S.focusKey) : S.sel.add(S.focusKey);
    syncSelClasses();
  } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
    e.preventDefault();
    visibleRows().forEach((r) => S.sel.add(r.key));
    syncSelClasses();
  } else if (e.key === "Escape") {
    S.sel.clear(); syncSelClasses();
  } else if ((e.key === "Delete" || e.key === "Backspace") && S.sel.size && S.current.owned) {
    e.preventDefault();
    removeSelected();
  }
});

$("#sel-clear").onclick = () => { S.sel.clear(); syncSelClasses(); };
$("#sel-remove").onclick = () => removeSelected();
$("#sel-like").onclick = () => rateSelected("LIKE");
$("#sel-unlike").onclick = () => rateSelected("INDIFFERENT");
$("#sel-move").onclick = () => transferDialog("move");
$("#sel-copy").onclick = () => transferDialog("copy");
$("#sel-top").onclick = guard(() => reposition(selectedEntries().map((r) => r.key), { type: "top" }));
$("#sel-bottom").onclick = guard(() => reposition(selectedEntries().map((r) => r.key), { type: "end" }));

const removeSelected = guard(async () => {
  const items = selectedEntries();
  if (!items.length) return;
  const what = items.length === 1 ? `“${items[0].t.title}”` : `${items.length} tracks`;
  if (!await askConfirm({ title: `Remove ${what} from “${S.current.title}”?`, text: "A snapshot is saved first, so this can be undone from History.", ok: "Remove", danger: true })) return;
  const setIds = items.map((r) => r.t.setVideoId);
  const edit = entriesEdit(S.current.id, setIds, "remove", withoutEntries(setIds));
  await submit(jobRequest("/api/ops/remove", { items: { [S.current.id]: setIds }, label: `Remove ${what}` }), edit);
  S.sel.clear();
});

// Starts an edit of `playlist` that marks the entries `setIds` with `kind` and changes the tracks by `apply`.
function entriesEdit(playlist, setIds, kind, apply) {
  const ids = new Set(setIds);
  return startEdit({ playlist, apply, mark: (t) => (ids.has(t.setVideoId) ? kind : undefined) });
}

// The apply of an edit that takes the entries `setIds` out of a playlist.
function withoutEntries(setIds) {
  const ids = new Set(setIds);
  return (tracks) => tracks.filter((t) => !ids.has(t.setVideoId));
}

// Starts an edit that puts rows for `tracks` into `playlist` at `position`, marked "add" and flagged `adding` until
// the job's reload brings the real entries. Without `allowDuplicates` it leaves out the videos the playlist has
// already, as the server does.
let addingRowCount = 0;
function addingEdit(playlist, tracks, position, allowDuplicates = false) {
  const rows = tracks.map((t) => ({ ...t, setVideoId: `adding:${++addingRowCount}`, adding: true }));
  const ids = new Set(rows.map((t) => t.setVideoId));
  const apply = (current) => {
    const present = new Set(current.map((t) => t.videoId));
    const added = [];
    for (const t of rows) {
      if (!allowDuplicates && present.has(t.videoId)) continue;
      present.add(t.videoId);
      added.push(t);
    }
    return moveBlock([...current, ...added], ids, position);
  };
  return startEdit({ playlist, apply, mark: (t) => (ids.has(t.setVideoId) ? "add" : undefined) });
}

// Starts an edit that gives the videos `videoIds` the like status `rating` ("LIKE" or "INDIFFERENT") in every
// playlist. Liked Music keeps its rows until the job's reload.
function ratingEdit(videoIds, rating) {
  const ids = new Set(videoIds);
  const rated = (t) => (ids.has(t.videoId) && t.likeStatus !== rating ? { ...t, likeStatus: rating } : t);
  return startEdit({ playlist: null, apply: (tracks) => tracks.map(rated), mark: (t) => (ids.has(t.videoId) ? "rate" : undefined) });
}

const rateSelected = guard(async (rating) => {
  const items = selectedEntries();
  if (!items.length) return;
  const what = items.length === 1 ? `“${items[0].t.title}”` : `${items.length} tracks`;
  const one = items.length === 1;
  const effect = rating === "LIKE"
    ? `${one ? "It goes" : "They go"} to the top of Liked Music.`
    : `${one ? "It is" : "They are"} taken out of Liked Music.`;
  const verb = rating === "LIKE" ? "Like" : "Unlike";
  if (!await askConfirm({ title: `${verb} ${what} on YouTube Music?`, text: effect, ok: verb })) return;
  const videoIds = items.map((r) => r.t.videoId);
  await submit(jobRequest("/api/ops/rate", { videoIds, rating }), ratingEdit(videoIds, rating));
});

// The heart toggles one track without a confirm, as in YouTube Music; the selection stays as it is. A click while
// the last one is saving queues the opposite rating after it.
const rateTrack = guard(async (i) => {
  const t = S.current.tracks[i];
  if (!t) return;
  const rating = t.likeStatus === "LIKE" ? "INDIFFERENT" : "LIKE";
  await submit(jobRequest("/api/ops/rate", { videoIds: [t.videoId], rating }), ratingEdit([t.videoId], rating));
});

$("#sort-select").onchange = guard(async (e) => {
  const v = e.target.value;
  e.target.value = "";
  if (!v) return;
  // a shuffle is drawn on the server, so it has no preview
  if (v === "shuffle") {
    if (await confirmReorder("in random order")) await submit(jobRequest("/api/ops/sort", { playlist: S.current.id, key: "shuffle" }));
    return;
  }
  const [key, dir] = v.split("-");
  S.viewSort = key === "reverse" ? { key: "pos", desc: true } : { key, desc: dir === "desc" };
  renderRows();
});

async function transfer(mode, d, target, position, allowDuplicates = false) {
  const targetEdit = addingEdit(target, d.tracks, position, allowDuplicates);
  if (mode === "move") {
    const sourceEdit = entriesEdit(d.source, d.refs, "move", withoutEntries(d.refs));
    return submit(jobRequest("/api/ops/move", { source: d.source, setVideoIds: d.refs, target, position, allowDuplicates }), sourceEdit, targetEdit);
  }
  return submit(jobRequest("/api/ops/copy", { source: d.source, refs: d.videoRefs, target, position, allowDuplicates }), targetEdit);
}

function selectionPayload() {
  const items = selectedEntries();
  return {
    kind: "entries",
    source: S.current.id,
    sourceEditable: S.current.owned,
    refs: items.map((r) => r.t.setVideoId).filter(Boolean),
    keys: items.map((r) => r.key),
    tracks: items.map((r) => r.t),
    videoRefs: items.map((r) => "vid:" + r.t.videoId),
    count: items.length,
  };
}

async function reposition(keys, position) {
  if (!keys.length) return;
  const edit = entriesEdit(S.current.id, keys, "move", (tracks) => moveBlock(tracks, keys, position));
  await submit(jobRequest("/api/ops/move", { source: S.current.id, setVideoIds: keys, target: S.current.id, position }), edit);
}

// The tracks with the entries `setIds` moved, in their order, to `position` ({type: "top" | "end" | "before",
// before: setVideoId}) among the others, as the server moves them. A "before" entry that is gone means the end.
function moveBlock(tracks, setIds, position) {
  const ids = new Set(setIds);
  const moving = tracks.filter((t) => ids.has(t.setVideoId));
  const rest = tracks.filter((t) => !ids.has(t.setVideoId));
  let at = position.type === "top" ? 0 : rest.length;
  if (position.type === "before") {
    const anchor = rest.findIndex((t) => t.setVideoId === position.before);
    if (anchor >= 0) at = anchor;
  }
  return [...rest.slice(0, at), ...moving, ...rest.slice(at)];
}

// Rows of a .pick-list: the playlists whose title contains the filter text, the one with id `chosenId` marked.
function pickListHtml(playlists, filterText, chosenId) {
  const q = fold(filterText);
  return playlists.filter((p) => !q || fold(p.title).includes(q)).map((p) =>
    `<div class="pick${chosenId === p.id ? " on" : ""}" data-id="${esc(p.id)}"><span>${esc(p.title)}</span><span class="pl-count">${p.count ?? ""}</span></div>`).join("") || `<div class="pad muted">No editable playlists match.</div>`;
}

// Chooses the playlist the panel adds to by opening it: the panel's missing counts and every ＋ then use it.
// Enter in the filter picks the first match.
function panelTargetDialog() {
  const targets = S.playlists.filter(isEditable);
  openModal(`
    <div class="modal-head"><h2>Add to playlist…</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      <input type="search" id="tg-filter" placeholder="Filter playlists" style="width:100%" autocomplete="off">
      <div class="pick-list" id="tg-list"></div>
    </div>
    <div class="modal-foot"><button class="btn ghost" id="tg-new">＋ New playlist…</button><span class="grow"></span><button class="btn" data-close>Cancel</button></div>`, "narrow");
  const draw = () => { $("#tg-list").innerHTML = pickListHtml(targets, $("#tg-filter").value, S.current?.id); };
  draw();
  $("#tg-filter").oninput = draw;
  $("#tg-filter").onkeydown = (e) => { if (e.key === "Enter") $("#tg-list .pick")?.click(); };
  $("#tg-filter").focus();
  $("#tg-list").onclick = (e) => {
    const pick = e.target.closest(".pick");
    if (!pick) return;
    closeModal();
    openPlaylist(pick.dataset.id);
  };
  $("#tg-new").onclick = () => newPlaylistDialog();
}

function transferDialog(mode) {
  const d = selectionPayload();
  if (!d.count) return;
  if (mode === "move" && !S.current.owned) return toast("Can't move out of a read-only playlist — use Copy", true);
  const targets = S.playlists.filter((p) => isEditable(p) && p.id !== S.current.id);
  let chosen = null;
  openModal(`
    <div class="modal-head"><h2>${mode === "move" ? "Move" : "Copy"} ${d.count} track${d.count > 1 ? "s" : ""} to…</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      <input type="search" id="tg-filter" placeholder="Filter playlists" style="width:100%" autocomplete="off">
      <div class="pick-list" id="tg-list"></div>
      <div class="row-opts">
        <label><input type="radio" name="pos" value="end" checked> at the end</label>
        <label><input type="radio" name="pos" value="top"> at the top</label>
        <label title="Songs already in the target are skipped unless this is on"><input type="checkbox" id="tg-dupes"> allow duplicates</label>
      </div>
    </div>
    <div class="modal-foot"><button class="btn ghost grow-left" id="tg-new">＋ New playlist…</button><span class="grow"></span><button class="btn" data-close>Cancel</button><button class="btn primary" id="tg-go" disabled>${mode === "move" ? "Move" : "Copy"}</button></div>`, "narrow");
  const draw = () => { $("#tg-list").innerHTML = pickListHtml(targets, $("#tg-filter").value, chosen); };
  draw();
  $("#tg-filter").oninput = draw;
  $("#tg-filter").focus();
  $("#tg-list").onclick = (e) => { const p = e.target.closest(".pick"); if (!p) return; chosen = p.dataset.id; $("#tg-go").disabled = false; draw(); };
  $("#tg-list").ondblclick = (e) => { if (e.target.closest(".pick")) $("#tg-go").click(); };
  const start = async (target, position, dupes = false) => {
    closeModal();
    await transfer(mode, d, target, position, dupes);
  };
  $("#tg-new").onclick = () => newPlaylistDialog((id) => start(id, { type: "end" }));
  $("#tg-go").onclick = guard(async () => {
    const position = { type: $("input[name=pos]:checked").value };
    await start(chosen, position, $("#tg-dupes").checked);
  });
}

function newPlaylistDialog(onCreated) {
  openModal(`
    <div class="modal-head"><h2>New playlist</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      <div class="field"><label>Name</label><input type="text" id="np-title" autocomplete="off"></div>
      <div class="field"><label>Description</label><input type="text" id="np-desc" autocomplete="off"></div>
      <div class="field"><label>Visibility</label><select id="np-priv"><option value="PRIVATE">Private</option><option value="UNLISTED">Unlisted</option><option value="PUBLIC">Public</option></select></div>
    </div>
    <div class="modal-foot"><button class="btn" data-close>Cancel</button><button class="btn primary" id="np-go">Create</button></div>`, "narrow");
  $("#np-title").focus();
  $("#np-title").onkeydown = (e) => { if (e.key === "Enter") $("#np-go").click(); };
  $("#np-go").onclick = guard(async () => {
    const title = $("#np-title").value.trim();
    if (!title) return toast("Give it a name", true);
    $("#np-go").disabled = true;
    try {
      const { id } = await api("POST", "/api/playlists", { title, description: $("#np-desc").value, privacy: $("#np-priv").value });
      await loadPlaylists(false);
      if (!S.playlists.some((p) => p.id === id)) { S.playlists.splice(1, 0, { id, title, count: 0, owned: true }); renderPlaylists(); }
      toast(`Created “${title}”`);
      if (onCreated) await onCreated(id); else { closeModal(); openPlaylist(id); }
    } finally { const b = $("#np-go"); if (b) b.disabled = false; }
  });
}

function setDrag(e, payload) {
  S.drag = payload;
  document.body.classList.add("dragging");
  e.dataTransfer.effectAllowed = "copyMove";
  e.dataTransfer.setData(DRAG_MIME, "1");
  e.dataTransfer.setData("text/plain", payload.label || `${payload.count} track(s)`);
  const ghost = document.createElement("div");
  ghost.textContent = payload.kind === "entries" ? `${payload.count} track${payload.count > 1 ? "s" : ""}` : (payload.label || `${payload.tracks.length} track(s)`);
  Object.assign(ghost.style, { position: "fixed", top: "-100px", padding: "6px 12px", background: "#6e8cff", color: "#fff", borderRadius: "999px", font: "600 13px system-ui" });
  document.body.append(ghost);
  e.dataTransfer.setDragImage(ghost, 10, 10);
  setTimeout(() => ghost.remove(), 0);
}
document.addEventListener("dragend", () => {
  S.drag = null;
  document.body.classList.remove("dragging");
  clearDropMarks();
});
function clearDropMarks() {
  $$(".drop-before, .drop-after").forEach((x) => x.classList.remove("drop-before", "drop-after"));
  $$(".pl-item.drop-ok").forEach((x) => x.classList.remove("drop-ok"));
  $("#drop-end").classList.remove("over");
}

$("#tbody").addEventListener("dragstart", (e) => {
  const tr = e.target.closest("tr.row");
  if (!tr) return;
  if (!S.sel.has(tr.dataset.key)) { S.sel.clear(); S.sel.add(tr.dataset.key); syncSelClasses(); }
  setDrag(e, selectionPayload());
});

function dropAllowedInTable() {
  if (!S.drag || !S.current || !S.current.owned) return false;
  if (S.drag.kind === "entries" && S.drag.source === S.current.id && S.viewSort) return false;
  return true;
}

$("#tbody").addEventListener("dragover", (e) => {
  if (!dropAllowedInTable()) return;
  const tr = e.target.closest("tr.row");
  if (!tr) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = S.drag.kind === "entries" && S.drag.source === S.current.id ? "move" : "copy";
  const r = tr.getBoundingClientRect();
  const after = e.clientY > r.top + r.height / 2;
  $$(".drop-before, .drop-after").forEach((x) => x !== tr && x.classList.remove("drop-before", "drop-after"));
  tr.classList.toggle("drop-after", after);
  tr.classList.toggle("drop-before", !after);
});
$("#tbody").addEventListener("dragleave", (e) => {
  const tr = e.target.closest("tr.row");
  if (tr && !tr.contains(e.relatedTarget)) tr.classList.remove("drop-before", "drop-after");
});
$("#tbody").addEventListener("drop", guard(async (e) => {
  const tr = e.target.closest("tr.row");
  if (!tr || !dropAllowedInTable()) return;
  e.preventDefault();
  const rect = tr.getBoundingClientRect();
  const after = e.clientY > rect.top + rect.height / 2;  // decide from the drop point itself
  clearDropMarks();
  // anchor = the playlist entry the block goes in front of (in real playlist order)
  const i = +tr.dataset.i;
  const rows = visibleRows();
  let anchorTrack;
  if (!after) anchorTrack = S.current.tracks[i];
  else { const vi = rows.findIndex((r) => r.i === i); anchorTrack = rows[vi + 1] ? rows[vi + 1].t : S.current.tracks[i + 1]; }
  // a row still being added has no entry on the server yet: the first real entry after it is the anchor
  if (anchorTrack && anchorTrack.adding) {
    anchorTrack = S.current.tracks.slice(S.current.tracks.indexOf(anchorTrack)).find((t) => !t.adding);
  }
  const position = anchorTrack ? { type: "before", before: anchorTrack.setVideoId } : { type: "end" };
  await dropInto(position, e);
}));

const dropEnd = $("#drop-end");
dropEnd.addEventListener("dragover", (e) => { if (dropAllowedInTable()) { e.preventDefault(); dropEnd.classList.add("over"); } });
dropEnd.addEventListener("dragleave", () => dropEnd.classList.remove("over"));
dropEnd.addEventListener("drop", guard(async (e) => { if (!dropAllowedInTable()) return; e.preventDefault(); clearDropMarks(); await dropInto({ type: "end" }, e); }));

async function dropInto(position, e) {
  const d = S.drag;
  if (!d) return;
  if (d.kind === "entries" && d.source === S.current.id) {
    if (position.type === "before" && d.keys.includes(position.before)) return; // dropped onto itself
    return reposition(d.refs, position);
  }
  if (d.kind === "entries") {
    const copy = e.ctrlKey || e.altKey || e.metaKey || !d.sourceEditable;
    return transfer(copy ? "copy" : "move", d, S.current.id, position);
  }
  return addTracks(S.current.id, await dragTracks(d), position, d.label);
}

// Tracks of a "tracks" drag; an album drag carries only its search cache key, so its tracks load here.
async function dragTracks(d) {
  return d.tracks || albumTracks(d.albumKey);
}

// Adds `tracks` to the playlist `target` at `position`; their rows show there at once.
function addTracks(target, tracks, position, label) {
  const edit = addingEdit(target, tracks, position);
  return submit(jobRequest("/api/ops/add", { target, videoIds: tracks.map((t) => t.videoId), position, label }), edit);
}

function setPanelOpen(open) {
  $("#layout").classList.toggle("no-panel", !open);
  $("#btn-panel").setAttribute("aria-pressed", String(open));
  localStorage.setItem("reshelf.panel", open ? "1" : "0");
  placeNotices();
}
$("#btn-panel").onclick = () => setPanelOpen($("#layout").classList.contains("no-panel"));
setPanelOpen(localStorage.getItem("reshelf.panel") !== "0");

function setCompactRows(compact) {
  $("#tracks").classList.toggle("compact", compact);
  $("#btn-compact").setAttribute("aria-pressed", String(compact));
  localStorage.setItem("reshelf.compact", compact ? "1" : "0");
}
$("#btn-compact").onclick = () => setCompactRows(!$("#tracks").classList.contains("compact"));
setCompactRows(localStorage.getItem("reshelf.compact") === "1");

const PANEL_WIDTHS = {
  sidebar: { cssVar: "--sidebar-w", min: 180, max: 520 },
  panel: { cssVar: "--panel-w", min: 260, max: 760 },
};
const MAIN_MIN_WIDTH = 360;

function setPanelWidth(name, px) {
  const layout = $("#layout");
  const otherWidth = name === "sidebar" ? $("#panel").offsetWidth : $(".sidebar").offsetWidth;
  const room = window.innerWidth - otherWidth - MAIN_MIN_WIDTH;
  const { cssVar, min, max } = PANEL_WIDTHS[name];
  layout.style.setProperty(cssVar, `${Math.round(Math.max(min, Math.min(max, room, px)))}px`);
}

for (const name of Object.keys(PANEL_WIDTHS)) {
  const saved = Number(localStorage.getItem(`reshelf.width.${name}`));
  if (saved) setPanelWidth(name, saved);
}

$$(".resizer").forEach((handle) => {
  const name = handle.dataset.resize;
  const pane = handle.parentElement;
  handle.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    handle.classList.add("active");
    document.body.classList.add("resizing");
    const startX = e.clientX;
    const startWidth = pane.offsetWidth;
    const growsRightward = name === "sidebar";  // the right panel grows when dragged left
    const onMove = (ev) => setPanelWidth(name, startWidth + (growsRightward ? 1 : -1) * (ev.clientX - startX));
    const onEnd = () => {
      handle.removeEventListener("pointermove", onMove);
      handle.removeEventListener("pointerup", onEnd);
      handle.removeEventListener("pointercancel", onEnd);
      handle.classList.remove("active");
      document.body.classList.remove("resizing");
      localStorage.setItem(`reshelf.width.${name}`, String(pane.offsetWidth));
    };
    handle.addEventListener("pointermove", onMove);
    handle.addEventListener("pointerup", onEnd);
    handle.addEventListener("pointercancel", onEnd);
  });
  handle.addEventListener("dblclick", () => {
    $("#layout").style.removeProperty(PANEL_WIDTHS[name].cssVar);
    localStorage.removeItem(`reshelf.width.${name}`);
  });
});

$$(".tab").forEach((b) => b.onclick = () => {
  $$(".tab").forEach((x) => x.classList.toggle("active", x === b));
  S.searchKind = b.dataset.kind;
  if ($("#search-q").value.trim()) runSearch();
});
$("#search-form").onsubmit = (e) => { e.preventDefault(); runSearch(); };

// Panel items by key: search results by their index, artist releases by their browseId.
const searchCache = new Map();
let searchResults = null;  // the last search's results, shown again when going back from an artist or a release
const PANEL_HINT = $("#results").innerHTML;  // shown before the first search
// Search, discography and release share the panel: only the reply to the newest of them fills it.
let panelRun = 0;
// What the panel shows or loads, {artist: channelId} or {album: browseId}; null for search results. The views
// before it wait in panelHistory for the Back button.
let panelView = null;
const panelHistory = [];

const runSearch = guard(async () => {
  const q = $("#search-q").value.trim();
  if (!q) return;
  const run = ++panelRun;
  S.artist = null;
  S.album = null;
  panelView = null;
  panelHistory.length = 0;
  $("#results").innerHTML = `<div class="pad muted">Searching…</div>`;
  const results = await api("GET", `/api/search?q=${encodeURIComponent(q)}&kind=${S.searchKind}`);
  if (run !== panelRun) return;
  searchResults = results;
  searchCache.clear();
  renderSearchResults();
});

// "album", "EP", "single", ... as a word inside a sentence
const releaseWord = (r) => r.albumType === "EP" ? "EP" : (r.albumType || "album").toLowerCase();

function albumItemHtml(key, r, subHtml) {
  const kind = releaseWord(r);
  return `
    <div class="r-item album" draggable="true" data-r="${esc(key)}" title="Click to show tracks · drag to add the whole ${kind}">
      ${img(r.thumb)}
      <div class="r-main"><div class="r-title">${esc(r.title)}</div><div class="r-sub">${subHtml}<span class="rel-status" data-status="${esc(key)}"></span></div></div>
      <button class="icon-btn" data-add="${esc(key)}" title="Add whole ${kind}">＋</button>
    </div><div class="r-album-tracks" id="alb-${esc(key)}" hidden></div>`;
}

// Matching uses the server's songKey, so the panel and the duplicate finder agree on "same song".
let indexedPlaylist = null;
let playlistIndex = null;
function currentPlaylistIndex() {
  if (!S.current) return null;
  if (indexedPlaylist !== S.current) {
    indexedPlaylist = S.current;
    playlistIndex = { videoIds: new Set(S.current.tracks.map((t) => t.videoId)), songKeys: new Set(S.current.tracks.map((t) => t.songKey)) };
  }
  return playlistIndex;
}

// "exact" (this video is in the open playlist), "other" (another version of the song is) or "" (neither)
function presenceOf(t) {
  const index = currentPlaylistIndex();
  if (!index) return "";
  if (index.videoIds.has(t.videoId)) return "exact";
  return t.songKey && index.songKeys.has(t.songKey) ? "other" : "";
}

function markHtml(presence) {
  if (presence === "exact") return `<span class="mark exact" title="In the open playlist">✓</span>`;
  if (presence === "other") return `<span class="mark other" title="Another version of this song is in the open playlist">other version</span>`;
  return "";
}

// Tracks of a release that the open playlist lacks, one per song.
function missingTracks(tracks) {
  const seen = new Set();
  return tracks.filter((t) => {
    if (presenceOf(t) || seen.has(t.songKey)) return false;
    seen.add(t.songKey);
    return true;
  });
}

function releaseStatusHtml(key) {
  const r = searchCache.get(key);
  if (!S.current || !r || !r.tracks) return "";
  const present = r.tracks.filter((t) => presenceOf(t)).length;
  const missing = missingTracks(r.tracks).length;
  if (!missing) return ` · <span class="ok-text">✓ all in playlist</span>`;
  const have = present ? `${present} of ${r.tracks.length} in playlist` : "none in playlist";
  return ` · ${have} · <button class="link-btn" data-addmissing="${esc(key)}" title="Add the songs the playlist lacks">＋ ${missing} missing</button>`;
}

function panelTrackOf(item) {
  if (item.dataset.at) {
    const [key, ti] = item.dataset.at.split(":");
    return searchCache.get(key).tracks[+ti];
  }
  const r = searchCache.get(item.dataset.r);
  return r && r.type === "track" ? r : null;
}

// Refreshes every ✓, "other version" and release count in the panel against the open playlist.
function updatePanelMarks() {
  $$("#results [data-mark]").forEach((el) => {
    const t = panelTrackOf(el.closest(".r-item"));
    el.innerHTML = t ? markHtml(presenceOf(t)) : "";
  });
  $$("#results [data-status]").forEach((el) => { el.innerHTML = releaseStatusHtml(el.dataset.status); });
  if (S.artist) updateAddAllMissing();
}

function renderSearchResults() {
  if (!searchResults) { $("#results").innerHTML = PANEL_HINT; return; }
  searchResults.forEach((r, i) => searchCache.set(String(i), r));
  if (!searchResults.length) { $("#results").innerHTML = `<div class="pad muted">No results.</div>`; return; }
  $("#results").innerHTML = searchResults.map((r, i) => {
    if (r.type === "album") return albumItemHtml(String(i), r, [esc(r.albumType), artistLinksHtml(r), esc(r.year)].filter(Boolean).join(" · "));
    if (r.type === "artist") return `
      <div class="r-item artist" data-artist="${i}" title="Show all releases">
        ${img(r.thumb)}
        <div class="r-main"><div class="r-title">${esc(r.name)}</div><div class="r-sub">Artist</div></div>
        <span class="r-chevron">›</span>
      </div>`;
    return `
    <div class="r-item" draggable="true" data-r="${i}">
      ${img(r.thumb)}
      <div class="r-main"><div class="r-title">${esc(r.title)}${typeBadge(r.videoType)}<span data-mark></span></div><div class="r-sub">${[artistLinksHtml(r), albumLinkHtml(r)].filter(Boolean).join(" · ")}${r.duration ? " · " + fmtDur(r.duration) : ""}</div></div>
      <button class="icon-btn" data-add="${i}" title="Add to current playlist">＋</button>
    </div>`;
  }).join("");
  updatePanelMarks();
}

async function albumTracks(key) {
  const r = searchCache.get(String(key));
  if (!r.tracks) {
    const a = await api("GET", `/api/albums/${encodeURIComponent(r.browseId)}`);
    r.tracks = a.tracks;
  }
  return r.tracks;
}

function renderAlbumTracks(key, tracks) {
  const kind = releaseWord(searchCache.get(key));
  return `<div class="r-album-bar"><button class="btn small" data-addall="${esc(key)}">＋ Add all ${tracks.length}</button><span class="muted small">or drag the ${kind} or single tracks</span></div>` +
    tracks.map((t, ti) => `<div class="r-item" draggable="true" data-at="${esc(key)}:${ti}">
      <span class="r-num">${ti + 1}</span>
      <div class="r-main"><div class="r-title">${esc(t.title)}<span data-mark></span></div><div class="r-sub">${artistLinksHtml(t)}${t.duration ? " · " + fmtDur(t.duration) : ""}</div></div>
      <button class="icon-btn" data-addt="${esc(key)}:${ti}" title="Add">＋</button></div>`).join("");
}

async function expandRelease(key) {
  const box = document.getElementById(`alb-${key}`);
  if (!box) return;
  box.hidden = false;
  if (!searchCache.get(key).tracks) box.innerHTML = `<div class="pad muted">Loading…</div>`;
  const tracks = await albumTracks(key);
  box.innerHTML = renderAlbumTracks(key, tracks);
  updatePanelMarks();
}

const RELEASE_TYPES = [["all", "All"], ["Album", "Albums"], ["EP", "EPs"], ["Single", "Singles"]];
const RELEASE_TYPE_ORDER = { Album: 0, EP: 1, Single: 2 };
const ARTIST_MAX_AGE_SECONDS = 24 * 3600;
const discoPrefs = Object.assign({ type: "all", newestFirst: true, unfolded: false },
  JSON.parse(localStorage.getItem("reshelf.disco") || "{}"));
const saveDiscoPrefs = () => localStorage.setItem("reshelf.disco", JSON.stringify(discoPrefs));

// Opens an artist or a release in the panel from a link or a search result; Back returns to what it showed.
function showInPanel(view) {
  setPanelOpen(true);
  if (panelView && panelView.artist === view.artist && panelView.album === view.album) return;
  if (panelView) panelHistory.push(panelView);
  openPanelView(view);
}

function panelBack() {
  const previous = panelHistory.pop();
  if (previous) return openPanelView(previous);
  panelView = null;
  S.artist = null;
  S.album = null;
  releaseLoadRun++;
  panelRun++;
  renderSearchResults();
}

function openPanelView(view) {
  panelView = view;
  $("#results").scrollTop = 0;
  return view.artist ? openArtist(view.artist) : openAlbum(view.album);
}

const backButtonHtml = () =>
  `<button class="icon-btn" data-disco="back" title="${panelHistory.length ? "Back" : "Back to search results"}">‹</button>`;

const openArtist = guard(async (channelId, { refresh = false } = {}) => {
  const run = ++panelRun;
  if (!refresh) $("#results").innerHTML = `<div class="pad muted">Loading discography…</div>`;
  const artist = await api("GET", `/api/artists/${encodeURIComponent(channelId)}${refresh ? "?refresh=true" : ""}`);
  if (run !== panelRun) return;
  S.album = null;
  S.artist = artist;
  renderArtist();
  if (!refresh && Date.now() / 1000 - artist.fetched_at > ARTIST_MAX_AGE_SECONDS) openArtist(channelId, { refresh: true });
});

const openAlbum = guard(async (browseId) => {
  const run = ++panelRun;
  releaseLoadRun++;
  $("#results").innerHTML = `<div class="pad muted">Loading tracks…</div>`;
  const album = await api("GET", `/api/albums/${encodeURIComponent(browseId)}`);
  if (run !== panelRun) return;
  S.artist = null;
  S.album = album;
  renderAlbum();
});

// One release with its tracks; the head drags the whole release, like a release row in the search results.
function renderAlbum() {
  const a = S.album;
  const key = a.browseId;
  const r = { type: "album", browseId: key, title: a.title, albumType: a.releaseType, artists: a.artists, year: a.year, thumb: a.thumb, tracks: a.tracks };
  searchCache.set(key, r);
  $("#results").innerHTML = `
    <div class="disco-head album-head" draggable="true" data-r="${esc(key)}" title="Drag to add the whole ${releaseWord(r)}">
      ${backButtonHtml()}
      ${img(a.thumb)}
      <div class="r-main"><div class="r-title disco-name">${esc(a.title)}</div><div class="r-sub">${[esc(a.releaseType), artistLinksHtml(a), esc(a.year)].filter(Boolean).join(" · ")}<span class="rel-status" data-status="${esc(key)}"></span></div></div>
    </div>
    <div class="r-album-tracks">${renderAlbumTracks(key, a.tracks)}</div>`;
  updatePanelMarks();
}

// Releases of the chosen type by year; within a year albums, then EPs, then singles; releases without a year last.
function visibleReleases() {
  const { type, newestFirst } = discoPrefs;
  const shown = S.artist.releases.map((r, order) => ({ r, order }))
    .filter(({ r }) => type === "all" || r.releaseType === type);
  const yearOf = (r) => Number(r.year) || null;
  shown.sort((a, b) => {
    const ya = yearOf(a.r), yb = yearOf(b.r);
    if (ya !== yb) {
      if (ya === null) return 1;
      if (yb === null) return -1;
      return newestFirst ? yb - ya : ya - yb;
    }
    const typeDiff = (RELEASE_TYPE_ORDER[a.r.releaseType] ?? 3) - (RELEASE_TYPE_ORDER[b.r.releaseType] ?? 3);
    return typeDiff || a.order - b.order;
  });
  return shown.map(({ r }) => r);
}

function renderArtist() {
  const a = S.artist;
  const count = (type) => type === "all" ? a.releases.length : a.releases.filter((r) => r.releaseType === type).length;
  const releases = visibleReleases();
  for (const r of releases) {
    if (!searchCache.has(r.browseId)) searchCache.set(r.browseId, { type: "album", browseId: r.browseId, title: r.title, albumType: r.releaseType, artists: a.name, year: r.year, thumb: r.thumb });
  }
  $("#results").innerHTML = `
    <div class="disco-head">
      ${backButtonHtml()}
      ${img(a.thumb)}
      <div class="r-main"><div class="r-title disco-name">${esc(a.name)}</div><div class="r-sub">${a.releases.length} releases · updated ${esc(ago(a.fetched_at))}</div></div>
      <button class="icon-btn" data-disco="refresh" title="Reload the discography from YouTube Music">↻</button>
    </div>
    <div class="disco-bar">
      <div class="chips">${RELEASE_TYPES.map(([type, label]) => `<button class="chip${discoPrefs.type === type ? " active" : ""}" data-type="${type}"${count(type) ? "" : " disabled"}>${label} <span class="chip-n">${count(type)}</span></button>`).join("")}</div>
      <div class="chips">
        <button class="chip" data-disco="order" title="Change the date order">${discoPrefs.newestFirst ? "Newest first ↓" : "Oldest first ↑"}</button>
        <button class="chip${discoPrefs.unfolded ? "" : " active"}" data-disco="compact">Compact</button>
        <button class="chip${discoPrefs.unfolded ? " active" : ""}" data-disco="unfolded" title="Show the tracks of every release">Unfolded</button>
      </div>
      <div class="disco-missing" id="disco-missing"></div>
    </div>` +
    (releases.length ? releases.map((r) => albumItemHtml(r.browseId, searchCache.get(r.browseId), esc([r.releaseType, r.year].filter(Boolean).join(" · ")))).join("")
      : `<div class="pad muted">No releases of this type.</div>`);
  updatePanelMarks();
  loadReleases(releases.map((r) => r.browseId));
}

// Loads the tracks of every shown release, so counts and "missing" show without opening each one; unfolded, it
// also opens them. One album read at a time, so a large discography never fires dozens of requests at once.
// A newer render of the panel ends the loop, so two loops never fetch side by side.
let releaseLoadRun = 0;
async function loadReleases(keys) {
  const run = ++releaseLoadRun;
  for (const key of keys) {
    if (run !== releaseLoadRun || !S.artist) return;
    try {
      if (discoPrefs.unfolded) await expandRelease(key);
      else { await albumTracks(key); updatePanelMarks(); }
    } catch (e) { toast(e.message, true); return; }
  }
}

// One track per missing song over the shown releases, in their shown order. A song on several releases is taken
// from an album before an EP before a single, so a discography playlist gets album versions.
function allMissingTracks() {
  const releases = visibleReleases().map((r) => searchCache.get(r.browseId));
  const rank = (r) => RELEASE_TYPE_ORDER[r.albumType] ?? 3;
  const best = new Map();  // songKey -> {rank, track}
  for (const r of releases) {
    for (const t of missingTracks(r.tracks || [])) {
      const kept = best.get(t.songKey);
      if (!kept || rank(r) < kept.rank) best.set(t.songKey, { rank: rank(r), track: t });
    }
  }
  const chosen = new Set([...best.values()].map((x) => x.track));
  return releases.flatMap((r) => (r.tracks || []).filter((t) => chosen.has(t)));
}

function updateAddAllMissing() {
  const box = $("#disco-missing");
  if (!box) return;
  const releases = visibleReleases();
  const loaded = releases.filter((r) => searchCache.get(r.browseId)?.tracks).length;
  const targetButton = `<button class="select-btn" data-disco="target" title="Choose the playlist to add to">${esc(S.current?.title ?? "Choose a playlist")}</button>`;
  let html;
  if (!S.current) html = `${targetButton}<span class="muted small">to see what it lacks</span>`;
  else if (loaded < releases.length) html = `<span class="muted small">Checking releases… ${loaded} of ${releases.length}</span>`;
  else {
    const n = allMissingTracks().length;
    html = n ? `<button class="btn small primary" data-disco="addmissing">＋ Add all missing (${n})</button><span class="muted small">to</span>${targetButton}`
      : `<span class="ok-text small">✓ Every song shown is in</span>${targetButton}`;
  }
  box.innerHTML = html;
}

function addTracksToCurrent(tracks, label) {
  if (!S.current || !S.current.owned) return toast("Open one of your own playlists first", true);
  if (!tracks.length) return toast("Nothing missing");
  return addTracks(S.current.id, tracks, insertPosition(), label);
}

$("#results").addEventListener("click", (e) => {
  const artistItem = e.target.closest("[data-artist]");
  if (artistItem) return showInPanel({ artist: searchCache.get(artistItem.dataset.artist).browseId });
  const typeChip = e.target.closest("[data-type]");
  if (typeChip) { discoPrefs.type = typeChip.dataset.type; saveDiscoPrefs(); return renderArtist(); }
  const control = e.target.closest("[data-disco]");
  if (!control) return;
  const action = control.dataset.disco;
  if (action === "back") return panelBack();
  if (action === "refresh") return openArtist(S.artist.browseId, { refresh: true });
  if (action === "addmissing") return guard(addTracksToCurrent)(allMissingTracks(), `missing songs of ${S.artist.name}`);
  if (action === "target") return panelTargetDialog();
  if (action === "order") discoPrefs.newestFirst = !discoPrefs.newestFirst;
  if (action === "compact") discoPrefs.unfolded = false;
  if (action === "unfolded") discoPrefs.unfolded = true;
  saveDiscoPrefs();
  renderArtist();
});

function insertPosition() {
  const v = $("#insert-at").value;
  if (v === "top") return { type: "top" };
  if (v === "before-sel" || v === "after-sel") {
    const sel = selectedEntries();
    if (!sel.length) { toast("No track selected — adding at the end"); return { type: "end" }; }
    if (v === "before-sel") return { type: "before", before: sel[0].t.setVideoId };
    const next = S.current.tracks[sel[sel.length - 1].i + 1];
    return next ? { type: "before", before: next.setVideoId } : { type: "end" };
  }
  return { type: "end" };
}

$("#results").addEventListener("click", guard(async (e) => {
  const add = e.target.closest("[data-add]");
  const addTrack = e.target.closest("[data-addt]");
  const addAll = e.target.closest("[data-addall]");
  const addMissing = e.target.closest("[data-addmissing]");
  if (addMissing) {
    const r = searchCache.get(addMissing.dataset.addmissing);
    return addTracksToCurrent(missingTracks(r.tracks), `missing songs of ${releaseWord(r)} “${r.title}”`);
  }
  if (add || addTrack || addAll) {
    if (!S.current || !S.current.owned) return toast("Open one of your own playlists first", true);
    let tracks, label;
    if (addTrack) {
      const [ai, ti] = addTrack.dataset.addt.split(":");
      const t = (await albumTracks(ai))[+ti];
      tracks = [t]; label = t.title;
    } else {
      const key = (add || addAll).dataset.add ?? addAll.dataset.addall;
      const r = searchCache.get(key);
      if (r.type === "album") { tracks = await albumTracks(key); label = `${releaseWord(r)} “${r.title}”`; }
      else { tracks = [r]; label = `“${r.title}”`; }
    }
    return addTracks(S.current.id, tracks, insertPosition(), label);
  }
  const item = e.target.closest(".r-item.album");
  if (item) {
    const box = document.getElementById(`alb-${item.dataset.r}`);
    if (!box.hidden) { box.hidden = true; return; }
    await expandRelease(item.dataset.r);
  }
}));

// A click on an artist or album name opens it in the panel instead of selecting, expanding or playing what holds it.
// Ctrl, Cmd and Shift clicks still select table rows.
document.addEventListener("click", (e) => {
  const ref = e.target.closest(".ref");
  if (!ref || e.ctrlKey || e.metaKey || e.shiftKey) return;
  e.stopPropagation();
  showInPanel(ref.dataset.goArtist ? { artist: ref.dataset.goArtist } : { album: ref.dataset.goAlbum });
}, true);

$("#results").addEventListener("dragstart", (e) => {
  const el = e.target.closest(".r-item, .album-head");
  if (!el) return;
  if (el.dataset.at) {
    const [ai, ti] = el.dataset.at.split(":");
    const t = searchCache.get(ai).tracks[+ti];
    return setDrag(e, { kind: "tracks", tracks: [t], label: `“${t.title}”` });
  }
  const r = searchCache.get(el.dataset.r);
  if (r.type === "album") {
    // tracks may not be loaded yet: the drop loads them (dragTracks)
    return setDrag(e, { kind: "tracks", albumKey: el.dataset.r, label: `${releaseWord(r)} “${r.title}”` });
  }
  setDrag(e, { kind: "tracks", tracks: [r], label: `“${r.title}”` });
});

// A request that starts a job: `body` posted to `path` when submit calls it. Build it when the user acts, so it
// keeps the playlist and position of that moment.
const jobRequest = (path, body) => () => api("POST", path, body);

// Starts a job with `request()` (jobRequest) once every request of an earlier call has been answered: requests
// sent side by side could reach the server's job queue in another order than the edits the table shows.
// `edits`: the edits (startEdit) the table shows for the job.
let lastJobRequest = Promise.resolve();
async function submit(request, ...edits) {
  const sent = lastJobRequest.then(request);
  lastJobRequest = sent.catch(() => {});
  let job;
  try { job = await sent; } catch (e) { edits.forEach(dropEdit); throw e; }
  edits.forEach((edit) => { edit.job = job.id; });
  S.jobs.set(job.id, job);
  renderDock();
  if (job.kind === "rate") renderPlaylists();
  pollJobs();
  return job;
}

function pollJobs(initial = false) {
  if (S.pollTimer) return;
  const tick = async () => {
    S.pollTimer = null;
    if (initial) {
      initial = false;
      try { for (const j of await api("GET", "/api/jobs")) if (["queued", "running"].includes(j.status)) S.jobs.set(j.id, j); } catch {}
      renderPlaylists();
    }
    const active = [...S.jobs.values()].filter((j) => ["queued", "running"].includes(j.status));
    for (const j of active) {
      try {
        const n = await api("GET", `/api/jobs/${j.id}`);
        n._seenAt = j._seenAt || Date.now();
        n.touchesLikes = j.touchesLikes;  // set here, not by the server
        S.jobs.set(j.id, n);
        if (!["queued", "running"].includes(n.status)) await onJobFinished(n);
      } catch { /* server restarting? keep polling */ }
    }
    renderDock();
    if ([...S.jobs.values()].some((j) => ["queued", "running"].includes(j.status))) S.pollTimer = setTimeout(tick, 600);
  };
  S.pollTimer = setTimeout(tick, initial ? 0 : 300);
}

const UNDOABLE_KINDS = new Set(["add", "copy", "move", "remove", "reposition", "sort", "rate", "restore"]);
const undoButtons = [];  // [{button, touched}] of result toasts still on screen

// The result toast of a finished edit offers Undo. A later edit of the same playlists takes older Undo
// buttons away, since undoing the older change would also roll back the newer one.
function resultToast(j) {
  const touched = j.touched || [];
  for (const u of undoButtons) if (u.touched.some((p) => touched.includes(p))) u.button.remove();
  undoButtons.splice(0, undoButtons.length, ...undoButtons.filter((u) => u.button.isConnected));
  const msg = j.message || `${j.title}: done`;
  if (!UNDOABLE_KINDS.has(j.kind) || !j.opId) return toast(msg);
  const el = toast(msg, false, { label: "Undo", run: () => undoOp(j.opId, j.kind === "rate") });
  undoButtons.push({ button: el.querySelector(".toast-action"), touched });
}

// `touchesLikes`: the undo changes ratings, so Liked Music shows its spinner until it is re-read.
const undoOp = guard(async (opId, touchesLikes) => {
  const job = await submit(jobRequest(`/api/history/${opId}/undo`));
  if (touchesLikes) { job.touchesLikes = true; renderPlaylists(); }
});

async function onJobFinished(j) {
  if (j.status === "done") resultToast(j);
  else if (j.status === "failed") toast(`${j.title} failed: ${j.error}`, true);
  // a rating change touches only Liked Music, but the hearts of every playlist show it
  const ratingChanged = j.kind === "rate" || j.touchesLikes;
  const ownEdits = S.edits.filter((e) => e.job === j.id);
  const endedAt = Date.now();
  ownEdits.forEach((e) => { e.ended = endedAt; });
  // the reload drops this job's edits; a selection made while it ran stays, its removed rows leave it
  const showsEdit = S.current && ownEdits.some((e) => editConcerns(e, S.current.id));
  if (S.current && ((j.touched || []).includes(S.current.id) || ratingChanged || showsEdit)) {
    await openPlaylist(S.current.id, { keepSel: showsEdit || ["reposition", "sort", "add", "rate", "undo"].includes(j.kind) });
  }
  // an ended edit of a playlist not shown is not needed: opening it reads the copy the job left in the cache
  S.edits = S.edits.filter((e) => !e.ended || (S.current && editConcerns(e, S.current.id)));
  if ((j.touched || []).length) { try { await loadPlaylists(false); } catch {} }
  if (j.kind === "rate" || j.touchesLikes) { j.settled = true; renderPlaylists(); }
  if (j.kind === "dupes" && j.status === "done") showDupesResult(j.result);
  if (j.kind === "backup" && j.status === "done") {
    const a = document.createElement("a");
    a.href = `/api/backups/download?name=${encodeURIComponent(j.result.file)}&token=${encodeURIComponent(TOKEN)}`;
    a.download = j.result.file;
    a.click();
  }
  setTimeout(() => { const x = S.jobs.get(j.id); if (x && x.status === "done") { S.jobs.delete(j.id); renderDock(); } }, 2500);
}

function renderDock() {
  const jobs = [...S.jobs.values()].sort((a, b) => a.id - b.id).slice(-5);
  $("#dock").innerHTML = jobs.map((j) => {
    const pct = j.total ? Math.min(100, Math.round((j.done / j.total) * 100)) : 0;
    const running = ["queued", "running"].includes(j.status);
    let eta = "";
    if (running && j.total && j.done > 2 && j._seenAt) {
      const rate = j.done / ((Date.now() - j._seenAt) / 1000);
      const left = (j.total - j.done) / Math.max(rate, 0.01);
      if (left > 8) eta = ` · ~${left > 90 ? Math.round(left / 60) + " min" : Math.round(left) + " s"} left`;
    }
    return `<div class="job ${j.status}">
      <div class="job-top"><span class="job-title">${esc(j.title)}</span>
        ${running ? `<button class="btn small ghost" data-cancel="${j.id}">Cancel</button>` : `<button class="icon-btn" data-dismiss="${j.id}" title="Dismiss">✕</button>`}</div>
      <div class="job-msg">${esc(j.status === "failed" ? j.error : (j.message || j.status))}${j.total ? ` · ${j.done}/${j.total}` : ""}${eta}</div>
      ${running ? `<div class="bar${j.total ? "" : " indet"}"><i style="width:${pct}%"></i></div>` : ""}
    </div>`;
  }).join("");
}
$("#dock").addEventListener("click", guard(async (e) => {
  const c = e.target.closest("[data-cancel]");
  const d = e.target.closest("[data-dismiss]");
  if (c) { await api("POST", `/api/jobs/${c.dataset.cancel}/cancel`); toast("Cancelling after the current step…"); }
  if (d) { S.jobs.delete(+d.dataset.dismiss); renderDock(); }
}));

function openModal(html, cls = "") {
  // fresh element each time so listeners from a previous dialog can't fire again
  const old = $("#modal");
  const m = old.cloneNode(false);
  m.className = "modal " + cls;
  m.innerHTML = html;
  old.replaceWith(m);
  $("#modal-bg").hidden = false;
  placeNotices();
}
function closeModal() { $("#modal-bg").hidden = true; $("#modal").innerHTML = ""; placeNotices(); }
$("#modal-bg").addEventListener("click", (e) => { if (e.target.id === "modal-bg" || e.target.closest("[data-close]")) closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal-bg").hidden && $("#confirm-bg").hidden) closeModal(); });

// A yes/no question over the page and over any open dialog, which stays open behind it.
// Resolves true for the OK button, false for Cancel, Escape or a click beside it.
function askConfirm({ title, text = "", ok = "OK", danger = false }) {
  const bg = $("#confirm-bg");
  bg.innerHTML = `
    <div class="modal narrow" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title">
      <div class="modal-head"><h2 id="confirm-title">${esc(title)}</h2></div>
      ${text ? `<div class="modal-body confirm-text">${esc(text)}</div>` : ""}
      <div class="modal-foot"><button class="btn" data-answer="no">Cancel</button><button class="btn primary${danger ? " danger" : ""}" data-answer="yes">${esc(ok)}</button></div>
    </div>`;
  bg.hidden = false;
  placeNotices();
  bg.querySelector("[data-answer=yes]").focus();
  return new Promise((resolve) => {
    const answer = (yes) => {
      document.removeEventListener("keydown", onKey, true);
      bg.onclick = null;
      bg.hidden = true;
      bg.innerHTML = "";
      placeNotices();
      resolve(yes);
    };
    // capture phase: Escape answers here and never reaches the dialog behind or the track list
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); answer(false); } };
    document.addEventListener("keydown", onKey, true);
    bg.onclick = (e) => {
      const b = e.target.closest("[data-answer]");
      if (b) answer(b.dataset.answer === "yes");
      else if (e.target === bg) answer(false);
    };
  });
}

$("#btn-dupes").onclick = () => {
  const editable = S.playlists.filter(isEditable);
  openModal(`
    <div class="modal-head"><h2>Find duplicates</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      <div class="dg-filters">
        <label><input type="radio" name="scope" value="within" checked> inside each playlist</label>
        <label><input type="radio" name="scope" value="across"> across playlists</label>
        <label title="Same song, different upload: album version vs. music video, remasters, “feat.” spelling…"><input type="checkbox" id="dp-fuzzy" checked> also match same song, different version</label>
        <label title="Otherwise playlists loaded in the last hour are reused"><input type="checkbox" id="dp-refresh"> reload everything</label>
      </div>
      <div class="muted small" style="margin-bottom:6px">Playlists to scan (${editable.length} editable; Liked Music is included for “across” checks but never edited):</div>
      <div class="pick-list" id="dp-list" style="max-height:34vh">${S.playlists.map((p) => `<label class="pick"><input type="checkbox" value="${esc(p.id)}" ${isEditable(p) ? "checked" : ""}> <span>${esc(p.title)}</span><span class="pl-count">${p.count ?? ""}</span></label>`).join("")}</div>
      <div class="row-opts"><button class="btn small ghost" id="dp-all">All</button><button class="btn small ghost" id="dp-none">None</button></div>
    </div>
    <div class="modal-foot"><button class="btn" data-close>Cancel</button><button class="btn primary" id="dp-go">Scan</button></div>`);
  // Liked Music is never edited, so it only matters as the other side of an "across" check.
  $$("input[name=scope]").forEach((r) => (r.onchange = () => {
    const liked = $("#dp-list input[value=LM]");
    if (liked) liked.checked = $("input[name=scope]:checked").value === "across";
  }));
  $("#dp-all").onclick = () => $$("#dp-list input").forEach((x) => (x.checked = true));
  $("#dp-none").onclick = () => $$("#dp-list input").forEach((x) => (x.checked = false));
  $("#dp-go").onclick = guard(async () => {
    const playlists = $$("#dp-list input:checked").map((x) => x.value);
    if (!playlists.length) return toast("Pick at least one playlist", true);
    const body = { playlists, scope: $("input[name=scope]:checked").value, fuzzy: $("#dp-fuzzy").checked, refresh: $("#dp-refresh").checked };
    closeModal();
    await submit(jobRequest("/api/dupes/scan", body));
    scanToast = toast("Scanning… results open when done");
  });
};

let scanToast = null;  // removed when the results open, so it never lies over them

function showDupesResult(res) {
  if (scanToast) { scanToast.remove(); scanToast = null; }
  const groups = res.groups;
  const within = res.scope === "within";
  const vt = (t) => t === "MUSIC_VIDEO_TYPE_ATV" ? "album" : t === "MUSIC_VIDEO_TYPE_OMV" ? "video" : t === "MUSIC_VIDEO_TYPE_UGC" ? "upload" : "";
  const body = groups.length ? groups.map((g, gi) => `
    <div class="dg" data-g="${gi}">
      <div class="dg-head"><span class="kind ${g.kind}">${g.kind === "exact" ? "same video" : "same song"}</span><span class="label" title="${esc(g.label)}">${esc(g.label)}</span><span class="muted small">${g.items.length}×</span></div>
      ${g.items.map((o, oi) => `
        <label class="dg-row${oi === g.keep ? " keep" : ""}">
          <input type="checkbox" data-g="${gi}" data-o="${oi}" ${o.owned ? "" : "disabled"} ${within && o.owned && oi !== g.keep ? "checked" : ""}>
          <span class="pl" title="${esc(o.playlistTitle)}">${esc(o.playlistTitle)} #${o.pos + 1}</span>
          <span title="${esc(o.title)}">${esc(o.title)}${o.available ? "" : ` <span class="badge">unavailable</span>`}</span>
          <span class="muted" title="${esc(o.album || o.artists)}">${esc(o.album || o.artists)}</span>
          <span class="muted small">${vt(o.videoType)}</span>
          <span class="muted small">${o.duration ? fmtDur(o.duration) : ""}${oi === g.keep ? ` <span class="keep-badge" title="Suggested copy to keep">keep</span>` : ""}</span>
        </label>`).join("")}
    </div>`).join("") : `<div class="pad muted">No duplicates found in ${res.scanned} playlists (${res.tracks} tracks). 🎉</div>`;
  openModal(`
    <div class="modal-head"><h2>${groups.length} duplicate group${groups.length === 1 ? "" : "s"}</h2><span class="muted small">${res.scanned} playlists · ${res.tracks} tracks · ${within ? "inside each playlist" : "across playlists"}</span><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      ${groups.length ? `<div class="dg-filters">
        <span class="muted small">Ticked rows get removed. <span class="keep-badge">keep</span> marks the suggested copy to keep (available, album version, earliest).</span>
        <button class="btn small ghost" id="dr-suggest">Tick all but keeper</button>
        <button class="btn small ghost" id="dr-exact">Only “same video” groups</button>
        <button class="btn small ghost" id="dr-none">Untick all</button>
      </div>` : ""}
      ${body}
    </div>
    <div class="modal-foot"><span class="grow muted small" id="dr-count"></span><button class="btn" data-close>Close</button>${groups.length ? `<button class="btn primary danger" id="dr-go">Remove ticked</button>` : ""}</div>`);
  if (!groups.length) return;
  const boxes = () => $$("#modal input[type=checkbox][data-g]");
  const count = () => {
    boxes().forEach((b) => b.closest(".dg-row").classList.toggle("remove", b.checked));
    const n = boxes().filter((b) => b.checked).length;
    $("#dr-count").textContent = `${n} to remove`;
    $("#dr-go").disabled = !n;
  };
  count();
  $("#modal").addEventListener("change", count);
  $("#dr-suggest").onclick = () => { boxes().forEach((b) => { if (!b.disabled) b.checked = +b.dataset.o !== groups[+b.dataset.g].keep; }); count(); };
  $("#dr-exact").onclick = () => { boxes().forEach((b) => { if (!b.disabled) b.checked = groups[+b.dataset.g].kind === "exact" && +b.dataset.o !== groups[+b.dataset.g].keep; }); count(); };
  $("#dr-none").onclick = () => { boxes().forEach((b) => (b.checked = false)); count(); };
  $("#dr-go").onclick = guard(async () => {
    const items = {};
    let n = 0;
    for (const b of boxes().filter((x) => x.checked)) {
      const o = groups[+b.dataset.g].items[+b.dataset.o];
      (items[o.playlist] ||= []).push(o.setVideoId);
      n++;
    }
    // never remove every copy in a group by accident
    for (const [gi, g] of groups.entries()) {
      const ticked = boxes().filter((b) => +b.dataset.g === gi && b.checked).length;
      if (ticked === g.items.length && !await askConfirm({ title: "Remove every copy?", text: `All copies of “${g.label}” are ticked, so none stays.`, ok: "Remove every copy", danger: true })) return;
    }
    if (!await askConfirm({ title: `Remove ${n} track entr${n === 1 ? "y" : "ies"} from ${Object.keys(items).length} playlist(s)?`, text: "Snapshots are saved first.", ok: "Remove", danger: true })) return;
    closeModal();
    await submit(jobRequest("/api/ops/remove", { items, label: `Remove ${n} duplicate(s)` }));
  });
}

function historyAction(op) {
  if (op.undoneBy) return `<span class="muted small">Undone</span>`;
  if (!op.undo) return `<span class="muted small" title="It took no snapshot, or its snapshot is no longer kept">—</span>`;
  return `<button class="btn small" data-undo="${op.id}">Undo</button>`;
}

// Operations and the snapshots no operation names (a failed edit takes one too), newest first.
// `onlyCurrent`: only what changed the open playlist; rating changes count for Liked Music.
const showHistory = guard(async (onlyCurrent) => {
  const pid = onlyCurrent && S.current ? S.current.id : null;
  const [ops, snaps] = await Promise.all([
    api("GET", "/api/history"),
    api("GET", "/api/snapshots" + (pid ? `?playlist=${encodeURIComponent(pid)}` : "")),
  ]);
  const shownOps = pid ? ops.filter((op) => op.playlists.includes(pid) || (pid === "LM" && op.undo?.type === "rate")) : ops;
  const rows = [
    ...shownOps.map((op) => ({ ts: op.ts, html: `
      <div class="hist${op.undoneBy ? " undone" : ""}"><span class="muted">${esc(fmtTime(op.ts))}</span><span>${esc(op.summary)}</span>${historyAction(op)}</div>` })),
    ...snaps.filter((s) => s.opId === null).map((s) => ({ ts: s.created_at, html: `
      <div class="hist"><span class="muted">${esc(fmtTime(s.created_at))}</span>
        <span>Snapshot${pid ? "" : ` of <b>${esc(s.title)}</b>`} <span class="muted">· ${esc(s.reason || "")} · ${s.n} tracks</span></span>
        <button class="btn small" data-restore="${s.id}" data-title="${esc(s.title)}" data-time="${esc(fmtTime(s.created_at))}">Restore</button></div>` })),
  ].sort((a, b) => b.ts - a.ts);
  openModal(`
    <div class="modal-head"><h2>History${pid ? ` — ${esc(S.current.title)}` : ""}</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      <p class="muted small" style="margin-top:0">Every change saves a snapshot of the playlists it touches first (last 40 per playlist). Undo puts them back as they were just before it, and is itself undoable.</p>
      ${rows.length ? rows.map((r) => r.html).join("") : `<div class="muted pad">Nothing yet — your changes appear here.</div>`}
    </div>
    <div class="modal-foot">${pid ? `<button class="btn ghost" id="hist-all">Show all playlists</button><span class="grow"></span>` : ""}<button class="btn" data-close>Close</button></div>`);
  if ($("#hist-all")) $("#hist-all").onclick = () => showHistory(false);
  $("#modal").addEventListener("click", guard(async (e) => {
    const undo = e.target.closest("[data-undo]");
    const restore = e.target.closest("[data-restore]");
    if (undo) {
      const op = ops.find((o) => o.id === Number(undo.dataset.undo));
      const text = op.undo.type === "rate"
        ? `The tracks go back to ${op.undo.rating === "LIKE" ? "liked" : "not liked"}.`
        : "Its playlists go back to how they were just before it, so later changes to them are rolled back too. Their current state is snapshotted first.";
      if (!await askConfirm({ title: `Undo: ${op.summary}?`, text, ok: "Undo" })) return;
      closeModal();
      await undoOp(op.id, op.undo.type === "rate");
    } else if (restore) {
      if (!await askConfirm({ title: `Restore “${restore.dataset.title}”?`, text: `It goes back to how it was at ${restore.dataset.time}. Its current state is snapshotted first.`, ok: "Restore" })) return;
      closeModal();
      await submit(jobRequest(`/api/snapshots/${restore.dataset.restore}/restore`));
    }
  }));
});
$("#btn-history").onclick = () => showHistory(false);

function setMenuOpen(open) {
  $("#app-menu").hidden = !open;
  $("#btn-menu").setAttribute("aria-expanded", String(open));
}
// `update` is /api/status's newer release ({version, command}) or null: a dot on the menu button and a menu line.
function showUpdate(update) {
  $("#btn-menu").classList.toggle("has-update", !!update);
  $("#app-menu-update").hidden = !update;
  if (!update) return;
  $("#update-version").textContent = `Music ReShelf ${update.version}`;
  $("#update-command").textContent = update.command;
}

// A toast once per newer release, so a dismissed one does not come back on every start.
function announceUpdate(update) {
  if (!update || localStorage.getItem("reshelf.updateShown") === update.version) return;
  localStorage.setItem("reshelf.updateShown", update.version);
  // Opened after the click has bubbled up, since a click outside the menu closes it.
  toast(`Music ReShelf ${update.version} is out`, false, { label: "How to update", run: () => setTimeout(openMenu) });
}

function openMenu() {
  $("#app-menu-version").textContent = `Music ReShelf ${window.RESHELF.version}`;
  setMenuOpen(true);
  // The daily check runs in the background, so a release found after the page loaded shows on the next open.
  api("GET", "/api/status").then((st) => showUpdate(st.update), () => {});
}
$("#btn-menu").onclick = () => ($("#app-menu").hidden ? openMenu() : setMenuOpen(false));
document.addEventListener("click", (e) => { if (!e.target.closest(".app-menu-wrap")) setMenuOpen(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#app-menu").hidden) setMenuOpen(false); });

// Stops the server, which cancels running changes first; the page then shows that the app has stopped.
async function quitApp() {
  setMenuOpen(false);
  if (jobsActive() && !await askConfirm({
    title: "Quit while a change is running?",
    text: "The running change stops after its current step. History keeps a snapshot of the playlist from before it.",
    ok: "Quit", danger: true,
  })) return;
  try {
    await api("POST", "/api/quit");
  } catch (e) {
    toast(e.message || String(e), true);
    return;
  }
  showStopped();
}

function showStopped() {
  clearTimeout(S.pollTimer);
  S.jobs.clear();
  $("#stopped").hidden = false;
}
$("#menu-quit").onclick = quitApp;
$("#menu-shortcut").onclick = guard(async () => {
  setMenuOpen(false);
  const { path } = await api("POST", "/api/shortcut");
  toast(`Added to your app menu: ${path}`);
});
$("#auth-quit").onclick = quitApp;
$("#pl-history").onclick = () => showHistory(true);

$("#btn-backup").onclick = guard(async () => {
  if (!await askConfirm({ title: "Export every playlist?", text: "Every playlist is read fresh from YouTube Music into a JSON file, which is also saved in the data folder.", ok: "Export" })) return;
  await submit(jobRequest("/api/backup"));
});

let findTimer = null;
let findRun = 0;  // each keystroke drops the replies still on their way
$("#find").addEventListener("input", (e) => {
  clearTimeout(findTimer);
  const run = ++findRun;
  const q = e.target.value.trim();
  if (q.length < 2) { $("#find-results").hidden = true; return; }
  findTimer = setTimeout(guard(async () => {
    const { songs, unloaded } = await api("GET", `/api/find?q=${encodeURIComponent(q)}`);
    if (run !== findRun) return;
    const box = $("#find-results");
    box.hidden = false;
    // one row per song; each playlist entry of it is a link that opens the playlist at that track
    box.innerHTML = (songs.length ? songs.map((s) => `
      <div class="find-song">
        <div>${esc(s.title)} <span class="muted">— ${esc(s.artists)}</span></div>
        <div class="find-places">${s.places.map((p) => `<button class="find-row link-btn" data-pl="${esc(p.playlist)}" data-key="${esc(p.setVideoId || "idx:" + p.pos)}">${esc(p.playlistTitle)} #${p.pos + 1}</button>`).join("")}</div>
      </div>`).join("") : `<div class="pad muted small">No match in loaded playlists.</div>`) +
      (unloaded ? `<div class="pad muted small">${unloaded} playlist${unloaded === 1 ? " is" : "s are"} not loaded yet, so not searched. “Duplicates” or “Backup” loads all of them.</div>` : "");
  }), 200);
});
$("#find-results").addEventListener("click", guard(async (e) => {
  const row = e.target.closest(".find-row");
  if (!row) return;
  $("#find-results").hidden = true;
  await openPlaylist(row.dataset.pl);
  S.sel.clear(); S.sel.add(row.dataset.key);
  S.filter = ""; $("#tr-filter").value = "";
  renderRows();
  finishRows();
  const tr = $(`#tbody tr[data-key="${CSS.escape(row.dataset.key)}"]`);
  if (tr) tr.scrollIntoView({ block: "center" });
}));
document.addEventListener("click", (e) => { if (!e.target.closest(".find")) $("#find-results").hidden = true; });

window.addEventListener("beforeunload", (e) => {
  if ([...S.jobs.values()].some((j) => ["queued", "running"].includes(j.status))) { e.preventDefault(); e.returnValue = ""; }
});

boot().catch((e) => toast(e.message, true));
