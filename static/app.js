"use strict";

/* Storage Tracker client. Talks only to the local server that served it.
   Every name from the file system is rendered with textContent, never as HTML. */

const $ = (sel, root = document) => root.querySelector(sel);

const state = {
  folders: [],
  suggestions: [],
  home: "",
  platform: "",
  selected: null,       // tracked folder path
  jobs: new Map(),      // path -> latest job summary (this session)
  polls: new Map(),     // path -> timeout id
  crumbs: [],           // drill path below the scan root
  view: null,           // children payload for the current crumb (null = scan root)
  drillToken: 0,
  tab: "contents",
  confirmRemove: false,
  focusKey: null,       // restore focus to [data-fk=...] after a re-render
  pendingZoom: null,    // tile rect to zoom from on the next map render
  mode: "folder",       // folder | overview | section | edit
  folderView: "kinds",    // map | kinds, for a scanned folder
  openKind: null,       // expanded row in the "By kind" view
  kinds: [],            // category list from the server (labels, descriptions)
  sections: [],
  removedSections: [],
  measure: null,        // latest section measuring job (this session)
  measurePoll: 0,
  sectionId: null,      // open section
  editor: null,         // { id, name, items: Map, browse, loading, error }
};

/* ---------------------------------------------------------------- formatting */

// Decimal units, as Finder and About This Mac use.
function fmtBytes(n) {
  if (n == null || isNaN(n)) return "–";
  const units = ["bytes", "KB", "MB", "GB", "TB", "PB"];
  let i = 0, v = n;
  while (v >= 1000 && i < units.length - 1) { v /= 1000; i++; }
  if (i === 0) return `${v} ${v === 1 ? "byte" : "bytes"}`;
  const d = v >= 100 ? 0 : v >= 10 ? 1 : 2;
  return `${v.toFixed(d)} ${units[i]}`;
}
const fmtInt = (n) => (n ?? 0).toLocaleString("en-US");
const plural = (n, one, many = one + "s") => `${fmtInt(n)} ${n === 1 ? one : many}`;
function fmtShare(part, whole) {
  if (!whole) return "";
  const p = (part / whole) * 100;
  if (p < 0.1) return "<0.1%";
  return p < 10 ? `${p.toFixed(1)}%` : `${Math.round(p)}%`;
}
function fmtAgo(t) {
  const s = Date.now() / 1000 - t;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  const d = Math.round(s / 86400);
  return d === 1 ? "yesterday" : `${d} days ago`;
}
function fmtDate(t) {
  return new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
function delta(a, b) {
  const d = b - a;
  if (Math.abs(d) < 1e6) return { text: "no change", cls: "" };
  return d > 0 ? { text: `${fmtBytes(d)} more`, cls: "up" } : { text: `${fmtBytes(-d)} less`, cls: "down" };
}
function shortPath(p) {
  const h = state.home;
  if (h && (p === h || p.startsWith(h + "/") || p.startsWith(h + "\\"))) return "~" + p.slice(h.length);
  return p;
}

/* ---------------------------------------------------------------- DOM helper */

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") {                                       // CSSOM, allowed by the CSP
      for (const [p, val] of Object.entries(v)) {
        if (p.startsWith("--")) el.style.setProperty(p, val); else el.style[p] = val;
      }
    }
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
// append() with the same rules.
function add(el, ...kids) {
  el.append(...kids.flat(Infinity).filter((k) => k != null && k !== false));
}

// replaceChildren() that accepts nested arrays and skips null/false, like h() does.
function put(el, ...kids) {
  el.replaceChildren(...kids.flat(Infinity).filter((k) => k != null && k !== false));
}

const svgEl = (tag, attrs = {}) => {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  return el;
};

function announce(msg) {
  const s = $("#status");
  s.textContent = "";
  requestAnimationFrame(() => { s.textContent = msg; });
}

/* ---------------------------------------------------------------- API */

class ApiError extends Error {
  constructor(code, message, status) { super(message); this.code = code; this.status = status; }
}

async function api(path, { method = "GET", body } = {}) {
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json", "X-Storage-Tracker": "1" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
      cache: "no-store",
    });
  } catch {
    showBanner("Can't reach the Storage Tracker server. Check that it's still running in Terminal.", "offline");
    throw new ApiError("offline", "The server isn't reachable.", 0);
  }
  if ($("#banner").dataset.kind === "offline") hideBanner();
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    const e = data && data.error;
    throw new ApiError(e?.code || `http_${res.status}`, e?.message || `Request failed (${res.status}).`, res.status);
  }
  return data;
}

function showBanner(msg, kind = "error") { const b = $("#banner"); b.textContent = msg; b.dataset.kind = kind; b.hidden = false; }
function hideBanner() { const b = $("#banner"); b.hidden = true; b.dataset.kind = ""; }

/* ---------------------------------------------------------------- disk */

async function loadDisk() {
  const box = $("#disk");
  try {
    renderDisk(await api("/api/disk"));
  } catch (e) {
    put(box, h("h2", { id: "disk-title", class: "side-h" }, "This computer"),
      h("p", { class: "field-error" }, `Couldn't read disk totals. ${e.message}`),
      h("button", { type: "button", class: "textbtn", onclick: loadDisk }, "Try again"));
  } finally {
    box.setAttribute("aria-busy", "false");
  }
}

function renderDisk({ primary, others, demo }) {
  const pct = primary.usedPercent;
  const tight = pct >= 90;
  // Used space as an arc around a small platter, filled clockwise from the top.
  const C = 2 * Math.PI * 40, used = (Math.min(pct, 100) / 100) * C;
  const ring = svgEl("svg", { viewBox: "0 0 100 100", class: `gauge${tight ? " tight" : ""}`, "aria-hidden": "true" });
  ring.append(svgEl("circle", { cx: "50", cy: "50", r: "40", class: "gauge-track" }),
    svgEl("circle", { cx: "50", cy: "50", r: "40", class: "gauge-used", "stroke-dasharray": `${used.toFixed(1)} ${C.toFixed(1)}`, transform: "rotate(-90 50 50)" }),
    svgEl("circle", { cx: "50", cy: "50", r: "9", class: "gauge-hub" }));
  const usage = h("div", { class: "usage", role: "meter", "aria-valuemin": "0", "aria-valuemax": "100",
    "aria-valuenow": String(Math.round(pct)), "aria-label": `Disk used: ${Math.round(pct)}%` }, ring,
    h("span", { class: "usage-pct", "aria-hidden": "true" }, `${Math.round(pct)}%`, h("small", {}, "used")));
  put($("#disk"),
    h("h2", { id: "disk-title", class: "side-h" }, primary.label),
    h("p", { class: "disk-amount" }, h("span", { class: "num" }, Motion.slot(fmtBytes(primary.available), "disk")), h("span", { class: "disk-unit" }, "available")),
    usage,
    h("div", { class: "disk-read" },
      h("p", { class: "disk-of" }, `${fmtBytes(primary.used)} of ${fmtBytes(primary.total)} used (${Math.round(pct)}%)`),
      tight ? h("p", { class: "disk-warn" }, "Under 10% free. Your computer needs room for updates and temporary files.") : null),
    h("p", { class: "disk-note" }, demo
      ? "Demo figures, not this computer’s disk."
      : "Available space can differ from your file manager’s estimate."),
    others.length ? h("ul", { class: "vols", "aria-label": "Other volumes" }, others.map((v) =>
      h("li", {}, h("span", {}, v.label), h("span", {}, v.error ? "unreadable" : `${fmtBytes(v.available)} free`)))) : null,
  );
}

/* ---------------------------------------------------------------- folders */

// The online demo scans made-up files on the server. Say so plainly, once, at the top.
function showDemoNote(isHosted) {
  const note = $("#demo-note");
  if (!note || !isHosted || !note.hidden) return;
  put(note, h("strong", {}, "Live demo. "),
    "Everything here is made-up demo files on a web server, not your computer. To see what fills your own laptop, ",
    h("a", { href: "https://github.com/salmanfariz-26/storage-tracker#readme" }, "download Storage Tracker"),
    " and run it on your machine: it stays on your computer and never uploads anything.");
  note.hidden = false;
}

async function loadFolders() {
  try {
    const data = await api("/api/folders");
    state.folders = data.folders;
    state.suggestions = data.suggestions;
    state.home = data.home;
    state.platform = data.platform || "";
    state.hosted = !!data.hosted;
    showDemoNote(state.hosted);
    renderFolders();
    // The online demo opens on its demo folder, already scanned, so there is something to see.
    if (state.hosted && !state.demoOpened && !state.selected) {
      const demo = state.folders.find((f) => f.path === state.home);
      if (demo) { state.demoOpened = true; selectFolder(demo.path); startScan(demo.path); }
    }
  } catch (e) {
    put($("#folders"), h("li", {}, h("p", { class: "field-error" }, `Couldn't load folders. ${e.message}`),
      h("button", { type: "button", class: "textbtn", onclick: loadFolders }, "Try again")));
  }
}

const lastOf = (f) => (f?.history?.length ? f.history[f.history.length - 1] : null);

function renderFolders() {
  put($("#suggest-list"), ...state.suggestions.map((s) => h("option", { value: s.display })));
  const list = $("#folders");
  if (!state.folders.length) {
    put(list, h("li", {}, h("p", { class: "folder-empty" }, "None yet. Add one below.")));
    return;
  }
  put(list, ...state.folders.map((f) => {
    const hist = f.history || [];
    const last = lastOf(f), prev = hist[hist.length - 2];
    const job = state.jobs.get(f.path);
    let sub;
    if (job?.status === "running") sub = "Scanning now";
    else if (last) {
      const d = prev ? delta(prev.size, last.size) : null;
      sub = [fmtAgo(last.t), d ? [", ", h("span", { class: d.cls }, d.text)] : null];
    } else sub = "Not scanned yet";
    return h("li", {}, h("button", {
      type: "button", class: "folder", "data-fk": `folder:${f.path}`, title: f.path,
      "aria-current": f.path === state.selected ? "true" : "false",
      onclick: () => selectFolder(f.path),
    }, h("span", { class: "f-path" }, h("bdi", {}, shortPath(f.path))),
       h("span", { class: "f-size" }, last ? fmtBytes(last.size) : ""),
       h("span", { class: "f-sub" }, sub)));
  }));
  railMark();
}

async function addFolder(raw) {
  const input = $("#add-path"), err = $("#add-error"), btn = $("#add-form button");
  const value = (raw ?? input.value).trim();
  err.hidden = true; input.removeAttribute("aria-invalid");
  if (!value) {
    err.textContent = "Type a folder path first, like ~/Developer.";
    err.hidden = false; input.setAttribute("aria-invalid", "true"); input.focus();
    return;
  }
  btn.disabled = true;
  try {
    const res = await api("/api/folders", { method: "POST", body: { path: value } });
    input.value = "";
    if (res.mappedFrom === "/") announce('"/" will be scanned as the Data volume. See the note above the map.');
    await loadFolders();
    selectFolder(res.path, { scan: true });
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false; input.setAttribute("aria-invalid", "true"); input.focus();
  } finally {
    btn.disabled = false;
  }
}

/* ---------------------------------------------------------------- selection, scans, drilling */

function selectFolder(path, { scan = false } = {}) {
  state.mode = "folder";
  state.sectionId = null;
  state.openKind = null;
  state.folderView = "kinds";
  state.selected = path;
  renderSectionList();
  state.crumbs = []; state.view = null; state.drillToken++;
  state.confirmRemove = false; state.tab = "contents";
  renderFolders();
  const job = state.jobs.get(path);
  if (scan) startScan(path);
  else render();
  if (window.matchMedia("(max-width: 960px)").matches) $("#main").focus({ preventScroll: false });
}

async function startScan(path) {
  let job;
  try {
    job = await api("/api/scans", { method: "POST", body: { path } });
  } catch (e) {
    state.jobs.set(path, { status: "error", path, error: { code: e.code, message: e.message } });
    if (state.selected === path) render();
    return;
  }
  state.jobs.set(path, job);
  if (state.selected === path) { state.crumbs = []; state.view = null; state.drillToken++; }
  announce(`Scanning ${shortPath(path)}.`);
  renderFolders();
  if (state.selected === path) render();
  poll(path, job.id);
}

function poll(path, id) {
  clearTimeout(state.polls.get(path));
  state.polls.set(path, setTimeout(async () => {
    let job;
    try { job = await api(`/api/scans/${id}`); }
    catch (e) {
      if (state.jobs.get(path)?.id !== id) return;
      if (e.code === "offline") { poll(path, id); return; }
      state.jobs.set(path, { status: "error", path, id, error: { code: e.code, message: e.message } });
      if (state.selected === path) render();
      renderFolders();
      return;
    }
    if (state.jobs.get(path)?.id !== id) return;   // superseded by a newer scan of this folder
    state.jobs.set(path, job);
    if (job.status === "running") {
      if (state.selected === path) updateProgress(job);
      poll(path, id);
      return;
    }
    state.polls.delete(path);
    if (job.status === "done") {
      state.receipt = { path, id, t: Date.now() / 1000, printed: false };
      await loadFolders();
      announce(`Finished scanning ${shortPath(path)}: ${fmtBytes(job.result.size)}.`);
    } else if (job.status === "cancelled") announce("Scan cancelled.");
    else announce(`Scan failed: ${job.error?.message || "unknown error"}`);
    renderFolders();
    if (state.selected === path) render();
  }, 450));
}

async function cancelScan(job) {
  try { await api(`/api/scans/${job.id}/cancel`, { method: "POST", body: {} }); }
  catch (e) { showBanner(e.message); }
}

async function removeFolder(path) {
  try {
    await api("/api/folders/remove", { method: "POST", body: { path } });
    clearTimeout(state.polls.get(path));
    state.polls.delete(path);
    state.jobs.delete(path);
    state.selected = null;
    await loadFolders();
    announce(`Stopped tracking ${shortPath(path)}. Its files and scan history are untouched.`);
    render();
    $("#add-path").focus();
  } catch (e) { showBanner(e.message); }
}

async function drill(parts, fromRect = null) {
  const path = state.selected;
  const job = state.jobs.get(path);
  if (!job || job.status !== "done") return;
  const token = ++state.drillToken;
  const rel = parts.join("/");
  try {
    const view = parts.length ? await api(`/api/scans/${job.id}/children?rel=${encodeURIComponent(rel)}`) : null;
    // Ignore the answer if the person moved on meanwhile (other folder, rescan, newer drill).
    if (token !== state.drillToken || state.selected !== path || state.jobs.get(path)?.id !== job.id) return;
    state.crumbs = parts;
    state.view = view;
    state.pendingZoom = fromRect;
    state.focusKey = "crumb-current";
    render();
  } catch (e) {
    if (token !== state.drillToken) return;
    if (e.code === "no_such_scan") {
      state.jobs.delete(path);
      render();
      announce("That scan is no longer in memory. Scan again to explore it.");
      return;
    }
    showBanner(`Couldn't open that folder. ${e.message}`);
  }
}

/* ---------------------------------------------------------------- platter */

// The folder map is drawn as a disk platter: the open folder is the spindle, its
// folders are sectors on the first track, their folders on the second. Angle = size.
// Geometry lives in a 200 x 200 box centred on 0,0; the browser scales it.
const P = { hole: 30, r1: 63, r2: 97, gap: 0.9 };

function polar(r, a) { return [r * Math.sin(a), -r * Math.cos(a)]; }
function sectorPath(r0, r1, a0, a1) {
  const full = a1 - a0 >= Math.PI * 2 - 1e-6;
  if (full) a1 = a0 + Math.PI * 2 - 1e-4;
  const large = a1 - a0 > Math.PI ? 1 : 0;
  const [x0, y0] = polar(r1, a0), [x1, y1] = polar(r1, a1), [x2, y2] = polar(r0, a1), [x3, y3] = polar(r0, a0);
  const f = (n) => n.toFixed(2);
  return `M${f(x0)} ${f(y0)}A${r1} ${r1} 0 ${large} 1 ${f(x1)} ${f(y1)}L${f(x2)} ${f(y2)}A${r0} ${r0} 0 ${large} 0 ${f(x3)} ${f(y3)}Z`;
}

function describe(name, size, total, extra) {
  return { name, size, share: fmtShare(size, total), extra };
}

function setInspect(info) {
  const box = $("#inspect-text");
  const hub = $("#hub");
  if (hub) {
    const def = hub._default;
    const show = info || def;
    if (show) put(hub, h("span", { class: "hub-name" }, h("bdi", {}, show.name)),
      h("span", { class: "hub-size num" }, fmtBytes(show.size)),
      info ? h("span", { class: "hub-share" }, `${info.share} of this folder`) : h("span", { class: "hub-share" }, show.sub || ""));
  }
  if (!box) return;
  if (!info) {
    put(box, "Point at a sector to read it here. Select one to open that folder.");
    return;
  }
  put(box, h("strong", {}, h("bdi", {}, info.name)), `  ${fmtBytes(info.size)}, ${info.share} of this folder. `,
    info.extra ? h("span", { class: "dim" }, info.extra) : null);
}

function rbNote(item, parentRb) {
  if (item.rebuildable) return `Rebuildable: ${item.rebuildable}.`;
  if (item.inRebuildable || parentRb) return "Inside rebuildable output.";
  return null;
}

// Builds the platter. `items` are track-1 sectors: { name, size, cls, label, info,
// open(centre), focusable, aria, parts: [track-2 sectors] }. `px` is the drawn size.
function platterSvg(items, total, px, { hubText = true } = {}) {
  const svg = svgEl("svg", { viewBox: "-100 -100 200 200", class: "platter-svg" });
  if (!hubText) svg.setAttribute("aria-hidden", "true");
  const defs = svgEl("defs");
  const pat = svgEl("pattern", { id: `hatch-${platterSvg.n = (platterSvg.n || 0) + 1}`, width: "4", height: "4", patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
  pat.append(svgEl("rect", { width: "4", height: "4", class: "hatch-bg" }), svgEl("rect", { width: "1.3", height: "4", class: "hatch-line" }));
  defs.append(pat);
  svg.append(defs);
  const hatch = `url(#${pat.id})`;
  const k = px / 200;                       // screen px per unit
  const disc = svgEl("g", { class: "disc-g" });
  disc.append(svgEl("circle", { r: String(P.r2 + 1.5), class: "rim" }));
  const hasOuter = items.some((c) => c.parts?.length);
  const r1 = hasOuter ? P.r1 : P.r2;
  let a = 0;
  const TAU = Math.PI * 2;
  for (const c of items) {
    const span = total ? (c.size / total) * TAU : 0;
    const a0 = a, a1 = a + span;
    a = a1;
    if (span < 0.004) continue;
    const g = svgEl("g", { class: `sec t1 ${c.cls || ""}`.trim() });
    const path = svgEl("path", { d: sectorPath(P.hole, r1, a0, a1) });
    if (/\brb\b/.test(c.cls || "")) path.style.setProperty("fill", hatch);
    g.append(path);
    labelSector(g, c.label ?? c.name, c.sub, P.hole, r1, a0, a1, k, true);
    if (c.focusable) {
      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", c.aria);
      g.dataset.fk = `tile:${c.name}`;
    }
    const mid = (a0 + a1) / 2, cr = (P.hole + r1) / 2;
    const centre = { x: polar(cr, mid)[0] * k, y: polar(cr, mid)[1] * k, mid };
    if (c.info) {
      g.addEventListener("mouseenter", () => setInspect(c.info));
      g.addEventListener("focus", () => setInspect(c.info));
    }
    if (c.open) {
      g.classList.add("clickable");
      g.addEventListener("click", () => c.open(centre));
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); c.open(centre); } });
    }
    disc.append(g);
    // second track: the folders inside this one, across the same angle
    let b = a0;
    for (const p of c.parts || []) {
      const ps = c.size ? (p.size / c.size) * span : 0;
      const b0 = b, b1 = b + ps;
      b = b1;
      if (ps < 0.004) continue;
      const g2 = svgEl("g", { class: `sec t2 ${p.cls || ""}`.trim(), "aria-hidden": "true" });
      const p2 = svgEl("path", { d: sectorPath(P.r1 + P.gap, P.r2, b0, b1) });
      if (/\brb\b/.test(p.cls || "")) p2.style.setProperty("fill", hatch);
      g2.append(p2);
      labelSector(g2, p.label ?? p.name, null, P.r1 + P.gap, P.r2, b0, b1, k, false);
      const m2 = (b0 + b1) / 2, c2 = (P.r1 + P.r2) / 2;
      const centre2 = { x: polar(c2, m2)[0] * k, y: polar(c2, m2)[1] * k, mid: m2 };
      if (p.info) g2.addEventListener("mouseenter", () => setInspect(p.info));
      if (p.open) { g2.classList.add("clickable"); g2.addEventListener("click", () => p.open(centre2)); }
      disc.append(g2);
    }
  }
  disc.append(svgEl("circle", { r: String(P.hole - 1), class: "spindle" }));
  svg.append(disc);
  return svg;
}

// A name (and size) set horizontally in the sector, only where it fits. Horizontal
// text runs along the track at the top and bottom, but across it at the sides, so the
// room it has depends on where the sector sits.
function labelSector(g, name, sub, r0, r1, a0, a1, k, big) {
  if (!name) return;
  const rm = (r0 + r1) / 2, mid = (a0 + a1) / 2;
  const arcPx = rm * (a1 - a0) * k;
  const depthPx = (r1 - r0) * k;
  const room = Math.min(arcPx, depthPx / Math.max(Math.abs(Math.sin(mid)), 0.3)) - 10;
  const cw = big ? 7.4 : 6.8;               // average character width at this size
  const fs = (big ? 12.5 : 11.5) / k;       // keep text at a fixed screen size
  const max = Math.floor(room / cw);
  if (max < 4 || depthPx < 20 || arcPx < 26) return;
  const [x, y] = polar(rm, mid);
  const two = sub && depthPx > 44 && arcPx > 54 && room / cw >= Math.min(sub.length, 8);
  const t = svgEl("text", { x: x.toFixed(2), y: y.toFixed(2), "font-size": fs.toFixed(2), "stroke-width": (3 / k).toFixed(2), "text-anchor": "middle" });
  const n = svgEl("tspan", { x: x.toFixed(2), dy: two ? "-0.15em" : "0.35em", class: "sn" });
  n.textContent = name.length > max ? `${name.slice(0, max - 1)}…` : name;
  t.append(n);
  if (two) {
    const sz = svgEl("tspan", { x: x.toFixed(2), dy: "1.25em", class: "ss" });
    sz.textContent = sub;
    t.append(sz);
  }
  g.append(t);
}

function drawMap(container, here, viewRb, build = false) {
  const S = Math.min(container.clientWidth, container.clientHeight || container.clientWidth);
  const items = here.children.filter((c) => c.size > 0);
  if (!items.length) {
    put(container, h("div", { class: "map-empty" }, here.size
      ? "Every folder here is empty, so there is nothing to draw. Its files are listed under Contents."
      : "Nothing is stored in this folder: it has no files and no folders inside."));
    return;
  }
  const total = here.size;
  const sectors = items.map((c) => {
    const rb = Boolean(c.rebuildable || c.inRebuildable || viewRb);
    if (c.loose) return { name: "Files here", size: c.size, cls: "muted", info: describe(`Files directly in this folder (${fmtInt(c.files)})`, c.size, total) };
    const drillable = c.hasChildren;
    const notes = [rbNote(c, viewRb), c.denied ? "Partly unreadable." : null,
                   `${plural(c.files, "file")}, ${plural(c.dirs, "folder")}.`].filter(Boolean).join(" ");
    const info = describe(c.name, c.size, total, notes);
    const nested = (c.children || []).filter((g) => g.size > 0).map((g) => {
      const grb = rb || g.rebuildable || g.inRebuildable;
      const gi = describe(`${c.name}/${g.name}`, g.size, total, [rbNote(g, rb), g.denied ? "Partly unreadable." : null].filter(Boolean).join(" ") || null);
      return { name: g.name, size: g.size, cls: `${grb ? "rb" : ""}${g.denied ? " denied" : ""}`, info: gi,
               open: drillable ? (ctr) => drill(g.hasChildren ? [...state.crumbs, c.name, g.name] : [...state.crumbs, c.name], ctr) : null };
    });
    if (c.otherSize > 0) nested.push({ name: plural(c.otherCount, "smaller folder"), label: "", size: c.otherSize, cls: "muted",
      info: describe(`${c.name}: ${plural(c.otherCount, "smaller folder")}`, c.otherSize, total) });
    if (c.looseSize > 0) nested.push({ name: "Files here", label: "", size: c.looseSize, cls: "muted",
      info: describe(`${c.name}: files directly inside`, c.looseSize, total) });
    return {
      name: c.name, size: c.size, sub: fmtBytes(c.size), info, parts: nested,
      cls: `${rb ? "rb" : ""}${c.denied ? " denied" : ""}`,
      focusable: true,
      aria: `${c.name}, ${fmtBytes(c.size)}, ${info.share}${rb ? ", rebuildable" : ""}${drillable ? ". Open" : ""}`,
      open: drillable ? (ctr) => drill([...state.crumbs, c.name], ctr) : null,
    };
  });
  const svg = platterSvg(sectors, total, S);
  const hub = h("div", { class: "hub", id: "hub", "aria-hidden": "true" });
  const name = state.crumbs.length ? state.crumbs[state.crumbs.length - 1] : shortPath(state.selected);
  hub._default = { name, size: total, sub: "this folder" };
  const inner = h("div", { class: "map-inner" }, svg, hub);
  put(container, inner);
  setInspect(null);
  container.onmouseleave = () => setInspect(null);

  // One spin-up when a newly scanned folder appears; a drill grows out of the sector instead.
  const z = state.pendingZoom;
  state.pendingZoom = null;
  if (Motion.reduced()) return;
  if (z) {
    inner.style.transform = `translate(${z.x}px, ${z.y}px) scale(0.3)`;
    inner.style.opacity = "0.2";
    inner.getBoundingClientRect();
    inner.classList.add("map-anim");
    inner.style.transform = "none";
    inner.style.opacity = "1";
  } else if (build) {
    inner.classList.add("spin-up");
  }
}

let mapObserver = null;
function mountMap(container, here, viewRb) {
  mapObserver?.disconnect();
  let lastW = 0, raf = 0, build = state.fresh;
  mapObserver = new ResizeObserver(() => {
    const W = container.clientWidth;
    if (W === lastW) return;
    const first = lastW === 0;
    lastW = W;
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => { if (!first) state.pendingZoom = null; drawMap(container, here, viewRb, first && build); build = false; });
  });
  mapObserver.observe(container);
}

/* ---------------------------------------------------------------- views */

// A small trail of where you are, then the name of where you are, large.
function crumbsEl(path) {
  const parts = state.crumbs;
  const root = shortPath(path);
  const trail = h("nav", { class: "crumbs", "aria-label": "Folder path" });
  if (!parts.length) trail.append(h("bdi", {}, root));
  else trail.append(h("button", { type: "button", onclick: () => { state.focusKey = "crumb-current"; drill([]); } }, h("bdi", {}, root)));
  parts.forEach((p, i) => {
    trail.append(h("span", { class: "sep", "aria-hidden": "true" }, "/"));
    if (i === parts.length - 1) trail.append(h("bdi", { "aria-current": "location" }, p));
    else trail.append(h("button", { type: "button", onclick: () => drill(parts.slice(0, i + 1)) }, h("bdi", {}, p)));
  });
  const name = parts.length ? parts[parts.length - 1]
    : root === "~" ? (state.hosted ? "Demo files" : "Home folder")
    : (root.split(/[\\/]/).filter(Boolean).pop() || root);
  return [trail, titleEl(name, "crumb-current")];
}

function titleEl(text, fk = "page-title") {
  return h("h1", { class: `title${state.fresh ? " reveal" : ""}`, tabindex: "-1", "data-fk": fk }, h("bdi", {}, text));
}

/* The strata band: what something is made of, as settled layers. Each layer has a
   direct label when there's room, and a name on hover/focus, so colour is never the
   only way to tell kinds apart. Clicking a layer opens it in "By kind". */
const KIND_CLASS = (id) => `k-${id}`;
function strataBand(kinds, total, { onPick = null, label = "Kinds of file" } = {}) {
  const parts = kinds.filter((k) => k.size > 0);
  const wrap = h("div", { class: `strata${state.fresh && !Motion.reduced() ? " settle" : ""}` });
  if (!parts.length || !total) return null;
  const band = h("div", { class: "strata-band", role: "list", "aria-label": label });
  const labels = h("div", { class: "strata-labels", "aria-hidden": "true" });
  let at = 0;
  parts.forEach((k, i) => {
    const share = k.size / total;
    const text = `${k.label}, ${fmtBytes(k.size)}, ${fmtShare(k.size, total)}`;
    const layer = h(onPick ? "button" : "span", {
      class: `layer ${KIND_CLASS(k.id)}`, role: "listitem", title: text, "aria-label": text,
      type: onPick ? "button" : null,
      style: { flexGrow: String(k.size), "--i": String(i) },
      onclick: onPick ? () => onPick(k.id) : null,
    });
    band.append(layer);
    if (share >= 0.07) {
      labels.append(h("span", { class: "strata-label", style: { left: `${at * 100}%`, maxWidth: `${share * 100}%` } },
        h("span", { class: `sl-chip ${KIND_CLASS(k.id)}` }), h("span", { class: "sl-name" }, k.label), h("span", { class: "sl-size" }, fmtBytes(k.size))));
    }
    at += share;
  });
  const small = parts.filter((k) => k.size / total < 0.07);
  add(wrap, band, labels,
    small.length ? h("p", { class: "strata-more" }, `Also: ${small.map((k) => `${lowerFirst(k.label)} ${fmtBytes(k.size)}`).join(", ")}.`) : null);
  return wrap;
}
// Keep names of languages capitalised ("Python code"); lower-case the rest mid-sentence.
const lowerFirst = (s) => (/^(Python|Java)\b/.test(s) ? s : s.charAt(0).toLowerCase() + s.slice(1));

function removeControl(path) {
  if (!state.confirmRemove) {
    return h("button", { type: "button", class: "textbtn", "data-fk": "remove",
      onclick: () => { state.confirmRemove = true; state.focusKey = "remove-yes"; render(); } }, "Stop tracking");
  }
  return h("span", { class: "confirm" },
    "Stop tracking this folder? Its files and scan history stay put.",
    h("button", { type: "button", class: "btn quiet", "data-fk": "remove-yes", onclick: () => removeFolder(path) }, "Stop tracking"),
    h("button", { type: "button", class: "textbtn", onclick: () => { state.confirmRemove = false; state.focusKey = "remove"; render(); } }, "Keep it"));
}

/* render() is the one entry point. When the screen itself changes (another folder,
   a section, the editor, Map vs By kind, a drill), the change runs as a view
   transition and the new screen is "fresh": its layers settle and its size counts
   up once. Re-renders of the same screen (polls, tabs, hovers) stay still. */
let lastScreen = null;
function screenKey() {
  // Drilling isn't here: it has its own motion (the block grows into the new view).
  return [state.mode, state.selected, state.sectionId, state.folderView,
          state.jobs.get(state.selected)?.status || ""].join("|");
}
function render() {
  const key = screenKey();
  const changed = key !== lastScreen;
  const first = lastScreen === null;
  lastScreen = key;
  if (changed) state.fresh = true;
  if (Motion.isPending()) return;               // the pending transition renders the latest state
  if (changed && !first) Motion.transition(renderScreen);
  else renderScreen();
}
function renderScreen() {
  renderNow();
  state.fresh = false;
  afterRender();
}
function afterRender() {
  Motion.afterTransition(() => {
    Motion.placeMark($(".segs"), $('.segs [aria-pressed="true"]'), "segs");
    Motion.placeMark($(".tabs"), $('.tabs [aria-selected="true"]'), "tabs");
  });
  railMark();
}
function railMark() {
  Motion.afterTransition(() =>
    Motion.placeMark($(".side"), document.querySelector('.side [aria-current="true"]'), "rail"));
}

function renderNow() {
  if (state.mode === "overview") return renderOverview();
  if (state.mode === "section") return renderSection();
  if (state.mode === "edit") return renderEditor();
  const view = $("#view");
  const path = state.selected;
  if (!path) { put(view, startScreen()); restoreFocus(); return; }

  const folder = state.folders.find((f) => f.path === path);
  const job = state.jobs.get(path);
  const last = lastOf(folder);
  const note = job?.note || folder?.note;

  if (job?.status === "running") {
    put(view,
      h("div", { class: "head" },
        h("div", { class: "head-text" }, crumbsEl(path), h("p", { class: "summary" }, "Reading folder sizes. File contents are never opened.")),
        h("div", { class: "actions" }, h("button", { type: "button", class: "btn quiet", "data-fk": "cancel", onclick: () => cancelScan(job) }, "Cancel scan"))),
      note ? h("div", { class: "notes" }, h("p", { class: "note" }, note)) : null,
      h("div", { class: "strata drilling", "aria-hidden": "true" }, h("div", { class: "strata-band" }, h("span", { class: "drill" }))),
      h("div", { class: "progress" }, h("span", { id: "progress-text" }, progressBits(job))),
      skeletonMap(),
    );
    restoreFocus();
    return;
  }

  if (!job || job.status !== "done") {
    let body;
    if (job?.status === "error") {
      const perm = job.error?.code === "permission_denied";
      body = h("div", { class: "problem", role: "alert" },
        h("h2", {}, perm ? "This folder couldn’t be opened" : "The scan didn't finish"),
        h("p", {}, job.error?.message || "Unknown error."),
        h("button", { type: "button", class: "btn", "data-fk": "scan", onclick: () => startScan(path) }, "Scan again"));
    } else {
      const msg = job?.status === "cancelled" ? "Scan cancelled. Nothing was recorded."
        : last ? `Last scanned ${fmtAgo(last.t)}: ${fmtBytes(last.size)} in ${plural(last.files, "file")}. Details aren't kept between server restarts, so scan to see inside.`
        : "Not scanned yet. Scanning reads names and sizes only.";
      body = h("div", { class: "map" }, h("div", { class: "map-empty" },
        h("p", {}, msg),
        h("p", {}, h("button", { type: "button", class: "btn primary", "data-fk": "scan", onclick: () => startScan(path) }, last ? "Scan again" : "Scan now"))));
    }
    put(view,
      h("div", { class: "head" }, h("div", { class: "head-text" }, crumbsEl(path)), h("div", { class: "actions" }, removeControl(path))),
      note ? h("div", { class: "notes" }, h("p", { class: "note" }, note)) : null,
      body,
      folder?.history?.length ? [h("h2", { class: "side-h", style: { margin: "28px 0 0" } }, "History"), historyPanel(folder.history)] : null,
    );
    restoreFocus();
    return;
  }

  // ---- finished scan
  const r = job.result;
  const v = state.view;
  const here = v ? { size: v.size, files: v.files, dirs: v.dirs, children: v.children, hidden: v.hidden, denied: v.denied }
                 : { size: r.size, files: r.files, dirs: r.dirs, children: r.children, hidden: r.hidden };
  const viewRb = Boolean(v && v.inRebuildable);
  const hist = folder?.history || [];
  const prev = !v && hist.length >= 2 ? hist[hist.length - 2] : null;
  const d = prev ? delta(prev.size, r.size) : null;

  const summary = h("p", { class: "summary" },
    h("strong", { class: "num" }, v ? fmtBytes(here.size) : Motion.slot(fmtBytes(here.size), `size:${path}`)), ` in ${plural(here.files, "file")} and ${plural(here.dirs, "folder")}`,
    !v && r.rebuildableTotal ? [". ", h("strong", {}, fmtBytes(r.rebuildableTotal)), " of it is rebuildable"] : null,
    d ? [". ", h("span", { class: d.cls }, d.cls ? `${d.text[0].toUpperCase()}${d.text.slice(1)} than the previous scan (${fmtAgo(prev.t)})`
                                                 : `Same size as the previous scan (${fmtAgo(prev.t)})`)] : null,
    viewRb ? ". Everything here is rebuildable output" : null,
    ".");

  const notes = [];
  if (note && !v) notes.push(h("p", { class: "note" }, note));
  if (!v && r.deniedCount) {
    notes.push(h("div", { class: "note warn" }, h("details", {},
      h("summary", {}, `${plural(r.deniedCount, "item")} couldn't be read, so this total is a lower bound.`),
      h("p", {}, state.platform === "darwin" ? "macOS protects some folders. To include them, give your terminal app Full Disk Access in System Settings, then restart the server." : "Your operating system blocked access to some items. Check their permissions; the scan includes only what it could read."),
      h("ul", {}, r.denied.slice(0, 30).map((x) => h("li", {}, h("bdi", {}, x)))),
      r.deniedCount > 30 ? h("p", {}, `${fmtInt(r.deniedCount - 30)} more not shown.`) : null)));
  }
  if (!v && r.skippedMountsCount) notes.push(h("p", { class: "note" }, `${plural(r.skippedMountsCount, "folder")} on other volumes ${r.skippedMountsCount === 1 ? "was" : "were"} skipped, so other disks aren't counted here.`));
  if (!v && r.errors) notes.push(h("p", { class: "note" }, `${plural(r.errors, "item")} changed or disappeared during the scan and ${r.errors === 1 ? "was" : "were"} skipped.`));
  if (here.hidden?.count) notes.push(h("p", { class: "note" }, `The ${plural(here.hidden.count, "smallest folder")} (${fmtBytes(here.hidden.size)} together) ${here.hidden.count === 1 ? "isn't" : "aren't"} drawn.`));

  const scanBtn = () => h("button", { type: "button", class: "btn primary", "data-fk": "scan", onclick: () => startScan(path) }, "Scan again");
  const head = h("div", { class: "head" },
    h("div", { class: "head-text" }, crumbsEl(path), summary),
    h("div", { class: "actions" }, scanBtn(), removeControl(path)),
    !v ? receiptEl(path, r, prev) : null);
  // What the whole folder is made of. Only at the top: kinds are counted for the whole scan.
  const pickKind = (id) => { state.folderView = "kinds"; state.openKind = id; state.focusKey = `kind:${id}`; render(); };
  const band = !v ? strataBand(r.kinds || [], r.size, { onPick: pickKind, label: "What this folder is made of, by kind of file" }) : null;

  if (state.folderView === "kinds") {
    // "By kind" covers the whole scanned folder, so leave any drill-down first.
    put(view, h("div", { class: "head" },
        h("div", { class: "head-text" }, crumbsEl(path),
          h("p", { class: "summary" }, h("strong", { class: "num" }, Motion.slot(fmtBytes(r.size), `size:${path}`)), ` in ${plural(r.files, "file")}.`)),
        h("div", { class: "actions" }, scanBtn(), removeControl(path)),
        receiptEl(path, r, prev)),
      band,
      viewSwitch(),
      kindsView(r, path, note));
    restoreFocus();
    return;
  }

  const map = h("div", { class: "map", role: "group", "aria-label": `Map of ${state.crumbs.length ? state.crumbs[state.crumbs.length - 1] : shortPath(path)}. Wider sectors use more space.` });

  put(view,
    head,
    band,
    viewSwitch(),
    notes.length ? h("div", { class: "notes" }, notes) : null,
    h("div", { class: "disc" },
      map,
      h("div", { class: "inspect" },
        h("p", { id: "inspect-text", class: "inspect-text", style: { margin: 0 } }),
        h("ul", { class: "legend", "aria-label": "Legend" },
          h("li", {}, h("i", { class: "sw t1" }), "Inner track: the folders in this folder"),
          h("li", {}, h("i", { class: "sw t2" }), "Outer track: the folders inside those"),
          h("li", {}, h("i", { class: "sw amber" }), "Rebuildable (a guess from the name)"),
          h("li", {}, h("i", { class: "sw grey" }), "Loose files and small folders"),
          r.deniedCount ? h("li", {}, h("i", { class: "sw red" }), "Partly unreadable") : null))),
    tabsEl(r, here, hist),
  );
  setInspect(null);
  mountMap(map, here, viewRb);
  restoreFocus();
}

// A receipt prints once when a scan finishes: the biggest rooms, the rest, the total,
// and what changed since the scan before. It stays until dismissed or the folder changes.
function receiptEl(path, r, prev) {
  const rc = state.receipt;
  if (!rc || rc.path !== path || rc.id !== state.jobs.get(path)?.id) return null;
  const kids = r.children.filter((c) => c.size > 0);
  const top = kids.slice(0, 5);
  const rest = r.size - top.reduce((a, c) => a + c.size, 0);
  const printing = !rc.printed && !Motion.reduced();
  rc.printed = true;
  const d = prev ? delta(prev.size, r.size) : null;
  const line = (name, size, i, cls = null) => h("li", { class: cls, style: { "--i": String(i) } },
    h("span", { class: "rn" }, h("bdi", {}, name)), h("span", { class: "rd", "aria-hidden": "true" }), h("span", { class: "rs" }, fmtBytes(size)));
  return h("aside", { class: `receipt${printing ? " printing" : ""}`, "aria-label": "Scan receipt" },
    h("p", { class: "receipt-h" }, h("span", {}, "Scan receipt"),
      h("button", { type: "button", "data-fk": "receipt-close", onclick: () => { state.receipt = null; state.focusKey = "scan"; render(); } }, "Dismiss")),
    h("p", { class: "receipt-when" }, `${shortPath(path)}, ${fmtDate(rc.t)}`),
    h("ol", {},
      top.map((c, i) => line(c.loose ? "Files directly here" : c.name, c.size, i)),
      rest > 0 && kids.length > top.length ? line(`${plural(kids.length - top.length, "other item")}`, rest, top.length, "rest") : null),
    h("p", { class: "receipt-total" }, h("span", {}, "Total"), h("span", {}, fmtBytes(r.size))),
    h("p", { class: "receipt-change" }, d ? (d.cls ? `${d.text[0].toUpperCase()}${d.text.slice(1)} than the scan ${fmtAgo(prev.t)}.` : "Same size as last time.") : "First scan of this folder."));
}

// The running total rolls as it grows, and keeps rolling into the final size.
function progressBits(job) {
  const p = job.progress;
  return [h("span", { class: "num" }, Motion.slot(fmtBytes(p.bytes), `size:${state.selected}`)),
    ` so far, in ${plural(p.files, "file")} and ${plural(p.dirs, "folder")} (${Math.round(p.elapsed)} s)`];
}
function updateProgress(job) {
  const el = $("#progress-text");
  if (el) put(el, progressBits(job));
  else render();
}

// While a scan runs: the empty platter with the read head sweeping across it.
function skeletonMap() {
  const svg = svgEl("svg", { viewBox: "-100 -100 200 200", class: "platter-svg" });
  svg.append(svgEl("circle", { r: String(P.r2 + 1.5), class: "rim" }));
  for (const r of [P.r2 - 6, P.r1 + 14, P.r1, P.hole + 16]) svg.append(svgEl("circle", { r: String(r), class: "groove" }));
  svg.append(svgEl("circle", { r: String(P.hole - 1), class: "spindle" }));
  const head = svgEl("g", { class: "head-arm" });
  head.append(svgEl("line", { x1: "0", y1: String(-P.hole), x2: "0", y2: String(-P.r2), class: "head-line" }),
    svgEl("circle", { cx: "0", cy: String(-P.r2 + 4), r: "2.4", class: "head-tip" }));
  svg.append(head);
  return h("div", { class: "disc" }, h("div", { class: "map skeleton", "aria-hidden": "true" }, h("div", { class: "map-inner" }, svg)));
}

function startScreen() {
  const tracked = new Set(state.folders.map((f) => f.path));
  const picks = state.suggestions.filter((s) => !tracked.has(s.path));
  const site = sitePlan();
  return h("section", { class: "start with-site" },
    h("div", { class: "start-text" },
      titleEl(state.folders.length ? "Pick a folder to look inside" : "What's filling this Mac?", "start"),
      h("p", { class: "lead" }, "Track a folder and Storage Tracker draws it like a disk: the folder sits in the middle, and every folder inside it takes a slice as wide as what it holds. Open a slice to look inside, or see the same space by kind of file."),
      h("p", { class: "lead quiet" }, "It reads names and sizes on this Mac only, when you ask. It never opens, moves or deletes a file."),
      picks.length ? [
        h("h2", { class: "sec-h" }, state.folders.length ? "More places to track" : "Places that often grow"),
        h("ul", { class: "picks" }, picks.map((s) => h("li", {}, h("button", { type: "button", class: "pick", onclick: () => addFolder(s.display) },
          h("span", { class: "pick-path" }, h("bdi", {}, s.display)), h("span", { class: "pick-why" }, s.why))))),
      ] : null),
    h("div", { class: "start-side" }, site, planKey()));
}

// How to read the platter, drawn with the same code the map uses. An example, so it says so.
function planKey() {
  const GB = 1e9;
  const sample = [
    { name: "Work", size: 4.2 * GB, sub: "4.2 GB", parts: [{ name: "site", size: 2.6 * GB }, { name: "notes", size: 1.6 * GB }] },
    { name: "build", size: 3.1 * GB, sub: "3.1 GB", cls: "rb", parts: [{ name: "", size: 3.1 * GB, cls: "rb" }] },
    { name: "", size: 0.8 * GB, cls: "muted" },
  ];
  const plan = h("div", { class: "key-plan" }, platterSvg(sample, 8.1 * GB, 300, { hubText: false }),
    h("div", { class: "hub", "aria-hidden": "true" }, h("span", { class: "hub-name" }, "Code"), h("span", { class: "hub-size num" }, "8.1 GB")));
  const sw = (cls) => h("i", { class: `key-sw ${cls}`, "aria-hidden": "true" });
  return h("figure", { class: "key" },
    h("h2", { class: "sec-h" }, "How to read the map"),
    plan,
    h("figcaption", {}, "An example, not your files."),
    h("ul", { class: "key-list" },
      h("li", {}, sw("hub"), "The middle is the folder you have open, with its total."),
      h("li", {}, sw("t1"), "Each sector of the inner track is a folder inside it. The wider the sector, the more it holds."),
      h("li", {}, sw("t2"), "The outer track shows the folders inside those, in the same slice."),
      h("li", {}, sw("tape"), "Ochre stripes mark build output that tools can usually make again. It's a guess from the name, not advice to remove anything."),
      h("li", {}, sw("bad"), "A red edge means part of a folder couldn't be read.")));
}

// Every tracked folder that has been scanned, as sectors of one platter, to scale.
function sitePlan() {
  const scanned = state.folders.map((f) => ({ f, last: lastOf(f) })).filter((x) => x.last && x.last.size > 0)
    .sort((a, b) => b.last.size - a.last.size);
  if (scanned.length < 2) return null;
  const total = scanned.reduce((t, x) => t + x.last.size, 0);
  const items = scanned.map(({ f, last }) => ({
    name: shortPath(f.path), size: last.size, sub: fmtBytes(last.size), focusable: true,
    aria: `${shortPath(f.path)}, ${fmtBytes(last.size)} at the last scan. Open`,
    open: () => selectFolder(f.path),
  }));
  const plan = h("div", { class: `site-plan${state.fresh && !Motion.reduced() ? " spin-up" : ""}` },
    platterSvg(items, total, 320),
    h("div", { class: "hub", "aria-hidden": "true" }, h("span", { class: "hub-name" }, "Tracked"), h("span", { class: "hub-size num" }, fmtBytes(total))));
  return h("figure", { class: "site" }, plan,
    h("figcaption", {}, "Your tracked folders at their last scans, to scale with each other. Select one to open it."));
}

/* ---------------------------------------------------------------- tabs */

const TABS = [
  ["contents", "Contents"],
  ["rebuild", "Rebuildable"],
  ["largest", "Largest files"],
  ["types", "File types"],
  ["history", "History"],
];

function tabsEl(r, here, hist) {
  const counts = { contents: here.children.length, rebuild: r.rebuildable.length, largest: r.topFiles.length, types: r.extensions.length, history: hist.length };
  const list = h("div", { class: "tabs", role: "tablist", "aria-label": "Details" });
  TABS.forEach(([id, label]) => {
    const sel = state.tab === id;
    list.append(h("button", {
      type: "button", role: "tab", class: "tab", id: `tab-${id}`, "aria-controls": "tabpanel",
      "aria-selected": String(sel), tabindex: sel ? "0" : "-1", "data-fk": `tab-${id}`,
      onclick: () => { state.tab = id; state.focusKey = `tab-${id}`; render(); },
      onkeydown: (e) => {
        const i = TABS.findIndex(([t]) => t === state.tab);
        const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 }[e.key];
        if (next === undefined) return;
        e.preventDefault();
        state.tab = TABS[(next + TABS.length) % TABS.length][0];
        state.focusKey = `tab-${state.tab}`;
        render();
      },
    }, label, counts[id] ? h("span", { class: "count" }, String(counts[id])) : null));
  });
  const panel = h("div", { class: "panel", role: "tabpanel", id: "tabpanel", "aria-labelledby": `tab-${state.tab}`, tabindex: "0" });
  const scope = state.crumbs.length ? "Whole scan, not just this subfolder." : null;

  if (state.tab === "contents") {
    const rows = h("ul", { class: "rows" });
    const max = here.children[0]?.size || 1;
    if (!here.children.length) rows.append(h("li", {}, h("p", { class: "panel-intro" }, "Nothing here.")));
    for (const c of here.children) {
      const rb = Boolean(c.rebuildable || c.inRebuildable || (state.view && state.view.inRebuildable));
      const cells = [
        c.loose ? h("span", { class: "nm plain" }, `Files directly in this folder (${fmtInt(c.files)})`)
                : h("span", { class: "nm" }, h("bdi", {}, c.name),
                    c.rebuildable ? h("span", { class: "tag rb" }, c.rebuildable) : null,
                    c.denied ? h("span", { class: "tag bad" }, "partly unreadable") : null),
        h("span", { class: "bar", "aria-hidden": "true" }, h("i", { class: rb ? "rb" : null, style: { width: `${(c.size / max) * 100}%` } })),
        h("span", { class: "sz" }, fmtBytes(c.size)),
        h("span", { class: "pc" }, fmtShare(c.size, here.size)),
      ];
      rows.append(h("li", {}, !c.loose && c.hasChildren
        ? h("button", { type: "button", class: "row", "data-fk": `row:${c.name}`, onclick: () => drill([...state.crumbs, c.name]) }, cells)
        : h("div", { class: "row" }, cells)));
    }
    add(panel, rows);
  } else if (state.tab === "rebuild") {
    if (!r.rebuildable.length) add(panel, h("p", { class: "panel-intro" }, "No dependency folders, build output, virtualenvs or caches found in this scan."));
    else {
      add(panel, 
        h("p", { class: "big-total" }, `${fmtBytes(r.rebuildableTotal)} rebuildable`),
        h("p", { class: "panel-intro" }, "Folders like node_modules, DerivedData, target and .venv, which developer tools usually generate. They're recognised by folder name only, and a project may still need them. Storage Tracker never deletes anything.", scope ? ` ${scope}` : ""),
        h("ul", { class: "rows" }, r.rebuildable.slice(0, 30).map((x) => h("li", {}, h("div", { class: "row", title: x.path },
          h("span", { class: "nm" }, h("bdi", {}, x.path), h("span", { class: "tag" }, x.kind)),
          h("span", { class: "bar", "aria-hidden": "true" }, h("i", { class: "rb", style: { width: `${(x.size / r.rebuildable[0].size) * 100}%` } })),
          h("span", { class: "sz" }, fmtBytes(x.size)),
          h("span", { class: "pc" }, fmtShare(x.size, r.size)))))));
    }
  } else if (state.tab === "largest") {
    add(panel, scope ? h("p", { class: "panel-intro" }, scope) : null, largestList(r.topFiles, false));
  } else if (state.tab === "types") {
    const all = [...r.extensions, ...(r.extensionsOther ? [{ ext: "everything else", size: r.extensionsOther, count: null }] : [])];
    const max = all[0]?.size || 1;
    add(panel, 
      h("p", { class: "panel-intro" }, "Grouped by file extension.", scope ? ` ${scope}` : ""),
      h("ul", { class: "rows" }, all.map((x) => h("li", {}, h("div", { class: "row" },
        h("span", { class: "nm" }, x.ext, x.count != null ? h("span", { class: "tag" }, plural(x.count, "file")) : null),
        h("span", { class: "bar", "aria-hidden": "true" }, h("i", { style: { width: `${(x.size / max) * 100}%` } })),
        h("span", { class: "sz" }, fmtBytes(x.size)),
        h("span", { class: "pc" }, fmtShare(x.size, r.size)))))));
  } else {
    add(panel, historyPanel(hist));
  }
  return [list, panel];
}

function largestList(files, expanded) {
  const LIMIT = 12;
  const shown = expanded ? files : files.slice(0, LIMIT);
  const wrap = h("div", {},
    h("ul", { class: "rows two" }, shown.map((x) => h("li", {}, h("div", { class: "row", title: x.path },
      h("span", { class: "nm" }, h("bdi", {}, x.path)), h("span", { class: "sz" }, fmtBytes(x.size)))))));
  if (!files.length) put(wrap, h("p", { class: "panel-intro" }, "No files."));
  if (files.length > LIMIT) {
    wrap.append(h("button", { type: "button", class: "textbtn more", "aria-expanded": String(expanded),
      onclick: () => { const next = largestList(files, !expanded); wrap.replaceWith(next); next.querySelector(".more").focus(); } },
      expanded ? "Show fewer" : `Show all ${files.length}`));
  }
  return wrap;
}

function historyPanel(hist, verb = "scan") {
  const did = verb === "scan" ? "Scanned" : "Measured";
  if (!hist.length) return h("p", { class: "panel-intro" }, (verb === "scan" ? "This folder has no scans on record. Each scan you run adds its total here, so you can see whether it grows." : "Nothing measured yet. Each measurement adds its total here."));
  const wrap = h("div", {});
  if (hist.length < 2) wrap.append(h("p", { class: "panel-intro" }, verb === "scan" ? "One scan so far. Scan again another day to see the trend." : "Measured once so far. Measure again another day to see the trend."));
  else {
    const W = 760, H = 180, P = { l: 70, r: 16, t: 14, b: 28 };
    const xs = hist.map((x) => x.t), ys = hist.map((x) => x.size);
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    const yMax = Math.max(...ys) * 1.05, yMin = Math.min(0, ...ys);
    const X = (t) => P.l + ((t - x0) / (x1 - x0 || 1)) * (W - P.l - P.r);
    const Y = (v) => H - P.b - ((v - yMin) / (yMax - yMin || 1)) * (H - P.t - P.b);
    const svg = svgEl("svg", { class: "history", viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": `Size over ${hist.length} scans, from ${fmtBytes(ys[0])} to ${fmtBytes(ys[ys.length - 1])}. Table below.` });
    svg.append(svgEl("line", { class: "axis", x1: P.l, x2: W - P.r, y1: H - P.b, y2: H - P.b }));
    for (const v of [yMax / 1.05, (yMax / 1.05) / 2]) {
      svg.append(svgEl("line", { class: "axis", x1: P.l, x2: W - P.r, y1: Y(v), y2: Y(v), "stroke-dasharray": "2 4" }));
      const t = svgEl("text", { x: P.l - 8, y: Y(v) + 4, "text-anchor": "end" }); t.textContent = fmtBytes(v); svg.append(t);
    }
    const pts = hist.map((x) => `${X(x.t)},${Y(x.size)}`).join(" ");
    svg.append(svgEl("polyline", { class: "line", points: pts }));
    hist.forEach((x) => svg.append(svgEl("circle", { class: "pt", cx: X(x.t), cy: Y(x.size), r: 4 })));
    for (const [t, anchor] of [[x0, "start"], [x1, "end"]]) {
      const lab = svgEl("text", { x: X(t), y: H - 8, "text-anchor": anchor }); lab.textContent = fmtDate(t); svg.append(lab);
    }
    wrap.append(svg);
  }
  const rows = [...hist].reverse().slice(0, 20);
  wrap.append(h("table", { class: "history-table" },
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, did), h("th", { scope: "col" }, "Size"), h("th", { scope: "col" }, "Files"), h("th", { scope: "col" }, "Change"))),
    h("tbody", {}, rows.map((x, i) => {
      const before = rows[i + 1];
      const d = before ? delta(before.size, x.size) : null;
      return h("tr", {}, h("td", {}, fmtDate(x.t)), h("td", {}, fmtBytes(x.size)), h("td", {}, fmtInt(x.files)),
        h("td", { class: d?.cls || null }, d ? d.text : `first ${verb === "scan" ? "scan" : "measurement"}`));
    }))));
  return wrap;
}

function restoreFocus() {
  const key = state.focusKey;
  state.focusKey = null;
  if (!key) return;
  const el = [...document.querySelectorAll("[data-fk]")].find((e) => e.dataset.fk === key);
  if (el) el.focus({ preventScroll: key.startsWith("crumb") ? false : true });
}

/* ---------------------------------------------------------------- command menu
   Cmd-K (Ctrl-K elsewhere) or the Find button: jump to a folder or section, or run an
   action, by typing part of its name. The matched part is highlighted. */

function cmdItems() {
  const items = [];
  for (const f of state.folders) {
    const last = lastOf(f);
    items.push({ group: "Folders", name: shortPath(f.path), meta: last ? fmtBytes(last.size) : "not scanned", run: () => selectFolder(f.path) });
  }
  for (const sec of state.sections) items.push({ group: "Sections", name: sec.name, meta: "section", run: () => openSection(sec.id) });
  if (state.sections.length) items.push({ group: "Sections", name: "All sections", meta: "overview", run: () => openOverview() });
  const sel = state.selected && state.mode === "folder" ? state.selected : null;
  if (sel && state.jobs.get(sel)?.status !== "running") items.push({ group: "Actions", name: `Scan ${shortPath(sel)}`, meta: "reads names and sizes", run: () => startScan(sel) });
  items.push({ group: "Actions", name: "Track a folder", meta: "type a path", run: () => $("#add-path").focus() });
  items.push({ group: "Actions", name: "New section", meta: "pick folders and files", run: () => openEditor(null) });
  for (const [id, label] of THEMES) if (Theme.get() !== id) items.push({ group: "Appearance", name: `Use ${label.toLowerCase()} appearance`, meta: "", run: () => { Theme.set(id); renderThemes(); } });
  return items;
}

function marked(text, q) {
  const at = q ? text.toLowerCase().indexOf(q) : -1;
  if (at < 0) return [text];
  return [text.slice(0, at), h("mark", {}, text.slice(at, at + q.length)), text.slice(at + q.length)];
}

function openCmd() {
  let dlg = $("#cmd");
  if (dlg?.open) { dlg.close(); return; }
  if (!dlg) {
    dlg = h("dialog", { id: "cmd", class: "cmd", "aria-label": "Find a folder or action" },
      h("div", { class: "cmd-in" },
        svgEl("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }),
        h("input", { id: "cmd-q", type: "text", autocomplete: "off", spellcheck: "false", role: "combobox",
          "aria-expanded": "true", "aria-controls": "cmd-list", "aria-autocomplete": "list", placeholder: "Find a folder, section or action" }),
        h("kbd", {}, "esc")),
      h("ul", { id: "cmd-list", class: "cmd-list", role: "listbox", "aria-label": "Results" }));
    const icon = dlg.querySelector("svg");
    icon.append(svgEl("circle", { cx: 11, cy: 11, r: 7 }), svgEl("path", { d: "m20 20-3.5-3.5" }));
    document.body.append(dlg);
    const q = dlg.querySelector("#cmd-q");
    q.addEventListener("input", () => { cmd.at = 0; drawCmd(); });
    q.addEventListener("keydown", (e) => {
      const n = cmd.shown.length;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (n) cmd.at = (cmd.at + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
        drawCmd();
      } else if (e.key === "Enter") {
        e.preventDefault();
        runCmd(cmd.shown[cmd.at]);
      }
    });
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });   // a click on the backdrop
  }
  cmd.items = cmdItems();
  cmd.at = 0;
  dlg.querySelector("#cmd-q").value = "";
  drawCmd();
  dlg.showModal();
}
const cmd = { items: [], shown: [], at: 0 };

function drawCmd() {
  const q = $("#cmd-q").value.trim().toLowerCase();
  cmd.shown = cmd.items.filter((it) => !q || it.name.toLowerCase().includes(q) || it.group.toLowerCase().includes(q));
  const list = $("#cmd-list");
  if (!cmd.shown.length) {
    put(list, h("li", { class: "cmd-empty", role: "presentation" }, `Nothing matches "${$("#cmd-q").value.trim()}".`));
    $("#cmd-q").removeAttribute("aria-activedescendant");
    return;
  }
  const out = [];
  let group = null;
  cmd.shown.forEach((it, i) => {
    if (it.group !== group) { group = it.group; out.push(h("li", { class: "cmd-group", role: "presentation" }, group)); }
    out.push(h("li", { id: `cmd-${i}`, class: "cmd-item", role: "option", "aria-selected": String(i === cmd.at),
      onclick: () => runCmd(it), onmousemove: () => { if (cmd.at !== i) markCmd(i); } },
      h("span", { class: "ci-n" }, h("bdi", {}, marked(it.name, q))), it.meta ? h("span", { class: "ci-m" }, it.meta) : null));
  });
  put(list, out);
  $("#cmd-q").setAttribute("aria-activedescendant", `cmd-${cmd.at}`);
  $(`#cmd-${cmd.at}`)?.scrollIntoView({ block: "nearest" });
}

function markCmd(i) {
  cmd.at = i;
  for (const el of document.querySelectorAll("#cmd-list [role=option]")) el.setAttribute("aria-selected", String(el.id === `cmd-${i}`));
  $("#cmd-q").setAttribute("aria-activedescendant", `cmd-${i}`);
}

function runCmd(it) {
  if (!it) return;
  $("#cmd").close();
  it.run();
}

/* ---------------------------------------------------------------- appearance
   Each choice shows a small preview of itself, like a theme settings panel. */

const THEMES = [["system", "System"], ["light", "Light"], ["dark", "Dark"]];
function renderThemes() {
  const box = $("#themes");
  const now = Theme.get();
  put(box, THEMES.map(([id, label]) => h("button", {
    type: "button", role: "radio", class: "tp", "aria-checked": String(id === now), tabindex: id === now ? "0" : "-1",
    "data-theme-id": id,
    onclick: () => { Theme.set(id); renderThemes(); box.querySelector(`[data-theme-id="${id}"]`).focus(); },
    onkeydown: (e) => {
      const i = THEMES.findIndex(([t]) => t === Theme.get());
      const next = { ArrowRight: i + 1, ArrowDown: i + 1, ArrowLeft: i - 1, ArrowUp: i - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      const id2 = THEMES[(next + THEMES.length) % THEMES.length][0];
      Theme.set(id2); renderThemes(); box.querySelector(`[data-theme-id="${id2}"]`).focus();
    },
  }, h("span", { class: `tp-face ${id}`, "aria-hidden": "true" }, h("b"), h("i")), label)));
}

/* ---------------------------------------------------------------- boot */

function boot() {
  $("#add-form").addEventListener("submit", (e) => { e.preventDefault(); addFolder(); });
  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName);
    if (e.key === "/" && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); $("#add-path").focus(); }
    if (e.key === "Escape" && !typing && state.crumbs.length) { state.focusKey = "crumb-current"; drill(state.crumbs.slice(0, -1)); }
  });
  $("#new-section").addEventListener("click", () => openEditor(null));
  $("#find").addEventListener("click", openCmd);
  if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("#find-key").textContent = "Ctrl K";
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === "k") { e.preventDefault(); openCmd(); }
  });
  renderThemes();
  let rz = 0;
  window.addEventListener("resize", () => { cancelAnimationFrame(rz); rz = requestAnimationFrame(afterRender); });
  loadDisk();
  loadKinds();
  loadSections();
  loadFolders().then(() => {
    if (!state.selected && state.folders.length) { state.selected = state.folders[0].path; renderFolders(); }
    render();
  });
  setInterval(() => { if (!document.hidden) loadDisk(); }, 60000);
}

boot();
