"use strict";

/* "By kind" and "Your sections".
   Loaded before app.js; uses its helpers (h, put, add, api, state, fmt*) at call time.

   Two different things, and the page never blurs them:
   - Kinds (Photos, Movies, ...) are an ESTIMATE from file names: the extension, or the
     app folder a file sits in. Files are never opened.
   - Sections are YOURS: folders and files you picked. They're saved as a list only.
     Nothing is moved, copied, renamed or deleted. */

/* ---------------------------------------------------------------- shared bits */

function friendlyPath(p) {
  const normalized = p.replaceAll("\\", "/");
  const home = state.home.replaceAll("\\", "/");
  if (home && normalized === home) return "Home";
  if (home && normalized.startsWith(home + "/")) return "Home › " + normalized.slice(home.length + 1).split("/").join(" › ");
  return normalized.split("/").filter(Boolean).join(" › ") || p;
}
const baseName = (p) => p.split(/[\\/]/).filter(Boolean).pop() || p;
const parentPath = (p) => p.slice(0, Math.max(p.lastIndexOf("/"), p.lastIndexOf("\\")));
const kindLabel = (id) => state.kinds.find((k) => k.id === id)?.label || id;
const lower = (s) => (/^(Python|Java)\b/.test(s) ? s : s.charAt(0).toLowerCase() + s.slice(1));

function itemSentence(it) {
  const name = baseName(it.path);
  if (it.type === "file") return name;
  const only = (it.only || []).map((k) => lower(kindLabel(k))).join(" and ");
  const where = it.recursive === false ? `directly in ${name}` : `in ${name}`;
  return only ? `Only ${only} ${where}` : `Everything ${where}`;
}
function itemDetail(it) {
  const loc = friendlyPath(it.path);
  if (it.type === "file") return `File in ${friendlyPath(parentPath(it.path))}`;
  return it.recursive === false ? `${loc} (not the folders inside it)` : `${loc}, including the folders inside it`;
}

const ESTIMATE_NOTE =
  "These groups are an estimate. Each file's kind comes from its name: the ending, like .jpg or .mov, a screenshot-style name, or the app folder it sits in, like a Photos library or node_modules. Files aren't opened, so a photo's subject, such as a wedding, can't be known this way. For that, make your own section.";

/* ---------------------------------------------------------------- loading */

async function loadKinds() {
  try { state.kinds = (await api("/api/categories")).categories; } catch { /* labels fall back to ids */ }
}

async function loadSections() {
  try {
    const data = await api("/api/sections");
    state.sections = data.sections;
    state.removedSections = data.removed;
    if (data.measure && !state.measure) state.measure = data.measure;
    renderSectionList();
  } catch (e) {
    put($("#section-list"), h("li", {}, h("p", { class: "field-error" }, `Couldn't load sections. ${e.message}`)));
  }
}

function measuredFor(id) {
  const m = state.measure;
  if (!m || m.status !== "done") return null;
  return m.result.sections.find((s) => s.id === id) || null;
}

function renderSectionList() {
  const list = $("#section-list");
  if (!list) return;
  const rows = [];
  if (state.sections.length) {
    rows.push(h("li", {}, h("button", {
      type: "button", class: "folder", "data-fk": "sec:overview",
      "aria-current": state.mode === "overview" ? "true" : "false",
      onclick: () => openOverview(),
    }, h("span", { class: "f-path sec-name" }, "All sections"), h("span", { class: "f-size" }, ""),
       h("span", { class: "f-sub" }, `${plural(state.sections.length, "section")}, shared files counted once`))));
  }
  for (const s of state.sections) {
    const m = measuredFor(s.id);
    const last = s.history?.length ? s.history[s.history.length - 1] : null;
    const size = m ? m.size : last?.size;
    rows.push(h("li", {}, h("button", {
      type: "button", class: "folder", "data-fk": `sec:${s.id}`,
      "aria-current": state.mode === "section" && state.sectionId === s.id ? "true" : "false",
      onclick: () => openSection(s.id),
    }, h("span", { class: "f-path sec-name" }, s.name),
       h("span", { class: "f-size" }, size != null ? fmtBytes(size) : ""),
       h("span", { class: "f-sub" }, `${plural(s.items.length, "pick")}${last ? `, measured ${fmtAgo(last.t)}` : ", not measured yet"}`))));
  }
  if (!rows.length) rows.push(h("li", {}, h("p", { class: "folder-empty" }, "Group your own things, like Function photos, without moving any files.")));
  put(list, rows);
  railMark();
}

/* ---------------------------------------------------------------- folder: Map / By kind */

function viewSwitch() {
  const opt = (id, label) => h("button", {
    type: "button", class: "seg", "aria-pressed": String(state.folderView === id), "data-fk": `view-${id}`,
    onclick: () => {
      if (state.folderView === id) return;
      state.folderView = id;
      state.focusKey = `view-${id}`;
      if (id === "kinds") { state.crumbs = []; state.view = null; state.drillToken++; }
      render();
    },
  }, label);
  return h("div", { class: "segs", role: "group", "aria-label": "How to show this folder" },
    opt("kinds", "File types"), opt("map", "Folder map"));
}

function kindsView(r, path, rootNote) {
  const kinds = r.kinds || [];
  const total = r.size || 1;
  const max = kinds[0]?.size || 1;
  const wrap = h("div", { class: "kinds" });
  add(wrap,
    rootNote ? h("p", { class: "note" }, rootNote) : null,
    h("details", { class: "estimate" }, h("summary", {}, "How files are grouped"), h("p", {}, ESTIMATE_NOTE)),
    r.deniedCount ? h("p", { class: "note warn" }, `${plural(r.deniedCount, "item")} couldn't be read, so ${r.deniedCount === 1 ? "it isn't" : "they aren't"} in any group below and the totals are a lower bound.`) : null,
  );
  if (r.skippedMountsCount) add(wrap, h("p", { class: "note" }, `${plural(r.skippedMountsCount, "folder")} on other volumes skipped.`));
  if (r.errors) add(wrap, h("p", { class: "note" }, `${plural(r.errors, "item")} could not be read during the scan.`));
  if (!kinds.length) { add(wrap, h("p", { class: "panel-intro" }, "No files here.")); return wrap; }

  const list = h("ul", { class: "kind-list" });
  for (const k of kinds) {
    const open = state.openKind === k.id;
    const where = k.where.filter((w) => w.size > 0);
    const mainly = where.slice(0, 2).map((w) => w.name ? `${w.name} (${fmtBytes(w.size)})` : `loose in this folder (${fmtBytes(w.size)})`);
    const sentence = mainly.length ? `${plural(k.files, "file")}, mostly in ${mainly.join(" and ")}.` : `${plural(k.files, "file")}.`;
    const detailId = `kind-detail-${k.id}`;
    const row = h("button", {
      type: "button", class: "kind-row", "aria-expanded": String(open), "aria-controls": detailId, "data-fk": `kind:${k.id}`,
      onclick: () => toggleKind(k.id),
    },
      h("span", { class: "k-name" }, h("span", { class: `chip ${KIND_CLASS(k.id)}`, "aria-hidden": "true" }), k.label),
      h("span", { class: "k-sent" }, sentence),
      h("span", { class: "bar", "aria-hidden": "true" }, h("i", { class: KIND_CLASS(k.id), style: { width: `${(k.size / max) * 100}%` } })),
      h("span", { class: "sz" }, fmtBytes(k.size)),
      h("span", { class: "pc" }, fmtShare(k.size, total)));
    const li = h("li", { class: open ? "open" : null, "data-kind": k.id }, row);
    {
      // Always in the page, so opening can animate; closed panels are inert.
      li.append(h("div", { class: "kd", id: detailId, inert: open ? null : true }, h("div", { class: "kind-detail" },
        h("p", { class: "k-desc" }, k.description),
        h("div", { class: "k-cols" },
          h("div", {},
            h("h3", { class: "k-h" }, "Where it is"),
            h("ul", { class: "k-where" }, where.map((w) => h("li", {},
              h("span", {}, w.name ? h("bdi", {}, w.name) : "Directly in this folder"), h("span", {}, fmtBytes(w.size)))),
              k.whereOther ? h("li", {}, h("span", {}, "Other places"), h("span", {}, fmtBytes(k.whereOther))) : null)),
          h("div", {},
            h("h3", { class: "k-h" }, "Largest files"),
            h("ul", { class: "k-where" }, k.top.map((f) => h("li", { title: f.path },
              h("span", {}, h("bdi", {}, baseName(f.path))), h("span", {}, fmtBytes(f.size))))))),
        h("p", { class: "k-actions" },
          h("button", { type: "button", class: "btn quiet",
            onclick: () => openEditor(null, { name: `${k.label} in ${baseName(path)}`,
              items: [{ path, type: "folder", only: [k.id], recursive: true }] }) },
            `Make a section from these ${lower(k.label)}`),
          h("span", { class: "hint" }, " Saves a list only. No files move.")))));
    }
    list.append(li);
  }
  add(wrap, list,
    h("p", { class: "hint" }, `The groups add up to this folder's ${fmtBytes(r.size)}: every file is in exactly one group.`));
  return wrap;
}

// Open or close one kind in place (no re-render), so the panel can slide open.
function toggleKind(id) {
  const next = state.openKind === id ? null : id;
  state.openKind = next;
  for (const li of document.querySelectorAll(".kind-list > li")) {
    const on = li.dataset.kind === next;
    li.classList.toggle("open", on);
    li.querySelector(".kind-row").setAttribute("aria-expanded", String(on));
    const panel = li.querySelector(".kd");
    if (on) panel.removeAttribute("inert"); else panel.setAttribute("inert", "");
  }
}

/* ---------------------------------------------------------------- measuring */

async function startMeasure() {
  try {
    state.measure = await api("/api/sections/measure", { method: "POST", body: {} });
    announce("Measuring your sections.");
    render();
    pollMeasure();
  } catch (e) { showBanner(e.message); }
}

function pollMeasure() {
  clearTimeout(state.measurePoll);
  state.measurePoll = setTimeout(async () => {
    let m;
    try { m = await api("/api/sections/measure"); }
    catch (e) { if (e.code === "offline") pollMeasure(); return; }
    state.measure = m;
    if (m.status === "running") {
      const el = $("#measure-progress");
      if (el) el.textContent = `${plural(m.progress.files, "file")} checked so far`;
      pollMeasure();
      return;
    }
    await loadSections();
    announce(m.status === "done" ? "Sections measured." : `Measuring stopped: ${m.error?.message || m.status}.`);
    if (["overview", "section"].includes(state.mode)) render();
  }, 400);
}

function measureBar() {
  const m = state.measure;
  if (m?.status === "running") {
    return h("div", { class: "progress" }, h("span", { class: "meter", "aria-hidden": "true" }, h("i")),
      h("span", { id: "measure-progress" }, `${plural(m.progress.files, "file")} checked so far`));
  }
  return null;
}

/* ---------------------------------------------------------------- overview of all sections */

function openOverview() {
  state.mode = "overview"; state.sectionId = null; state.selected = null;
  state.focusKey = "page-title";
  renderFolders(); renderSectionList(); render();
}

function renderOverview() {
  const m = state.measure?.status === "done" ? state.measure.result : null;
  const names = Object.fromEntries(state.sections.map((s) => [s.id, s.name]));
  const view = $("#view");
  const rows = state.sections.map((s) => {
    const r = m?.sections.find((x) => x.id === s.id);
    const last = s.history?.length ? s.history[s.history.length - 1] : null;
    const size = r ? r.size : last?.size;
    return { s, r, size };
  });
  const max = Math.max(1, ...rows.map((x) => x.size || 0));

  put(view,
    h("div", { class: "head" },
      h("div", { class: "head-text" },
        titleEl("Your sections"),
        h("p", { class: "summary" }, "Groups you made from folders and files you picked. They're lists only: your files stay where they are.")),
      h("div", { class: "actions" },
        h("button", { type: "button", class: "btn primary", onclick: startMeasure, disabled: state.measure?.status === "running" }, "Measure all"),
        h("button", { type: "button", class: "btn quiet", onclick: () => openEditor(null) }, "New section"))),
    measureBar(),
    h("ul", { class: "rows" }, rows.map(({ s, r, size }) => h("li", {}, h("button", { type: "button", class: "row", onclick: () => openSection(s.id) },
      h("span", { class: "nm" }, s.name, r?.missing ? h("span", { class: "tag bad" }, `${r.missing} no longer there`) : null),
      h("span", { class: "bar", "aria-hidden": "true" }, h("i", { style: { width: `${((size || 0) / max) * 100}%` } })),
      h("span", { class: "sz" }, size != null ? fmtBytes(size) : "not measured"),
      h("span", { class: "pc" }, r ? plural(r.files, "file") : ""))))),
    m ? totalsExplainer(m, names) : h("p", { class: "panel-intro" }, "Measure your sections to see their sizes and which files they share."),
    state.removedSections.length ? removedList() : null,
  );
  restoreFocus();
}

function totalsExplainer(m, names) {
  const sharedBytes = m.sumOfSections - m.total;
  return h("div", { class: "explain" },
    h("p", {}, h("strong", {}, `All sections together: ${fmtBytes(m.total)}.`),
      sharedBytes > 0
        ? ` Adding up the rows above gives ${fmtBytes(m.sumOfSections)}, which is more, because some files are in more than one section. Each of those files is counted once here.`
        : " No file is in more than one section, so this is simply the rows added up."),
    m.shared.length ? h("ul", { class: "k-where" }, m.shared.map((p) => h("li", {},
      h("span", {}, `In both ${names[p.a] || "a removed section"} and ${names[p.b] || "a removed section"}`),
      h("span", {}, `${fmtBytes(p.size)}, ${plural(p.files, "file")}`)))) : null);
}

function removedList() {
  return h("details", { class: "removed" },
    h("summary", {}, `Removed sections (${state.removedSections.length})`),
    h("p", { class: "hint" }, "Removing a section only removed it from this list. Your files were never touched. Bring one back to use it again."),
    h("ul", { class: "k-where" }, state.removedSections.map((s) => h("li", {},
      h("span", {}, s.name),
      h("button", { type: "button", class: "textbtn", onclick: () => restoreSection(s.id) }, "Bring back")))));
}

async function restoreSection(id) {
  try {
    await api("/api/sections/restore", { method: "POST", body: { id } });
    await loadSections();
    announce("Section brought back.");
    openSection(id);
  } catch (e) { showBanner(e.message); }
}

/* ---------------------------------------------------------------- one section */

function openSection(id) {
  state.mode = "section"; state.sectionId = id; state.selected = null; state.confirmRemove = false;
  state.focusKey = "page-title";
  renderFolders(); renderSectionList(); render();
}

function renderSection() {
  const s = state.sections.find((x) => x.id === state.sectionId);
  const view = $("#view");
  if (!s) { openOverview(); return; }
  const r = measuredFor(s.id);
  const m = state.measure?.status === "done" ? state.measure.result : null;
  const last = s.history?.length ? s.history[s.history.length - 1] : null;
  const names = Object.fromEntries([...state.sections, ...state.removedSections].map((x) => [x.id, x.name]));

  const summary = r
    ? [h("strong", {}, fmtBytes(r.size)), ` in ${plural(r.files, "file")}, from ${plural(s.items.length, "thing")} you picked.`]
    : last ? [`${fmtBytes(last.size)} when last measured, ${fmtAgo(last.t)}. Measure again for details.`]
    : ["Not measured yet."];

  const notes = [];
  if (r?.overlapWithin) notes.push(h("p", { class: "note" },
    `You picked some files twice, for example a file and the folder it's in. They're counted once, so ${fmtBytes(r.overlapWithin)} isn't added twice.`));
  if (r?.linkedWithin) notes.push(h("p", { class: "note" },
    `Some files here appear under more than one name (hard links). They take up space only once, so ${fmtBytes(r.linkedWithin)} isn't added twice.`));
  if (m) {
    const mine = m.shared.filter((p) => p.a === s.id || p.b === s.id);
    if (mine.length) notes.push(h("div", { class: "note" },
      h("p", { class: "flush" }, "Some files here are also in other sections. They're counted in each section they belong to, and once in the total for all sections."),
      h("ul", { class: "k-where" }, mine.map((p) => h("li", {},
        h("span", {}, `Also in ${names[p.a === s.id ? p.b : p.a]}`), h("span", {}, `${fmtBytes(p.size)}, ${plural(p.files, "file")}`))))));
  }
  if (r?.missing) notes.push(h("p", { class: "note warn" },
    `${plural(r.missing, "picked item")} ${r.missing === 1 ? "is" : "are"} no longer where ${r.missing === 1 ? "it was" : "they were"}, so ${r.missing === 1 ? "it isn't" : "they aren't"} counted. Moved or renamed files drop out of a section. Edit the section to pick them again.`));
  if (r?.denied) notes.push(h("p", { class: "note warn" },
    `${plural(r.denied, "folder or file")} couldn't be read, so this total is a lower bound.`));
  if (r?.errors) notes.push(h("p", { class: "note" }, `${plural(r.errors, "item")} changed during measuring and ${r.errors === 1 ? "was" : "were"} skipped.`));

  const itemRows = s.items.map((it, i) => {
    const ir = r?.items[i];
    return h("li", {}, h("div", { class: "row pick-row" },
      h("span", { class: "nm" }, itemSentence(it),
        ir?.missing ? h("span", { class: "tag bad" }, "no longer there") : null,
        h("span", { class: "sub" }, itemDetail(it))),
      h("span", { class: "sz" }, ir ? fmtBytes(ir.size) : ""),
      h("span", { class: "pc" }, ir ? plural(ir.files, "file") : "")));
  });

  const kinds = r?.kinds || [];
  const kmax = kinds[0]?.size || 1;

  put(view,
    h("div", { class: "head" },
      h("div", { class: "head-text" },
        h("p", { class: "eyebrow-note" }, h("button", { type: "button", class: "textbtn", onclick: openOverview }, "All sections")),
        titleEl(s.name),
        h("p", { class: "summary" }, summary)),
      h("div", { class: "actions" },
        h("button", { type: "button", class: "btn primary", onclick: startMeasure, disabled: state.measure?.status === "running" }, r ? "Measure again" : "Measure"),
        h("button", { type: "button", class: "btn quiet", onclick: () => openEditor(s.id) }, "Change what's in it"),
        sectionRemoveControl(s))),
    r && kinds.length ? strataBand(kinds.map((k) => ({ id: k.kind, label: k.label, size: k.size })), r.size, { label: `What ${s.name} is made of` }) : null,
    h("p", { class: "yours" }, "Your section: you chose what's in it. It's a saved list, so nothing was moved or copied."),
    measureBar(),
    notes.length ? h("div", { class: "notes" }, notes) : null,
    h("h2", { class: "sec-h" }, "What you picked"),
    h("ul", { class: "rows" }, itemRows),
    kinds.length ? [
      h("h2", { class: "sec-h" }, "Kinds of file in it"),
      h("p", { class: "panel-intro" }, "Estimated from file names, the same way as everywhere else."),
      h("ul", { class: "rows" }, kinds.map((k) => h("li", {}, h("div", { class: "row" },
        h("span", { class: "nm" }, h("span", { class: `chip k-${k.kind}`, "aria-hidden": "true" }), k.label),
        h("span", { class: "bar", "aria-hidden": "true" }, h("i", { class: `k-${k.kind}`, style: { width: `${(k.size / kmax) * 100}%` } })),
        h("span", { class: "sz" }, fmtBytes(k.size)),
        h("span", { class: "pc" }, fmtShare(k.size, r.size)))))),
    ] : null,
    s.history?.length ? [h("h2", { class: "sec-h" }, "Size over time"), historyPanel(s.history, "measure")] : null,
  );
  restoreFocus();
}

function sectionRemoveControl(s) {
  if (!state.confirmRemove) {
    return h("button", { type: "button", class: "textbtn", "data-fk": "remove",
      onclick: () => { state.confirmRemove = true; state.focusKey = "remove-yes"; render(); } }, "Remove section");
  }
  return h("span", { class: "confirm" },
    "Remove this section from your list? Your files stay exactly where they are, and you can bring the section back later.",
    h("button", { type: "button", class: "btn quiet", "data-fk": "remove-yes", onclick: () => removeSection(s.id) }, "Remove section"),
    h("button", { type: "button", class: "textbtn", onclick: () => { state.confirmRemove = false; state.focusKey = "remove"; render(); } }, "Keep it"));
}

async function removeSection(id) {
  try {
    await api("/api/sections/remove", { method: "POST", body: { id } });
    await loadSections();
    announce("Section removed from the list. No files were touched.");
    openOverview();
  } catch (e) { showBanner(e.message); }
}

/* ---------------------------------------------------------------- editor + picker */

const itemKey = (it) => `${it.type}|${it.path}|${(it.only || []).join(",")}|${it.recursive === false ? 0 : 1}`;

async function openEditor(id, preset = null) {
  const s = id ? state.sections.find((x) => x.id === id) : null;
  const items = new Map();
  for (const it of (s?.items || preset?.items || [])) {
    const clean = { path: it.path, type: it.type, only: it.only || [], recursive: it.type === "folder" ? it.recursive !== false : false };
    items.set(itemKey(clean), clean);
  }
  state.editor = { id, name: s?.name || preset?.name || "", items, browse: null, places: [], loading: true, error: null, nameError: null };
  state.mode = "edit"; state.selected = null;
  state.focusKey = "sec-name";
  renderFolders(); renderSectionList(); render();
  try {
    state.editor.places = (await api("/api/places")).places;
    const start = preset?.items?.[0]?.path || s?.items?.[0]?.path;
    const startDir = start ? (preset?.items?.[0]?.type === "folder" || s?.items?.[0]?.type === "folder" ? start : parentPath(start)) : null;
    await browseTo(startDir || state.editor.places.find((p) => p.label === "Pictures")?.path || state.editor.places[0]?.path, false);
  } catch (e) {
    state.editor.error = e.message; state.editor.loading = false; render();
  }
}

async function browseTo(path, focus = true) {
  const ed = state.editor;
  if (!ed || !path) return;
  ed.loading = true; ed.error = null;
  if (focus) renderPicker();
  try {
    ed.browse = await api(`/api/browse?path=${encodeURIComponent(path)}`);
  } catch (e) {
    ed.error = e.message;
  }
  ed.loading = false;
  if (state.editor !== ed) return;
  if (focus) state.focusKey = "picker-title";
  render();
}

function toggleItem(it, on) {
  const ed = state.editor;
  const key = itemKey(it);
  if (on) ed.items.set(key, it); else ed.items.delete(key);
  renderTray();
  renderPickerChecks();
}

function isPicked(path, type) {
  for (const it of state.editor.items.values()) if (it.path === path && it.type === type && !(it.only || []).length && (type === "file" || it.recursive)) return true;
  return false;
}
function coveredBy(path) {
  // a picked folder (everything, including inner folders) that already contains this path
  for (const it of state.editor.items.values()) {
    if (it.type === "folder" && it.recursive && !(it.only || []).length && (path.startsWith(it.path + "/") || path.startsWith(it.path + "\\"))) return it;
  }
  return null;
}

function renderEditor() {
  const ed = state.editor;
  const view = $("#view");
  if (!ed) { openOverview(); return; }
  put(view,
    h("div", { class: "head" },
      h("div", { class: "head-text" },
        h("p", { class: "eyebrow-note" }, h("button", { type: "button", class: "textbtn", onclick: () => (ed.id ? openSection(ed.id) : openOverview()) }, "Cancel")),
        titleEl(ed.id ? "Change section" : "New section"),
        h("p", { class: "summary" }, "Pick folders and files below. The section is a saved list: nothing gets moved, copied or renamed."))),
    h("div", { class: "field" },
      h("label", { for: "sec-name-input" }, "Name"),
      h("input", { id: "sec-name-input", type: "text", value: ed.name, maxlength: "80", placeholder: "Function photos",
        "data-fk": "sec-name", "aria-invalid": ed.nameError ? "true" : null, "aria-describedby": ed.nameError ? "sec-name-err" : null,
        oninput: (e) => { ed.name = e.target.value; } }),
      ed.nameError ? h("p", { id: "sec-name-err", class: "field-error" }, ed.nameError) : null),
    h("div", { class: "editor" },
      h("section", { class: "picker", id: "picker", "aria-labelledby": "picker-title" }),
      h("aside", { class: "tray", id: "tray", "aria-label": "Picked so far" })),
  );
  renderPicker();
  renderTray();
  restoreFocus();
}

function renderPicker() {
  const ed = state.editor;
  const box = $("#picker");
  if (!box || !ed) return;
  const b = ed.browse;
  const placeBtns = h("div", { class: "places", role: "group", "aria-label": "Start from" },
    ed.places.map((p) => h("button", { type: "button", class: "place", "aria-pressed": String(b?.path === p.path),
      onclick: () => browseTo(p.path) }, p.label)));

  const parts = [h("h2", { class: "sec-h", id: "picker-title", tabindex: "-1", "data-fk": "picker-title" }, "Find what to include"), placeBtns];
  if (ed.error) parts.push(h("div", { class: "problem", role: "alert" }, h("p", {}, ed.error),
    b ? h("button", { type: "button", class: "btn quiet", onclick: () => browseTo(b.path) }, "Try again") : null));
  if (ed.loading && !b) parts.push(h("div", { class: "skeleton-list", "aria-hidden": "true" }, [1, 2, 3, 4, 5].map(() => h("div", { class: "sk sk-line" }))));
  if (b) {
    const crumbs = h("nav", { class: "where", "aria-label": "You are in" },
      b.crumbs.map((c, i) => [i ? h("span", { class: "sep", "aria-hidden": "true" }, "›") : null,
        i === b.crumbs.length - 1 ? h("strong", { "aria-current": "location" }, c.label)
          : h("button", { type: "button", class: "textbtn", onclick: () => browseTo(c.path) }, c.label)]));
    const parent = b.crumbs.length > 1 ? b.crumbs[b.crumbs.length - 2] : null;
    const cover = coveredBy(b.path);

    const quick = b.kindsHere.filter((k) => k.kind !== "other").slice(0, 4).map((k) => {
      const it = { path: b.path, type: "folder", only: [k.kind], recursive: false };
      const on = state.editor.items.has(itemKey(it));
      return h("label", { class: "quick" },
        h("input", { type: "checkbox", checked: on, onchange: (e) => toggleItem(it, e.target.checked) }),
        ` All ${plural(k.files, lower(k.label).replace(/ & .*/, "").replace(/s$/, "").replace(/ code$/, " file"))} here (${fmtBytes(k.size)})`);
    });
    const thisFolder = { path: b.path, type: "folder", only: [], recursive: true };

    const rows = h("ul", { class: "browse" });
    for (const e of b.entries) {
      if (e.type === "folder") {
        const it = { path: e.path, type: "folder", only: [], recursive: true };
        rows.append(h("li", { class: "b-row" },
          h("input", { type: "checkbox", id: `cb-${rows.children.length}`, checked: isPicked(e.path, "folder") || Boolean(coveredBy(e.path)),
            disabled: Boolean(coveredBy(e.path)), "aria-label": `Include everything in ${e.name}`, "data-path": e.path, "data-type": "folder",
            onchange: (ev) => toggleItem(it, ev.target.checked) }),
          h("button", { type: "button", class: "b-open", onclick: () => browseTo(e.path) },
            h("span", { class: "b-icon folder", "aria-hidden": "true" }),
            h("span", { class: "b-name" }, h("bdi", {}, e.name)),
            h("span", { class: "b-meta" }, e.package ? `Folder, counted as ${lower(e.package)}` : "Folder, open")),
        ));
      } else if (e.type === "file") {
        const it = { path: e.path, type: "file", only: [], recursive: false };
        const id = `cb-${rows.children.length}`;
        rows.append(h("li", { class: "b-row" },
          h("input", { type: "checkbox", id, checked: isPicked(e.path, "file") || Boolean(coveredBy(e.path)), disabled: Boolean(coveredBy(e.path)),
            "data-path": e.path, "data-type": "file", onchange: (ev) => toggleItem(it, ev.target.checked) }),
          h("label", { for: id, class: "b-open" },
            h("span", { class: `b-icon ${e.kind}`, "aria-hidden": "true" }),
            h("span", { class: "b-name" }, h("bdi", {}, e.name)),
            h("span", { class: "b-meta" }, `${e.kindLabel}, ${fmtBytes(e.size)}`))));
      } else {
        rows.append(h("li", { class: "b-row muted" }, h("span", { class: "b-pad" }),
          h("span", { class: "b-open" }, h("span", { class: "b-name" }, h("bdi", {}, e.name)), h("span", { class: "b-meta" }, "Shortcut, not followed"))));
      }
    }
    parts.push(
      crumbs,
      h("div", { class: "b-tools" },
        parent ? h("button", { type: "button", class: "btn quiet", onclick: () => browseTo(parent.path) }, `Back to ${parent.label}`) : null,
        cover ? h("p", { class: "hint" }, `Already included: you picked everything in ${baseName(cover.path)}.`)
          : h("label", { class: "quick strong" },
              h("input", { type: "checkbox", checked: isPicked(b.path, "folder"), onchange: (e) => toggleItem(thisFolder, e.target.checked) }),
              ` Everything in ${b.crumbs[b.crumbs.length - 1].label}, including the folders inside it`)),
      quick.length && !cover ? h("div", { class: "quicks" }, quick) : null,
      b.entries.length ? rows : h("p", { class: "panel-intro" }, "This folder is empty."),
      b.hiddenCount ? h("p", { class: "hint" }, `${fmtInt(b.hiddenCount)} more items aren't listed. To include them, pick this whole folder or one of the "All … here" options.`) : null,
      b.unreadable ? h("p", { class: "hint" }, `${plural(b.unreadable, "item")} here couldn't be read.`) : null,
      ed.loading ? h("p", { class: "hint", role: "status" }, "Opening…") : null,
    );
  }
  put(box, parts);
}

function renderPickerChecks() {
  // keep the visible checkboxes in step with the tray without rebuilding the list
  for (const cb of document.querySelectorAll("#picker input[data-path]")) {
    const cover = coveredBy(cb.dataset.path);
    cb.checked = Boolean(cover) || isPicked(cb.dataset.path, cb.dataset.type);
    cb.disabled = Boolean(cover);
  }
}

function renderTray() {
  const ed = state.editor;
  const box = $("#tray");
  if (!box || !ed) return;
  const items = [...ed.items.values()];
  const files = items.filter((i) => i.type === "file").length;
  const folders = items.length - files;
  const kindOptions = state.kinds.filter((k) => !["other"].includes(k.id));
  put(box,
    h("h2", { class: "sec-h" }, "Picked so far"),
    h("p", { class: "tray-count", role: "status" }, items.length
      ? `${plural(folders, "folder")} and ${plural(files, "file")}`
      : "Nothing yet. Tick folders or files on the left."),
    h("ul", { class: "tray-list" }, items.map((it) => {
      const key = itemKey(it);
      return h("li", {},
        h("div", { class: "t-text" }, h("strong", {}, itemSentence(it)), h("span", { class: "sub" }, itemDetail(it))),
        it.type === "folder" ? h("label", { class: "t-only" }, "Count ",
          h("select", { onchange: (e) => {
            const v = e.target.value;
            ed.items.delete(key);
            const next = { ...it, only: v ? [v] : [] };
            ed.items.set(itemKey(next), next);
            renderTray(); renderPickerChecks();
          } },
            h("option", { value: "", selected: !(it.only || []).length }, "every kind of file"),
            kindOptions.map((k) => h("option", { value: k.id, selected: (it.only || [])[0] === k.id }, `only ${lower(k.label)}`)))) : null,
        h("button", { type: "button", class: "textbtn", onclick: () => { ed.items.delete(key); renderTray(); renderPickerChecks(); } },
          h("span", {}, "Take out"), h("span", { class: "visually-hidden" }, ` ${itemSentence(it)}`)));
    })),
    h("details", { class: "limits" },
      h("summary", {}, "How sections work"),
      h("ul", {},
        h("li", {}, "A section is a list of places. Your files stay where they are."),
        h("li", {}, "Picked files are remembered by where they are. If you move or rename one, it drops out and the section says so."),
        h("li", {}, "Picking a folder includes anything added to it later."),
        h("li", {}, "A file picked twice, or sitting in two sections, is never counted twice in a total."),
        h("li", {}, `Up to ${fmtInt(2000)} picks per section. For more, pick the folder and choose one kind of file.`),
        h("li", {}, "You can pick from your Home folder and from folders you track."))),
    ed.saveError ? h("p", { class: "field-error", role: "alert" }, ed.saveError) : null,
    h("div", { class: "tray-actions" },
      h("button", { type: "button", class: "btn primary", "data-fk": "save-section", onclick: saveSection, disabled: ed.saving }, ed.id ? "Save changes" : "Save section"),
      h("button", { type: "button", class: "textbtn", onclick: () => (ed.id ? openSection(ed.id) : openOverview()) }, "Cancel")),
  );
}

async function saveSection() {
  const ed = state.editor;
  ed.nameError = null; ed.saveError = null;
  if (!ed.name.trim()) {
    ed.nameError = "Give the section a name, like Function photos.";
    state.focusKey = "sec-name";
    render();
    return;
  }
  if (!ed.items.size) { ed.saveError = "Pick at least one folder or file first."; renderTray(); return; }
  ed.saving = true; renderTray();
  try {
    const body = { name: ed.name, items: [...ed.items.values()] };
    if (ed.id) body.id = ed.id;
    const saved = await api("/api/sections", { method: "POST", body });
    state.editor = null;
    await loadSections();
    announce(`Saved ${saved.name}. Measuring it now.`);
    openSection(saved.id);
    startMeasure();
  } catch (e) {
    ed.saving = false;
    ed.saveError = e.message;
    renderTray();
  }
}
