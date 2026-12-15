/* ytmo front-end: vanilla JS, no build step. */
"use strict";

const TOKEN = window.YTMO.token;
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const DRAG_MIME = "application/x-ytmo";

const S = {
  playlists: [],
  current: null,        // {id,title,owned,fetched_at,tracks:[...]}
  sel: new Set(),       // row keys
  lastClicked: null,    // row key for shift-range
  filter: "",
  plFilter: "",
  viewSort: null,       // {key, desc}
  searchKind: "songs",
  artist: null,         // discography shown in the panel: {browseId,name,thumb,releases:[...],fetched_at}
  jobs: new Map(),
  pollTimer: null,
  drag: null,           // payload of the current drag (dataTransfer is unreadable during dragover)
  pending: new Set(),   // row keys with an edit in flight
  status: null,
};

// ------------------------------------------------------------------ utils
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtDur = (s) => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60; return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`; };
const fmtLong = (s) => { const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? `${h} h ${m} min` : `${m} min`; };
const ago = (t) => { if (!t) return "never"; const d = Date.now() / 1000 - t; if (d < 60) return "just now"; if (d < 3600) return `${Math.round(d / 60)} min ago`; if (d < 86400) return `${Math.round(d / 3600)} h ago`; return new Date(t * 1000).toLocaleDateString(); };
const fmtTime = (t) => new Date(t * 1000).toLocaleString();
const fold = (s) => String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const img = (src, cls = "") => src ? `<img src="${esc(src)}" loading="lazy" alt="" class="${cls}" referrerpolicy="no-referrer">` : `<span class="noimg ${cls}"></span>`;
const typeBadge = (t) => t === "MUSIC_VIDEO_TYPE_OMV" ? `<span class="badge">video</span>` : t === "MUSIC_VIDEO_TYPE_UGC" ? `<span class="badge">upload</span>` : "";

async function api(method, url, body) {
  const r = await fetch(url, {
    method,
    headers: { "X-YTMO-Token": TOKEN, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await r.json(); } catch { data = {}; }
  if (!r.ok) {
    const msg = (data && (data.error || (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)))) || r.statusText;
    if (r.status === 401) showAuth(msg);
    throw new Error(msg);
  }
  return data;
}

function toast(msg, err = false) {
  const el = document.createElement("div");
  el.className = "toast" + (err ? " err" : "");
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), err ? 7000 : 3500);
}

const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message || String(e), true); } };

// ------------------------------------------------------------------ boot
async function boot() {
  $("#ver").textContent = "v" + window.YTMO.version;
  const st = await api("GET", "/api/status");
  S.status = st;
  $("#demo-badge").hidden = !st.demo;
  $("#auth-home").textContent = st.home;
  if (!st.authed) return showAuth(st.error);
  $("#account").textContent = st.account || "";
  $("#auth").hidden = true;
  await loadPlaylists(false);
  const last = localStorage.getItem("ytmo.last");
  if (last && S.playlists.some((p) => p.id === last)) openPlaylist(last);
  pollJobs(true);
}

function showAuth(err) {
  $("#auth").hidden = false;
  $("#auth-error").textContent = err && !/Not signed in/.test(err) ? err : "Sign in once by pasting your browser's request headers. Nothing leaves your computer except requests to YouTube Music.";
}

$("#auth-save").onclick = guard(async () => {
  const raw = $("#auth-headers").value.trim();
  if (!raw) return toast("Paste the request headers first", true);
  $("#auth-save").disabled = true;
  try {
    await api("POST", "/api/auth", { headers_raw: raw });
    $("#auth-headers").value = "";
    toast("Connected to YouTube Music");
    await boot();
  } finally { $("#auth-save").disabled = false; }
});

// ------------------------------------------------------------------ playlists sidebar
async function loadPlaylists(refresh) {
  S.playlists = await api("GET", "/api/playlists" + (refresh ? "?refresh=true" : ""));
  renderPlaylists();
}

function isEditable(p) { return p && p.owned !== false && p.id !== "LM" && p.id !== "SE"; }

function renderPlaylists() {
  const q = fold(S.plFilter);
  const items = S.playlists.filter((p) => !q || fold(p.title).includes(q));
  $("#pl-list").innerHTML = items.map((p) => `
    <li class="pl-item${S.current && S.current.id === p.id ? " active" : ""}" data-id="${esc(p.id)}" title="${esc(p.title)}">
      <span class="pl-name">${esc(p.title)}</span>
      ${p.owned === false || p.id === "LM" ? `<span class="ro" title="Read-only: you can copy from it, not edit it">RO</span>` : ""}
      <span class="pl-count">${p.count ?? ""}</span>
    </li>`).join("");
}

$("#pl-filter").oninput = (e) => { S.plFilter = e.target.value; renderPlaylists(); };
$("#pl-refresh").onclick = guard(async () => {
  await loadPlaylists(true);
  if (S.current) await openPlaylist(S.current.id, { refresh: true, keepSel: true });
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
    await submit(api("POST", "/api/ops/add", { target, videoIds: d.videoIds, position: { type: "end" }, label: d.label }));
  }
}));

// ------------------------------------------------------------------ playlist view
const CACHE_FRESH_SECONDS = 15;

async function openPlaylist(id, { refresh = false, keepSel = false } = {}) {
  const data = await api("GET", `/api/playlists/${encodeURIComponent(id)}` + (refresh ? "?refresh=true" : "")).catch((e) => { toast(e.message, true); return null; });
  if (!data) return;
  showPlaylist(data, keepSel);
  if (Date.now() / 1000 - (data.fetched_at || 0) > CACHE_FRESH_SECONDS) revalidatePlaylist();
}

const jobsActive = () => [...S.jobs.values()].some((j) => ["queued", "running"].includes(j.status));

// The cache only makes opening instant: this picks up changes made in YouTube Music itself.
async function revalidatePlaylist() {
  const shown = S.current;
  if (!shown || jobsActive()) return;
  const fresh = await api("GET", `/api/playlists/${encodeURIComponent(shown.id)}?refresh=true`).catch(() => null);
  // another playlist or an edit's result may have replaced the view while this was loading
  if (!fresh || S.current !== shown || jobsActive()) return;
  showPlaylist(fresh, true);
}

function showPlaylist(data, keepSel) {
  const id = data.id;
  const prevScroll = S.current && S.current.id === id ? $("#table-wrap").scrollTop : 0;
  const switched = !S.current || S.current.id !== id;
  S.current = data;
  if (switched) { S.filter = ""; $("#tr-filter").value = ""; S.viewSort = null; S.lastClicked = null; }
  if (!keepSel || switched) S.sel.clear();
  else { const keys = new Set(data.tracks.map(rowKeyOf)); for (const k of [...S.sel]) if (!keys.has(k)) S.sel.delete(k); }
  S.pending.clear();
  localStorage.setItem("ytmo.last", id);
  const p = S.playlists.find((x) => x.id === id);
  if (p) { p.count = data.tracks.length; p.owned = data.owned; }
  renderPlaylists();
  renderPlaylist();
  $("#table-wrap").scrollTop = switched ? 0 : prevScroll;
  updatePanelMarks();
}

function rowKeyOf(t, i) { return t.setVideoId || `idx:${i ?? S.current.tracks.indexOf(t)}`; }

function visibleRows() {
  const tr = S.current.tracks.map((t, i) => ({ t, i, key: t.setVideoId || `idx:${i}` }));
  const q = fold(S.filter).trim();
  let rows = q ? tr.filter(({ t }) => fold(`${t.title} ${t.artists} ${t.album}`).includes(q)) : tr;
  if (S.viewSort) {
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
    ` · loaded ${ago(pl.fetched_at)}` +
    (pl.owned ? "" : ` · <span class="ro-badge">read-only — you can copy from it</span>`);
  $("#pl-open").href = pl.id === "LM" ? "https://music.youtube.com/playlist?list=LM" : `https://music.youtube.com/playlist?list=${encodeURIComponent(pl.id)}`;
  $("#sort-select").disabled = !pl.owned;
  renderRows();
}

function renderRows() {
  const pl = S.current;
  const rows = visibleRows();
  const html = rows.map(({ t, i, key }) => `
    <tr class="row${S.sel.has(key) ? " sel" : ""}${t.available ? "" : " unavail"}${S.pending.has(key) ? " pending" : ""}" data-key="${esc(key)}" data-i="${i}" draggable="true">
      <td class="c-chk"><input type="checkbox" tabindex="-1" ${S.sel.has(key) ? "checked" : ""}></td>
      <td class="c-n">${i + 1}</td>
      <td class="c-title"><div class="t-cell">${img(t.thumb)}<span class="t-title" title="${esc(t.title)}">${esc(t.title)}${t.explicit ? `<span class="badge e">E</span>` : ""}${typeBadge(t.videoType)}</span></div></td>
      <td class="c-artist" title="${esc(t.artists)}">${esc(t.artists)}</td>
      <td class="c-album" title="${esc(t.album)}">${esc(t.album)}</td>
      <td class="c-dur">${t.duration ? fmtDur(t.duration) : ""}</td>
    </tr>`).join("");
  $("#tbody").innerHTML = html || `<tr><td colspan="6" class="muted pad">${S.filter ? "No tracks match the filter." : "This playlist is empty. Search on the right and drag songs here."}</td></tr>`;
  $$(".tracks th.sortable").forEach((th) => {
    const k = th.dataset.k;
    const on = S.viewSort && S.viewSort.key === k;
    th.innerHTML = th.textContent.replace(/[ ▲▼]+$/, "") + (on ? ` <span class="arrow">${S.viewSort.desc ? "▼" : "▲"}</span>` : "");
  });
  $("#viewsort").hidden = !S.viewSort;
  if (S.viewSort) {
    $("#viewsort-label").textContent = `Viewing sorted by ${S.viewSort.key}${S.viewSort.desc ? " ↓" : ""} — drag-reorder is off`;
    $("#viewsort-apply").hidden = !pl.owned || S.viewSort.key === "pos";
  }
  updateSelbar(rows);
}

function updateSelbar(rows = visibleRows()) {
  const n = S.sel.size;
  $("#selbar").hidden = n === 0;
  $("#sel-count").textContent = `${n} selected`;
  const owned = S.current && S.current.owned;
  for (const id of ["#sel-move", "#sel-remove", "#sel-top", "#sel-bottom"]) $(id).disabled = !owned;
  const vis = rows.length;
  const selVis = rows.filter((r) => S.sel.has(r.key)).length;
  $("#chk-all").checked = vis > 0 && selVis === vis;
  $("#chk-all").indeterminate = selVis > 0 && selVis < vis;
}

function syncSelClasses() {
  for (const tr of $$("#tbody tr.row")) {
    const on = S.sel.has(tr.dataset.key);
    tr.classList.toggle("sel", on);
    const cb = tr.querySelector("input");
    if (cb) cb.checked = on;
  }
  updateSelbar();
}

$("#tr-filter").oninput = (e) => { S.filter = e.target.value; renderRows(); };
$("#pl-reload").onclick = guard(async () => { await openPlaylist(S.current.id, { refresh: true, keepSel: true }); toast("Reloaded from YouTube Music"); });

$("#tracks thead").addEventListener("click", (e) => {
  const th = e.target.closest("th.sortable");
  if (!th) return;
  const k = th.dataset.k;
  if (k === "pos") S.viewSort = null;
  else if (S.viewSort && S.viewSort.key === k) S.viewSort = S.viewSort.desc ? null : { key: k, desc: true };
  else S.viewSort = { key: k, desc: false };
  renderRows();
});
$("#viewsort-clear").onclick = () => { S.viewSort = null; renderRows(); };
$("#viewsort-apply").onclick = guard(async () => {
  const { key, desc } = S.viewSort;
  const k = key === "duration" ? "duration" : key;
  if (!confirm(`Reorder “${S.current.title}” on YouTube Music by ${key}${desc ? " (descending)" : ""}?\nA snapshot is saved first.`)) return;
  await submit(api("POST", "/api/ops/sort", { playlist: S.current.id, key: k, descending: desc }));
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
  const isBox = e.target.matches("input[type=checkbox]");
  if (e.shiftKey && S.lastClicked) {
    const keys = visibleRows().map((r) => r.key);
    const a = keys.indexOf(S.lastClicked), b = keys.indexOf(key);
    if (a >= 0 && b >= 0) {
      if (!(e.ctrlKey || e.metaKey)) S.sel.clear();
      keys.slice(Math.min(a, b), Math.max(a, b) + 1).forEach((k) => S.sel.add(k));
    }
  } else if (isBox || e.ctrlKey || e.metaKey) {
    S.sel.has(key) ? S.sel.delete(key) : S.sel.add(key);
    S.lastClicked = key;
  } else {
    const only = S.sel.size === 1 && S.sel.has(key);
    S.sel.clear();
    if (!only) S.sel.add(key);
    S.lastClicked = key;
  }
  syncSelClasses();
});
$("#tbody").addEventListener("dblclick", (e) => {
  const tr = e.target.closest("tr.row");
  if (!tr) return;
  const t = S.current.tracks[+tr.dataset.i];
  window.open(`https://music.youtube.com/watch?v=${encodeURIComponent(t.videoId)}`, "_blank", "noopener");
});

function selectedEntries() {
  // in playlist order, regardless of view sort
  return S.current.tracks.map((t, i) => ({ t, i, key: t.setVideoId || `idx:${i}` })).filter((r) => S.sel.has(r.key));
}

document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, textarea, select") || !$("#modal-bg").hidden || !S.current) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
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
$("#sel-move").onclick = () => transferDialog("move");
$("#sel-copy").onclick = () => transferDialog("copy");
$("#sel-top").onclick = guard(() => reposition(selectedEntries().map((r) => r.key), { type: "top" }));
$("#sel-bottom").onclick = guard(() => reposition(selectedEntries().map((r) => r.key), { type: "end" }));

const removeSelected = guard(async () => {
  const items = selectedEntries();
  if (!items.length) return;
  const what = items.length === 1 ? `“${items[0].t.title}”` : `${items.length} tracks`;
  if (!confirm(`Remove ${what} from “${S.current.title}”?\nA snapshot is saved first, so this can be undone from Snapshots.`)) return;
  items.forEach((r) => S.pending.add(r.key));
  renderRows();
  await submit(api("POST", "/api/ops/remove", { items: { [S.current.id]: items.map((r) => r.t.setVideoId) }, label: `Remove ${what}` }));
  S.sel.clear();
});

$("#sort-select").onchange = guard(async (e) => {
  const v = e.target.value;
  e.target.value = "";
  if (!v) return;
  const [key, dir] = v.split("-");
  const labels = { artist: "artist", album: "album", title: "title", duration: "duration", year: "release year (albums, then EPs, then singles within a year)", reverse: "reversing the order", shuffle: "shuffling" };
  const n = S.current.tracks.length;
  if (!confirm(`Reorder “${S.current.title}” (${n} tracks) on YouTube Music by ${labels[key]}?\n\nEach moved track is one request (~0.4 s), so a full re-sort of ${n} tracks can take up to ~${Math.max(1, Math.round(n * 0.4 / 60))} min. Already-ordered stretches are left alone. A snapshot is saved first.`)) return;
  await submit(api("POST", "/api/ops/sort", { playlist: S.current.id, key, descending: dir === "desc" }));
});

// ------------------------------------------------------------------ transfers
async function transfer(mode, d, target, position, allowDuplicates = false) {
  if (mode === "move") {
    return submit(api("POST", "/api/ops/move", { source: d.source, setVideoIds: d.refs, target, position, allowDuplicates }));
  }
  return submit(api("POST", "/api/ops/copy", { source: d.source, refs: d.videoRefs, target, position, allowDuplicates }));
}

function selectionPayload() {
  const items = selectedEntries();
  return {
    kind: "entries",
    source: S.current.id,
    sourceEditable: S.current.owned,
    refs: items.map((r) => r.t.setVideoId).filter(Boolean),
    keys: items.map((r) => r.key),
    videoRefs: items.map((r) => "vid:" + r.t.videoId),
    count: items.length,
  };
}

async function reposition(keys, position) {
  if (!keys.length) return;
  // optimistic local reorder, confirmed by the reload when the job finishes
  const tr = S.current.tracks;
  const moving = tr.filter((t) => keys.includes(t.setVideoId));
  const rest = tr.filter((t) => !keys.includes(t.setVideoId));
  let idx = position.type === "top" ? 0 : rest.length;
  if (position.type === "before") { const j = rest.findIndex((t) => t.setVideoId === position.before); if (j >= 0) idx = j; }
  S.current.tracks = [...rest.slice(0, idx), ...moving, ...rest.slice(idx)];
  keys.forEach((k) => S.pending.add(k));
  renderRows();
  await submit(api("POST", "/api/ops/move", { source: S.current.id, setVideoIds: keys, target: S.current.id, position }));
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
  const draw = () => {
    const q = fold($("#tg-filter").value);
    $("#tg-list").innerHTML = targets.filter((p) => !q || fold(p.title).includes(q)).map((p) =>
      `<div class="pick${chosen === p.id ? " on" : ""}" data-id="${esc(p.id)}"><span>${esc(p.title)}</span><span class="pl-count">${p.count ?? ""}</span></div>`).join("") || `<div class="pad muted">No editable playlists match.</div>`;
  };
  draw();
  $("#tg-filter").oninput = draw;
  $("#tg-filter").focus();
  $("#tg-list").onclick = (e) => { const p = e.target.closest(".pick"); if (!p) return; chosen = p.dataset.id; $("#tg-go").disabled = false; draw(); };
  $("#tg-list").ondblclick = (e) => { if (e.target.closest(".pick")) $("#tg-go").click(); };
  $("#tg-new").onclick = () => newPlaylistDialog((id) => { closeModal(); transfer(mode, d, id, { type: "end" }); });
  $("#tg-go").onclick = guard(async () => {
    const position = { type: $("input[name=pos]:checked").value };
    const dupes = $("#tg-dupes").checked;
    closeModal();
    if (mode === "move") d.keys.forEach((k) => S.pending.add(k)), renderRows();
    await transfer(mode, d, chosen, position, dupes);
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
      if (onCreated) onCreated(id); else { closeModal(); openPlaylist(id); }
    } finally { const b = $("#np-go"); if (b) b.disabled = false; }
  });
}

// ------------------------------------------------------------------ drag & drop (tracks table)
function setDrag(e, payload) {
  S.drag = payload;
  document.body.classList.add("dragging");
  e.dataTransfer.effectAllowed = "copyMove";
  e.dataTransfer.setData(DRAG_MIME, "1");
  e.dataTransfer.setData("text/plain", payload.label || `${payload.count} track(s)`);
  const ghost = document.createElement("div");
  ghost.textContent = payload.kind === "entries" ? `${payload.count} track${payload.count > 1 ? "s" : ""}` : (payload.label || `${payload.videoIds.length} track(s)`);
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
  return submit(api("POST", "/api/ops/add", { target: S.current.id, videoIds: d.videoIds, position, label: d.label }));
}

// ------------------------------------------------------------------ add-music panel
$("#btn-panel").onclick = () => { $("#layout").classList.toggle("no-panel"); localStorage.setItem("ytmo.panel", $("#layout").classList.contains("no-panel") ? "0" : "1"); };
if (localStorage.getItem("ytmo.panel") === "0") $("#layout").classList.add("no-panel");

// ------------------------------------------------------------------ panel widths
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
  const saved = Number(localStorage.getItem(`ytmo.width.${name}`));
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
      localStorage.setItem(`ytmo.width.${name}`, String(pane.offsetWidth));
    };
    handle.addEventListener("pointermove", onMove);
    handle.addEventListener("pointerup", onEnd);
    handle.addEventListener("pointercancel", onEnd);
  });
  handle.addEventListener("dblclick", () => {
    $("#layout").style.removeProperty(PANEL_WIDTHS[name].cssVar);
    localStorage.removeItem(`ytmo.width.${name}`);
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
let searchResults = [];   // the last search's results, shown again when leaving an artist's discography

const runSearch = guard(async () => {
  const q = $("#search-q").value.trim();
  if (!q) return;
  S.artist = null;
  $("#results").innerHTML = `<div class="pad muted">Searching…</div>`;
  searchResults = await api("GET", `/api/search?q=${encodeURIComponent(q)}&kind=${S.searchKind}`);
  searchCache.clear();
  renderSearchResults();
});

// "album", "EP", "single", ... as a word inside a sentence
const releaseWord = (r) => r.albumType === "EP" ? "EP" : (r.albumType || "album").toLowerCase();

function albumItemHtml(key, r, sub) {
  const kind = releaseWord(r);
  return `
    <div class="r-item album" draggable="true" data-r="${esc(key)}" title="Click to show tracks · drag to add the whole ${kind}">
      ${img(r.thumb)}
      <div class="r-main"><div class="r-title">${esc(r.title)}</div><div class="r-sub">${esc(sub)}<span class="rel-status" data-status="${esc(key)}"></span></div></div>
      <button class="icon-btn" data-add="${esc(key)}" title="Add whole ${kind}">＋</button>
    </div><div class="r-album-tracks" id="alb-${esc(key)}" hidden></div>`;
}

// ------------------------------------------------------------------ in-playlist state of panel tracks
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
  searchResults.forEach((r, i) => searchCache.set(String(i), r));
  if (!searchResults.length) { $("#results").innerHTML = `<div class="pad muted">No results.</div>`; return; }
  $("#results").innerHTML = searchResults.map((r, i) => {
    if (r.type === "album") return albumItemHtml(String(i), r, [r.albumType, r.artists, r.year].filter(Boolean).join(" · "));
    if (r.type === "artist") return `
      <div class="r-item artist" data-artist="${i}" title="Show all releases">
        ${img(r.thumb)}
        <div class="r-main"><div class="r-title">${esc(r.name)}</div><div class="r-sub">Artist</div></div>
        <span class="r-chevron">›</span>
      </div>`;
    return `
    <div class="r-item" draggable="true" data-r="${i}">
      ${img(r.thumb)}
      <div class="r-main"><div class="r-title">${esc(r.title)}${typeBadge(r.videoType)}<span data-mark></span></div><div class="r-sub">${esc([r.artists, r.album].filter(Boolean).join(" · "))}${r.duration ? " · " + fmtDur(r.duration) : ""}</div></div>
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
      <div class="r-main"><div class="r-title">${esc(t.title)}<span data-mark></span></div><div class="r-sub">${esc(t.artists)}${t.duration ? " · " + fmtDur(t.duration) : ""}</div></div>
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

// ------------------------------------------------------------------ artist discography
const RELEASE_TYPES = [["all", "All"], ["Album", "Albums"], ["EP", "EPs"], ["Single", "Singles"]];
const RELEASE_TYPE_ORDER = { Album: 0, EP: 1, Single: 2 };
const ARTIST_MAX_AGE_SECONDS = 24 * 3600;
const discoPrefs = Object.assign({ type: "all", newestFirst: true, unfolded: false },
  JSON.parse(localStorage.getItem("ytmo.disco") || "{}"));
const saveDiscoPrefs = () => localStorage.setItem("ytmo.disco", JSON.stringify(discoPrefs));

const openArtist = guard(async (channelId, { refresh = false } = {}) => {
  if (!refresh) $("#results").innerHTML = `<div class="pad muted">Loading discography…</div>`;
  const artist = await api("GET", `/api/artists/${encodeURIComponent(channelId)}${refresh ? "?refresh=true" : ""}`);
  S.artist = artist;
  renderArtist();
  if (!refresh && Date.now() / 1000 - artist.fetched_at > ARTIST_MAX_AGE_SECONDS) openArtist(channelId, { refresh: true });
});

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
      <button class="icon-btn" data-disco="back" title="Back to search results">‹</button>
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
    (releases.length ? releases.map((r) => albumItemHtml(r.browseId, searchCache.get(r.browseId), [r.releaseType, r.year].filter(Boolean).join(" · "))).join("")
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
  let html;
  if (!S.current) html = `<span class="muted small">Open a playlist to see what it lacks</span>`;
  else if (loaded < releases.length) html = `<span class="muted small">Checking releases… ${loaded} of ${releases.length}</span>`;
  else {
    const n = allMissingTracks().length;
    html = n ? `<button class="btn small primary" data-disco="addmissing">＋ Add all missing (${n})</button><span class="muted small">to “${esc(S.current.title)}”</span>`
      : `<span class="ok-text small">✓ “${esc(S.current.title)}” has every song shown</span>`;
  }
  box.innerHTML = html;
}

function addTracksToCurrent(tracks, label) {
  if (!S.current || !S.current.owned) return toast("Open one of your own playlists first", true);
  if (!tracks.length) return toast("Nothing missing");
  return submit(api("POST", "/api/ops/add", { target: S.current.id, videoIds: tracks.map((t) => t.videoId), position: insertPosition(), label }));
}

$("#results").addEventListener("click", (e) => {
  const artistItem = e.target.closest("[data-artist]");
  if (artistItem) return openArtist(searchCache.get(artistItem.dataset.artist).browseId);
  const typeChip = e.target.closest("[data-type]");
  if (typeChip) { discoPrefs.type = typeChip.dataset.type; saveDiscoPrefs(); return renderArtist(); }
  const control = e.target.closest("[data-disco]");
  if (!control) return;
  const action = control.dataset.disco;
  if (action === "back") { S.artist = null; releaseLoadRun++; return renderSearchResults(); }
  if (action === "refresh") return openArtist(S.artist.browseId, { refresh: true });
  if (action === "addmissing") return guard(addTracksToCurrent)(allMissingTracks(), `missing songs of ${S.artist.name}`);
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
    let videoIds, label;
    if (addTrack) {
      const [ai, ti] = addTrack.dataset.addt.split(":");
      const t = (await albumTracks(ai))[+ti];
      videoIds = [t.videoId]; label = t.title;
    } else {
      const key = (add || addAll).dataset.add ?? addAll.dataset.addall;
      const r = searchCache.get(key);
      if (r.type === "album") { const tr = await albumTracks(key); videoIds = tr.map((t) => t.videoId); label = `${releaseWord(r)} “${r.title}”`; }
      else { videoIds = [r.videoId]; label = `“${r.title}”`; }
    }
    return submit(api("POST", "/api/ops/add", { target: S.current.id, videoIds, position: insertPosition(), label }));
  }
  const item = e.target.closest(".r-item.album");
  if (item) {
    const box = document.getElementById(`alb-${item.dataset.r}`);
    if (!box.hidden) { box.hidden = true; return; }
    await expandRelease(item.dataset.r);
  }
}));

$("#results").addEventListener("dragstart", (e) => {
  const el = e.target.closest(".r-item");
  if (!el) return;
  if (el.dataset.at) {
    const [ai, ti] = el.dataset.at.split(":");
    const t = searchCache.get(ai).tracks[+ti];
    return setDrag(e, { kind: "tracks", videoIds: [t.videoId], label: `“${t.title}”` });
  }
  const r = searchCache.get(el.dataset.r);
  if (r.type === "album") {
    if (!r.tracks) {
      // album tracks aren't loaded yet: fetch now, but dragging needs data synchronously
      e.preventDefault();
      albumTracks(el.dataset.r).then(() => toast("Album loaded — drag it again")).catch((x) => toast(x.message, true));
      return;
    }
    return setDrag(e, { kind: "tracks", videoIds: r.tracks.map((t) => t.videoId), label: `${releaseWord(r)} “${r.title}”` });
  }
  setDrag(e, { kind: "tracks", videoIds: [r.videoId], label: `“${r.title}”` });
});
// pre-load album tracks on hover so dragging an album works first time
$("#results").addEventListener("mouseover", (e) => {
  const el = e.target.closest(".r-item.album");
  if (el) { const r = searchCache.get(el.dataset.r); if (r && !r.tracks && !r._loading) { r._loading = true; albumTracks(el.dataset.r).catch(() => { r._loading = false; }); } }
});

// ------------------------------------------------------------------ jobs
async function submit(promise) {
  let job;
  try { job = await promise; } catch (e) { S.pending.clear(); if (S.current) renderRows(); throw e; }
  S.jobs.set(job.id, job);
  renderDock();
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
    }
    const active = [...S.jobs.values()].filter((j) => ["queued", "running"].includes(j.status));
    for (const j of active) {
      try {
        const n = await api("GET", `/api/jobs/${j.id}`);
        n._seenAt = j._seenAt || Date.now();
        S.jobs.set(j.id, n);
        if (!["queued", "running"].includes(n.status)) await onJobFinished(n);
      } catch { /* server restarting? keep polling */ }
    }
    renderDock();
    if ([...S.jobs.values()].some((j) => ["queued", "running"].includes(j.status))) S.pollTimer = setTimeout(tick, 600);
  };
  S.pollTimer = setTimeout(tick, initial ? 0 : 300);
}

async function onJobFinished(j) {
  if (j.status === "done") toast(j.message || `${j.title}: done`);
  else if (j.status === "failed") toast(`${j.title} failed: ${j.error}`, true);
  if (S.current && (j.touched || []).includes(S.current.id)) await openPlaylist(S.current.id, { keepSel: j.kind === "reposition" || j.kind === "sort" || j.kind === "add" });
  else if (S.pending.size) { S.pending.clear(); if (S.current) await openPlaylist(S.current.id, { keepSel: true }); }
  if ((j.touched || []).length) { try { await loadPlaylists(false); } catch {} }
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

// ------------------------------------------------------------------ modal helpers
function openModal(html, cls = "") {
  // fresh element each time so listeners from a previous dialog can't fire again
  const old = $("#modal");
  const m = old.cloneNode(false);
  m.className = "modal " + cls;
  m.innerHTML = html;
  old.replaceWith(m);
  $("#modal-bg").hidden = false;
}
function closeModal() { $("#modal-bg").hidden = true; $("#modal").innerHTML = ""; }
$("#modal-bg").addEventListener("click", (e) => { if (e.target.id === "modal-bg" || e.target.closest("[data-close]")) closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal-bg").hidden) closeModal(); });

// ------------------------------------------------------------------ duplicates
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
  $("#dp-all").onclick = () => $$("#dp-list input").forEach((x) => (x.checked = true));
  $("#dp-none").onclick = () => $$("#dp-list input").forEach((x) => (x.checked = false));
  $("#dp-go").onclick = guard(async () => {
    const playlists = $$("#dp-list input:checked").map((x) => x.value);
    if (!playlists.length) return toast("Pick at least one playlist", true);
    const body = { playlists, scope: $("input[name=scope]:checked").value, fuzzy: $("#dp-fuzzy").checked, refresh: $("#dp-refresh").checked };
    closeModal();
    await submit(api("POST", "/api/dupes/scan", body));
    toast("Scanning… results open when done");
  });
};

function showDupesResult(res) {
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
          <span class="muted small">${o.duration ? fmtDur(o.duration) : ""}${oi === g.keep ? " ✓" : ""}</span>
        </label>`).join("")}
    </div>`).join("") : `<div class="pad muted">No duplicates found in ${res.scanned} playlists (${res.tracks} tracks). 🎉</div>`;
  openModal(`
    <div class="modal-head"><h2>${groups.length} duplicate group${groups.length === 1 ? "" : "s"}</h2><span class="muted small">${res.scanned} playlists · ${res.tracks} tracks · ${within ? "inside each playlist" : "across playlists"}</span><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      ${groups.length ? `<div class="dg-filters">
        <span class="muted small">Ticked rows get removed. ✓ marks the suggested keeper (available, album version, earliest).</span>
        <button class="btn small ghost" id="dr-suggest">Tick all but keeper</button>
        <button class="btn small ghost" id="dr-exact">Only “same video” groups</button>
        <button class="btn small ghost" id="dr-none">Untick all</button>
      </div>` : ""}
      ${body}
    </div>
    <div class="modal-foot"><span class="grow muted small" id="dr-count"></span><button class="btn" data-close>Close</button>${groups.length ? `<button class="btn primary danger" id="dr-go">Remove ticked</button>` : ""}</div>`);
  if (!groups.length) return;
  const boxes = () => $$("#modal input[type=checkbox][data-g]");
  const count = () => { const n = boxes().filter((b) => b.checked).length; $("#dr-count").textContent = `${n} to remove`; $("#dr-go").disabled = !n; };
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
      if (ticked === g.items.length && !confirm(`All copies of “${g.label}” are ticked — remove every copy?`)) return;
    }
    if (!confirm(`Remove ${n} track entr${n === 1 ? "y" : "ies"} from ${Object.keys(items).length} playlist(s)? Snapshots are saved first.`)) return;
    closeModal();
    await submit(api("POST", "/api/ops/remove", { items, label: `Remove ${n} duplicate(s)` }));
  });
}

// ------------------------------------------------------------------ snapshots / history / backup
const showSnapshots = guard(async (onlyCurrent) => {
  const pid = onlyCurrent && S.current ? S.current.id : null;
  const snaps = await api("GET", "/api/snapshots" + (pid ? `?playlist=${encodeURIComponent(pid)}` : ""));
  openModal(`
    <div class="modal-head"><h2>Snapshots${pid ? ` — ${esc(S.current.title)}` : ""}</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">
      <p class="muted small" style="margin-top:0">A snapshot of the playlist is saved before every change (last 40 per playlist). Restoring puts tracks, and their order, back exactly as they were; the current state is snapshotted first, so restoring is itself undoable.</p>
      ${snaps.length ? snaps.map((s) => `
        <div class="snap"><span>${esc(fmtTime(s.created_at))}</span><span title="${esc(s.title)}">${pid ? "" : `<b>${esc(s.title)}</b> · `}<span class="muted">${esc(s.reason || "")}</span></span><span class="muted">${s.n} tracks</span>
        <button class="btn small" data-restore="${s.id}" data-title="${esc(s.title)}" data-time="${esc(fmtTime(s.created_at))}">Restore</button></div>`).join("") : `<div class="muted pad">No snapshots yet — they appear after your first change.</div>`}
    </div>
    <div class="modal-foot">${pid ? `<button class="btn ghost" id="snap-all">Show all playlists</button><span class="grow"></span>` : ""}<button class="btn" data-close>Close</button></div>`);
  if ($("#snap-all")) $("#snap-all").onclick = () => showSnapshots(false);
  $("#modal").addEventListener("click", guard(async (e) => {
    const b = e.target.closest("[data-restore]");
    if (!b) return;
    if (!confirm(`Restore “${b.dataset.title}” to how it was at ${b.dataset.time}?`)) return;
    closeModal();
    await submit(api("POST", `/api/snapshots/${b.dataset.restore}/restore`));
  }));
});
$("#btn-snaps").onclick = () => showSnapshots(false);
$("#pl-snaps").onclick = () => showSnapshots(true);

$("#btn-history").onclick = guard(async () => {
  const h = await api("GET", "/api/history");
  openModal(`
    <div class="modal-head"><h2>History</h2><button class="icon-btn" data-close>✕</button></div>
    <div class="modal-body">${h.length ? h.map((x) => `<div class="hist"><span class="muted">${esc(fmtTime(x.ts))}</span><span>${esc(x.summary)}</span></div>`).join("") : `<div class="muted pad">Nothing yet.</div>`}</div>
    <div class="modal-foot"><button class="btn" data-close>Close</button></div>`);
});

$("#btn-backup").onclick = guard(async () => {
  if (!confirm("Export every playlist (fresh from YouTube Music) to a JSON file? It's also saved in the data folder.")) return;
  await submit(api("POST", "/api/backup"));
});

// ------------------------------------------------------------------ find in library (cache)
let findTimer = null;
$("#find").addEventListener("input", (e) => {
  clearTimeout(findTimer);
  const q = e.target.value.trim();
  if (q.length < 2) { $("#find-results").hidden = true; return; }
  findTimer = setTimeout(guard(async () => {
    const res = await api("GET", `/api/find?q=${encodeURIComponent(q)}`);
    const box = $("#find-results");
    box.hidden = false;
    box.innerHTML = (res.length ? res.slice(0, 80).map((r) => `
      <div class="find-row" data-pl="${esc(r.playlist)}" data-key="${esc(r.setVideoId || "idx:" + r.pos)}">
        <div>${esc(r.title)} <span class="muted">— ${esc(r.artists)}</span></div>
        <div class="pl">${esc(r.playlistTitle)} · #${r.pos + 1}</div>
      </div>`).join("") : `<div class="pad muted small">No match in loaded playlists.</div>`) +
      `<div class="pad muted small">Searches playlists loaded so far. “Duplicates” or “Backup” loads all of them.</div>`;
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
  const tr = $(`#tbody tr[data-key="${CSS.escape(row.dataset.key)}"]`);
  if (tr) tr.scrollIntoView({ block: "center" });
}));
document.addEventListener("click", (e) => { if (!e.target.closest(".find")) $("#find-results").hidden = true; });

window.addEventListener("beforeunload", (e) => {
  if ([...S.jobs.values()].some((j) => ["queued", "running"].includes(j.status))) { e.preventDefault(); e.returnValue = ""; }
});

boot().catch((e) => toast(e.message, true));
