import { $, api, demoBanner, h, themeButton, toast } from "./util.js";
import { chatPanel } from "./chat.js";
import { Viewer } from "./viewer.js";

const STATUS = { pending: "To review", accepted: "Accepted", edited: "Edited", rejected: "Rejected" };
const MARK = { pending: "○", accepted: "✓", edited: "✎", rejected: "✕" };
const FIXED = new Set(["data", "actuated"]);           // worked out by the extractor, not typed
const CALM = new Set(["confirmed by close-up", "added by reviewer"]);
const FILTERS = { all: "All rows", attention: "Needs attention", pending: "To review", accepted: "Accepted", edited: "Edited", rejected: "Rejected" };
const LOW = 0.7;

export async function review(root, runId) {
  const base = `/api/runs/${runId}`;
  let run = await api(base);
  let tab = Object.keys(run.titles).find(k => run.lists[k]?.length) || "instruments";
  let sel = null, place = 0, page = run.pages[0].page, showEmpty = false, busy = Promise.resolve();
  const view = { filter: "all", q: "", sort: null, dir: 1 };
  const undo = [];
  document.title = `${run.meta.source} · P&ID lists`;

  // ---------- layout ----------
  const stage = h("div", { class: "stage", tabindex: "-1" });
  const tip = h("div", { class: "tip", hidden: true });
  const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": "Lists" });
  const tools = h("div", { class: "tools" });
  const table = h("div", { class: "grid", tabindex: "0", "aria-label": "Rows" });
  const inspector = h("section", { class: "inspector", "aria-label": "Selected row" });
  const progress = h("div", { class: "progress" });
  const pageNav = h("div", { class: "pages" });
  const drawHint = h("div", { class: "hint", hidden: true }, "Draw a box around the missing item. Esc to cancel.");
  const zoom = h("div", { class: "zoom" },
    h("button", { type: "button", "aria-label": "Zoom in", title: "Zoom in (+)", onclick: () => viewer.zoomAt(1.5) }, "+"),
    h("button", { type: "button", "aria-label": "Zoom out", title: "Zoom out (-)", onclick: () => viewer.zoomAt(1 / 1.5) }, "−"),
    h("button", { type: "button", title: "Show the whole sheet (0)", onclick: () => viewer.fit() }, "Fit"));
  const left = h("div", { class: "left" }, stage, tip, zoom, pageNav, drawHint);
  const bar = h("div", { class: "splitter", role: "separator", tabindex: "0", "aria-orientation": "vertical", "aria-label": "Resize the drawing" });
  const right = h("div", { class: "right" }, tabs, tools, table, inspector);
  const split = h("div", { class: "split" }, left, bar, right);
  const help = h("dialog", { class: "help" }, h("h2", {}, "Keyboard"),
    h("dl", {}, ...[["↓ ↑ or J K", "Next or previous row"], ["A", "Accept and go to the next row"], ["R", "Reject and go to the next row"],
      ["E or Enter", "Edit the first cell. Tab moves to the next one, Enter saves"], ["U", "Undo the last change"], ["N", "Add a missing row"],
      ["/", "Search"], ["+  −  0", "Zoom in, zoom out, whole sheet"], ["?", "This help"]]
      .map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
    h("p", { class: "muted" }, "Double-click any cell to edit it. Changes are saved as you make them."),
    h("form", { method: "dialog" }, h("button", { class: "primary" }, "Close")));
  const listName = k => k === "equipment" ? "Equipment" : run.titles[k].replace(/ list$/, "s");
  const chat = chatPanel(base, {
    page: () => page,
    row: id => find(id)?.r,
    name: id => { const { r } = find(id), t = name(r); return t === "No tag" ? r.row_id : t; },
    column: (id, key) => Object.fromEntries(run.columns[find(id).list])[key] || key,
    listName,
    show: id => { tab = find(id).list; Object.assign(view, { filter: "all", q: "" }); select(id); },
    showBox: (p, box) => { if (p !== page) { page = p; showPage(); } viewer.focus(box); },
    applied: s => s.action === "missing" ? run.lists[s.list].some(r => r.added && (r[s.column] || "") === s.value && Math.abs(r.occurrences[0].box[0] - s.box[0]) < 1)
      : s.action === "reject" ? find(s.row_id).r.status === "rejected" : text(find(s.row_id).r[s.column]) === s.value,
    apply: s => s.action === "edit" ? change(s.row_id, { edits: { [s.column]: s.value } })
      : s.action === "reject" ? change(s.row_id, { status: "rejected" }) : addSuggested(s),
    hasCheck: f => run.findings.some(x => x.message === f.message),
    addCheck: f => queue(async () => {
      run = await api(`${base}/findings`, { method: "POST", body: { severity: f.severity, message: f.message, rows: f.rows } });
      render();
    }),
  });
  root.replaceChildren(h("div", { class: "review" },
    h("header", { class: "top" }, h("a", { href: "#/", class: "back" }, "All drawings"), h("h1", {}, run.meta.source), progress,
      chat.button,
      h("button", { class: "quiet", type: "button", onclick: () => help.showModal() }, "Keyboard"),
      themeButton(() => viewer.refreshColors()),
      h("a", { class: "button primary", href: `${base}/export.xlsx`, download: "" }, "Export to Excel")),
    run.meta.demo && demoBanner(), warnings(), h("div", { class: "body" }, split, chat.el), help));

  function warnings() {
    const bad = (run.meta.tiles || []).filter(t => t.error);
    return bad.length > 0 && h("div", { class: "demo", role: "alert" },
      h("strong", {}, `${bad.length} of ${run.meta.tiles.length} parts of the drawing were not read.`),
      " Rows will be missing there. Run the extraction again: parts already read are not paid for twice.");
  }

  const viewer = new Viewer(stage, {
    onPick: id => select(id, { zoom: false }),
    onDraw: addRow,
    onHover: (b, p) => {
      tip.hidden = !b;
      if (!b) return;
      tip.textContent = b.label;
      tip.style.transform = `translate(${Math.min(p[0] + 14, left.clientWidth - 180)}px, ${p[1] + 16}px)`;
    },
  });
  viewer.refreshColors();

  // ---------- data ----------
  const all = () => Object.entries(run.lists).flatMap(([list, rows]) => rows.map(r => ({ list, r })));
  const find = id => all().find(x => x.r.row_id === id);
  const name = r => r.tag || r.line_number || r.nozzle || r.reference || "No tag";
  const text = v => v == null ? "" : typeof v === "boolean" ? (v ? "Yes" : "No")
    : typeof v === "object" ? Object.entries(v).map(([k, x]) => `${k}: ${x}`).join("; ") : String(v);
  const worries = r => (r.flags || []).filter(f => !CALM.has(f));
  const attention = r => r.status === "pending" && ((r.confidence ?? 1) < LOW || worries(r).length > 0);

  function rows() {
    if (tab === "checks") return [];
    const q = view.q.toLowerCase();
    const out = run.lists[tab].filter(r =>
      (view.filter === "all" || (view.filter === "attention" ? attention(r) : r.status === view.filter)) &&
      (!q || run.columns[tab].some(([k]) => text(r[k]).toLowerCase().includes(q)) || r.row_id.toLowerCase().includes(q)));
    if (view.sort) {
      const val = r => text(r[view.sort]);
      out.sort((a, b) => view.dir * (!val(a) - !val(b) || val(a).localeCompare(val(b), undefined, { numeric: true })) || 0);
    }
    return out;
  }
  const columns = () => run.columns[tab].filter(([k], i) => showEmpty || i === 0 || run.lists[tab].some(r => text(r[k])));

  /** Send one change at a time, in order, so quick key presses cannot overtake each other. */
  function queue(work) {
    busy = busy.then(work).catch(e => toast(e.message, "error"));
    return busy;
  }
  const entryOf = r => r.entry || { status: "pending", edits: {}, note: null };

  function change(id, patch, { remember = true, after } = {}) {
    return queue(async () => {
      const prev = entryOf(find(id).r);
      const next = { ...prev, ...patch, edits: { ...prev.edits, ...patch.edits } };
      run = await api(`${base}/rows/${id}`, { method: "PUT", body: next });
      if (remember) undo.push({ id, prev });
      after?.();
      render();
    });
  }

  function judge(status) {
    if (!sel) return toast("Select a row first");
    const list = rows(), i = list.findIndex(r => r.row_id === sel), id = sel;
    const next = list[i + 1] || list[i - 1];
    change(id, { status }, { after: () => { if (i >= 0 && next && sel === id) select(next.row_id, { quiet: true }); } });
  }

  function undoLast() {
    const u = undo.pop();
    if (!u) return toast("Nothing to undo");
    queue(async () => {
      run = u.added ? await api(`${base}/rows/${u.id}`, { method: "DELETE" }) : await api(`${base}/rows/${u.id}`, { method: "PUT", body: u.prev });
      if (u.added) sel = null;
      else { const f = find(u.id); if (tab !== "checks") tab = f.list; sel = u.id; }
      render();
      if (sel) reveal(true);
      toast("Undone");
    });
  }

  function startAdding() {
    if (tab === "checks") return toast("Open the list you want to add a row to");
    viewer.setDrawing(true);
    drawHint.hidden = false;
  }
  function stopAdding() { viewer.setDrawing(false); drawHint.hidden = true; }

  function addRow(box) {
    stopAdding();
    queue(async () => {
      const res = await api(`${base}/rows`, { method: "POST", body: { list: tab, page, box } });
      run = res.run;
      undo.push({ id: res.row_id, added: true });
      Object.assign(view, { filter: "all", q: "" });
      sel = res.row_id; place = 0;
      render();
      editCell(sel, columns()[0][0]);
    });
  }

  function addSuggested(s) {
    return queue(async () => {
      const res = await api(`${base}/rows`, { method: "POST", body: { list: s.list, page: s.page, box: s.box } });
      run = s.value ? await api(`${base}/rows/${res.row_id}`, { method: "PUT", body: { status: "edited", edits: { [s.column]: s.value } } }) : res.run;
      undo.push({ id: res.row_id, added: true });
      tab = s.list; Object.assign(view, { filter: "all", q: "" });
      select(res.row_id);
    });
  }

  // ---------- selection ----------
  function select(id, { zoom = true, quiet = false } = {}) {
    sel = id; place = 0;
    const f = find(id);
    if (f && tab !== "checks" && f.list !== tab) tab = f.list;
    if (!quiet) render();
    reveal(zoom);
  }
  function reveal(zoomTo) {
    const f = find(sel);
    if (!f) return;
    const o = f.r.occurrences[place];
    if (o && o.page !== page) { page = o.page; showPage(); }
    if (o && zoomTo) viewer.focus(o.box);
    $(`[data-row="${sel}"]`, table)?.scrollIntoView({ block: "nearest" });
  }
  function step(d) {
    const list = rows();
    if (!list.length) return;
    const i = list.findIndex(r => r.row_id === sel);
    select(list[i < 0 ? 0 : Math.min(list.length - 1, Math.max(0, i + d))].row_id);
  }

  // ---------- editing ----------
  function editCell(id, key) {
    if (FIXED.has(key)) return toast("This column is worked out by the extractor");
    const td = $(`[data-row="${id}"] [data-col="${key}"]`, table);
    if (!td) return;
    const r = find(id).r, old = text(r[key]);
    const input = h("input", { class: "cell", value: old, "aria-label": td.dataset.title });
    let closed = false;
    const close = (save, move) => {
      if (closed) return;
      closed = true;
      const go = () => { if (move) editNext(id, key, move); else table.focus({ preventScroll: true }); };
      if (save && input.value.trim() !== old) change(id, { edits: { [key]: input.value } }).then(go);
      else { render(); go(); }
    };
    input.addEventListener("keydown", e => {
      e.stopPropagation();
      if (e.key === "Enter") close(true);
      else if (e.key === "Escape") close(false);
      else if (e.key === "Tab") { e.preventDefault(); close(true, e.shiftKey ? -1 : 1); }
    });
    input.addEventListener("blur", () => close(true));
    td.replaceChildren(input);
    input.focus();
    input.select();
    td.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  function editNext(id, key, d) {
    const cols = columns().map(c => c[0]).filter(k => !FIXED.has(k)), next = cols[cols.indexOf(key) + d];
    if (next) editCell(id, next); else table.focus();
  }

  // ---------- drawing the screen ----------
  function render() {
    const total = all(), done = total.filter(x => x.r.status !== "pending").length;
    progress.replaceChildren(h("progress", { max: total.length || 1, value: done, "aria-label": "Rows reviewed" }),
      h("span", {}, `${done} of ${total.length} reviewed`));
    renderTabs();
    renderTools();
    if (tab === "checks") renderChecks(); else renderTable();
    renderInspector();
    renderBoxes();
    chat.refresh();
  }

  function renderTabs() {
    const entries = [...Object.keys(run.titles).map(k => [k, listName(k), run.lists[k].length]), ["checks", "Checks", run.findings.length]];
    tabs.replaceChildren(...entries.map(([k, t, n]) => h("button", { role: "tab", type: "button", "aria-selected": String(k === tab), onclick: () => {
      tab = k; sel = null; Object.assign(view, { sort: null, filter: "all", q: "" }); table.scrollTop = table.scrollLeft = 0; render();
    } }, t, h("span", { class: "count" }, String(n)))));
  }

  function renderTools() {
    if (tab === "checks") {
      tools.replaceChildren(h("p", { class: "muted" }, "Rules checked against your corrected rows. Click one to see it on the drawing."));
      return;
    }
    const n = k => run.lists[tab].filter(r => k === "all" || (k === "attention" ? attention(r) : r.status === k)).length;
    let q = $("input[type=search]", tools);
    if (!q) {      // keep the same box between renders, so typing is not interrupted
      q = h("input", { type: "search", placeholder: "Search", "aria-label": "Search rows", oninput: () => { view.q = q.value; render(); } });
    }
    if (q.value !== view.q) q.value = view.q;
    const focused = document.activeElement === q, caret = q.selectionStart;
    tools.replaceChildren(q,
      h("select", { "aria-label": "Show", onchange: e => { view.filter = e.target.value; render(); } },
        ...Object.entries(FILTERS).map(([k, t]) => h("option", { value: k, selected: view.filter === k }, `${t} (${n(k)})`))),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: showEmpty, onchange: e => { showEmpty = e.target.checked; render(); } }), "Empty columns"),
      h("button", { type: "button", title: "Add a missing row (N)", onclick: startAdding }, "Add row"),
      h("button", { type: "button", title: "Undo (U)", disabled: !undo.length, onclick: undoLast }, "Undo"));
    if (focused) { q.focus(); q.setSelectionRange(caret, caret); }
  }

  function renderTable() {
    const list = rows(), cols = columns();
    const keep = [table.scrollTop, table.scrollLeft];
    const sorter = (k, t) => h("th", { scope: "col", "aria-sort": view.sort === k ? (view.dir > 0 ? "ascending" : "descending") : "none" },
      h("button", { type: "button", onclick: () => {
        if (view.sort === k) view.dir = -view.dir; else Object.assign(view, { sort: k, dir: 1 });
        render();
      } }, t, view.sort === k ? (view.dir > 0 ? " ↑" : " ↓") : ""));
    table.replaceChildren(h("table", {},
      h("thead", {}, h("tr", {}, h("th", { class: "st" }, h("span", { class: "sr" }, "Status")), ...cols.map(([k, t]) => sorter(k, t)), sorter("confidence", "Confidence"))),
      h("tbody", {}, ...list.map(r => {
        const low = r.confidence != null && r.confidence < LOW;
        return h("tr", { "data-row": r.row_id, class: r.status + (r.row_id === sel ? " sel" : ""), "aria-selected": String(r.row_id === sel),
          onclick: () => { if (r.row_id !== sel) select(r.row_id); else reveal(true); } },
        h("td", { class: "st", title: STATUS[r.status] }, h("span", { "aria-hidden": "true" }, MARK[r.status]), h("span", { class: "sr" }, STATUS[r.status])),
        ...cols.map(([k, t], i) => h("td", { "data-col": k, "data-title": t, class: (i === 0 ? "key" : "") + (k in r.original ? " changed" : traced(r, k)?.value ? " traced" : ""),
          title: k in r.original ? `Before your edit: ${text(r.original[k]) || "(blank)"}` : traceNote(r, k), ondblclick: () => editCell(r.row_id, k) },
        text(r[k]) || (i === 0 ? h("span", { class: "muted" }, "No tag") : ""))),
        h("td", { class: "conf" + (low ? " low" : "") }, r.confidence == null ? "" : `${Math.round(r.confidence * 100)}%`,
          attention(r) && h("span", { class: "warn", title: worries(r).join("; ") || "Low confidence" }, " Check")));
      }))),
    ...(list.length ? [] : [h("p", { class: "empty" }, run.lists[tab].length ? "No rows match. Clear the search or choose All rows." : "Nothing was found for this list. Use Add row to add items by hand.")]));
    [table.scrollTop, table.scrollLeft] = keep;
  }

  function renderChecks() {
    const word = { warning: "Warning", info: "Note", error: "Error" };
    table.replaceChildren(run.findings.length ? h("ul", { class: "checks" }, ...run.findings.map(f => h("li", { class: f.severity },
      h("button", { type: "button", class: "finding", onclick: () => { if (find(f.rows[0])) select(f.rows[0]); } },
        h("span", { class: "sev" }, word[f.severity] || f.severity), h("span", {}, f.message)),
      h("div", { class: "chips" }, ...f.rows.map(id => find(id)).filter(Boolean).map(({ list, r }) =>
        h("button", { type: "button", title: "Open this row in its list", onclick: () => { tab = list; Object.assign(view, { filter: "all", q: "" }); select(r.row_id); } }, name(r))),
        f.id && h("button", { type: "button", class: "dismiss", onclick: () => queue(async () => {
          run = await api(`${base}/findings/${f.id}`, { method: "DELETE" });
          render();
        }) }, "Dismiss")))))
      : h("p", { class: "empty" }, "No problems found by the rules."));
  }

  function renderInspector() {
    const f = sel && find(sel);
    if (!f) {
      inspector.replaceChildren(h("p", { class: "muted" }, "Select a row, or a highlight on the drawing, to check it."));
      return;
    }
    const { r } = f, o = r.occurrences[place] || r.occurrences[0], n = r.occurrences.length;
    const src = o && `${base}/pages/${o.page}/crop?` + new URLSearchParams(o.box.map((v, i) => [["x0", "y0", "x1", "y1"][i], v]));
    const old = $("img", inspector);
    const img = old?.dataset.src === src ? old : h("img", { src, "data-src": src, alt: `Close-up of ${name(r)} on the drawing` });
    const go = d => { place = (place + d + n) % n; renderInspector(); reveal(true); };
    const facts = [[STATUS[r.status], r.status], r.confidence != null && [`${Math.round(r.confidence * 100)}% confident`, r.confidence < LOW ? "low" : ""],
      o && [{ vector: "Exact symbol outline", model: "Position estimated by the model", reviewer: "Placed by reviewer" }[o.located_by] || "", ""]].filter(Boolean);
    const cols = run.columns[f.list].map(c => c[0]);
    const note = h("input", { type: "text", value: r.review_note || "", placeholder: "Note for this row", "aria-label": "Note for this row",
      onchange: () => change(r.row_id, { note: note.value }) });
    inspector.replaceChildren(
      h("div", { class: "crop" }, o && img),
      h("div", { class: "detail" },
        h("h2", {}, name(r), h("small", {}, r.description || r.valve_type || r.service || "")),
        h("p", { class: "facts-line" }, ...facts.map(([t, c]) => h("span", { class: c }, t))),
        worries(r).length > 0 && h("p", { class: "flags" }, worries(r).join(". ")),
        Object.keys(r.original).length > 0 && h("p", { class: "was" }, "Before your edit: ",
          Object.entries(r.original).sort((a, b) => cols.indexOf(a[0]) - cols.indexOf(b[0])).slice(0, 3)
            .map(([k, v]) => `${Object.fromEntries(run.columns[f.list])[k]} ${text(v) || "(blank)"}`).join(", ")),
        traces(r, f.list),
        n > 1 && h("p", { class: "places" }, h("button", { type: "button", "aria-label": "Previous place", onclick: () => go(-1) }, "‹"),
          ` Place ${place + 1} of ${n} `, h("button", { type: "button", "aria-label": "Next place", onclick: () => go(1) }, "›")),
        note,
        h("div", { class: "actions" },
          h("button", { type: "button", class: "ok", title: "Accept (A)", onclick: () => judge("accepted") }, "Accept"),
          h("button", { type: "button", class: "no", title: "Reject (R)", onclick: () => judge("rejected") }, "Reject"),
          r.status !== "pending" && !r.added && h("button", { type: "button", onclick: () => queue(async () => {
            const prev = entryOf(r);
            run = await api(`${base}/rows/${r.row_id}`, { method: "PUT", body: { status: "pending", edits: {}, note: prev.note } });
            undo.push({ id: r.row_id, prev });
            render();
          }) }, "Reset"))));
  }

  const traced = (r, k) => k in r.original ? null : r.trace?.[k];
  function traceNote(r, k) {
    const t = traced(r, k);
    return t && (t.value ? `Traced along the pipe, ${Math.round(t.confidence * 100)}% sure: ${t.how}` : text(r[k]) ? t.how : `Left blank: ${t.how}`);
  }
  function traces(r, list) {
    const keys = run.columns[list].filter(([k]) => traced(r, k));
    const groups = new Map();       // columns with the same explanation share a line
    for (const [k, t] of keys) groups.set(traceNote(r, k), [...(groups.get(traceNote(r, k)) || []), t]);
    return groups.size > 0 && h("ul", { class: "trace" }, ...[...groups].map(([why, names]) => h("li", {}, h("b", {}, names.join(" and ")), ` ${why}`)));
  }

  function renderBoxes() {
    const wanted = tab === "checks"
      ? [...new Set(run.findings.flatMap(f => f.rows))].map(find).filter(Boolean).map(x => x.r) : rows();
    const chosen = sel && find(sel)?.r;
    if (chosen && !wanted.includes(chosen)) wanted.push(chosen);
    viewer.setBoxes(wanted.flatMap(r => r.occurrences.filter(o => o.page === page)
      .map(o => ({ id: r.row_id, box: o.box, status: r.status, label: `${name(r)} · ${STATUS[r.status]}` }))), sel,
      Object.values(chosen?.trace || {}).filter(t => t.page === page).flatMap(t => t.path));
  }

  function showPage() {
    const p = run.pages.find(x => x.page === page);
    viewer.setPage(p, (l, x, y) => `${base}/pages/${page}/tiles/${l}/${x}/${y}?v=${encodeURIComponent(run.meta.created)}`);
    pageNav.hidden = run.pages.length < 2;
    pageNav.replaceChildren(h("select", { "aria-label": "Page", onchange: e => { page = +e.target.value; showPage(); } },
      ...run.pages.map(x => h("option", { value: String(x.page), selected: x.page === page }, `Page ${x.page + 1}`))));
    renderBoxes();
  }

  // ---------- resizing ----------
  const setSplit = pct => {
    const v = Math.min(75, Math.max(25, pct));
    split.style.setProperty("--left", v + "%");
    bar.setAttribute("aria-valuenow", String(Math.round(v)));
    localStorage.setItem("split", v);
  };
  setSplit(parseFloat(localStorage.getItem("split")) || 54);
  bar.addEventListener("pointerdown", e => { bar.setPointerCapture(e.pointerId); e.preventDefault(); });
  bar.addEventListener("pointermove", e => {
    if (!bar.hasPointerCapture(e.pointerId)) return;
    const r = split.getBoundingClientRect();
    setSplit((e.clientX - r.left) / r.width * 100);
  });
  bar.addEventListener("keydown", e => {
    const d = { ArrowLeft: -3, ArrowRight: 3 }[e.key];
    if (d) { e.preventDefault(); e.stopPropagation(); setSplit(parseFloat(split.style.getPropertyValue("--left")) + d); }
  });

  // ---------- keyboard ----------
  function keys(e) {
    if (e.ctrlKey || e.metaKey || e.altKey || help.open) return;
    if (e.key === "Escape") { stopAdding(); if (document.activeElement?.type === "search") table.focus(); return; }
    if (e.target.matches("input:not([type=checkbox]), select, textarea")) return;
    const onButton = e.target.matches("button, a");
    const act = {
      ArrowDown: () => step(1), j: () => step(1), ArrowUp: () => step(-1), k: () => step(-1),
      a: () => judge("accepted"), r: () => judge("rejected"), u: undoLast, n: startAdding,
      e: () => sel && tab !== "checks" && editCell(sel, columns()[0][0]),
      Enter: () => sel && tab !== "checks" && editCell(sel, columns()[0][0]),
      "/": () => $("input[type=search]", tools)?.focus(), "?": () => help.showModal(),
      "+": () => viewer.zoomAt(1.5), "=": () => viewer.zoomAt(1.5), "-": () => viewer.zoomAt(1 / 1.5), 0: () => viewer.fit(),
    }[e.key.length === 1 ? e.key.toLowerCase() : e.key];
    if (!act || (onButton && e.key === "Enter")) return;
    e.preventDefault();
    act();
  }
  addEventListener("keydown", keys);

  showPage();
  render();
  return () => { removeEventListener("keydown", keys); chat.close(); viewer.destroy(); };
}
