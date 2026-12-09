/* Mendel workbench frontend: plain JS, no build step.
 *
 * The server owns the notebook. We send cell-level ops over a websocket and
 * apply ops/snapshots it broadcasts (from other tabs, the agent's REST calls,
 * kernel outputs, or merged file edits).
 */
(() => {
  "use strict";

  // ---------------- state ----------------
  const S = {
    ws: null,
    client: null,
    connected: false,
    notebooks: [],
    path: null,          // open notebook path
    cells: [],           // nbformat cells (server truth + our local edits)
    conflicts: {},       // cell id -> agent's version we didn't apply
    views: new Map(),    // cell id -> view {el, cm, ...}
    exec: {},            // cell id -> "queued" | "running"
    selected: null,      // selected cell id
    mode: "command",     // "command" | "edit"
    kernel: "none",
    pendingShow: null,   // {path, cell} to reveal after the next snapshot
    datasets: [],        // dataset cards (from /api/datasets)
    unregistered: [],    // data files under datasets/ with no card
    dataset: null,       // open dataset card path
    lastNotebook: null,  // where "Load in notebook" puts its cell
    dirty: false,
  };
  const pendingEdits = new Map(); // cell id -> timer
  const $ = (sel, el = document) => el.querySelector(sel);
  const nbEl = $("#notebook");
  const ansi = new AnsiUp();
  ansi.use_classes = false;

  // ---------------- helpers ----------------
  const uid = () => Array.from(crypto.getRandomValues(new Uint8Array(4)), b => b.toString(16).padStart(2, "0")).join("");
  const text = v => Array.isArray(v) ? v.join("") : (v ?? "");
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const idx = id => S.cells.findIndex(c => c.id === id);
  const cellById = id => S.cells.find(c => c.id === id);

  function toast(msg, ms = 3500) {
    const t = $("#toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => (t.hidden = true), ms);
  }

  function setSave(state) {
    $("#savestate").textContent = { saved: "saved", unsaved: "editing…", "": "" }[state] ?? state;
  }

  // ---------------- websocket ----------------
  function connect() {
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    S.ws = ws;
    ws.onopen = () => {
      S.connected = true;
      $("#conn").className = "conn up";
      $("#conn").title = "connected";
      loadList();
      loadDatasets();
      if (S.path) send({ type: "open", path: S.path });
    };
    ws.onclose = () => {
      S.connected = false;
      $("#conn").className = "conn down";
      $("#conn").title = "disconnected: reconnecting…";
      setTimeout(connect, 1000);
    };
    ws.onmessage = ev => handle(JSON.parse(ev.data));
  }

  function send(msg) {
    if (S.ws && S.ws.readyState === WebSocket.OPEN) S.ws.send(JSON.stringify(msg));
    else if (S.ws?.readyState !== WebSocket.CONNECTING) toast("Not connected to the workbench server");
  }

  function sendOp(op) {
    S.dirty = true;
    setSave("unsaved");
    send({ type: "op", path: S.path, op });
  }

  function handle(m) {
    switch (m.type) {
      case "hello": S.client = m.client; break;
      case "notebooks": loadList(); break;
      case "snapshot":
        if (m.path !== S.path) return;
        S.conflicts = m.conflicts || {};
        if (m.kernel) { setKernel(m.kernel.status); applyKernelState(m.kernel); }
        syncAll(m.notebook.cells);
        if (S.pendingShow && S.pendingShow.path === m.path) { reveal(S.pendingShow.cell); S.pendingShow = null; }
        break;
      case "op":
        if (m.path !== S.path || (m.origin && m.origin === S.client)) return;
        applyOp(m.op);
        break;
      case "saved": if (m.path === S.path) { S.dirty = false; setSave("saved"); } break;
      case "kernel": if (m.path === S.path) setKernel(m.status); break;
      case "exec":
        if (m.path !== S.path) return;
        if (m.state === "idle") delete S.exec[m.id]; else S.exec[m.id] = m.state;
        renderPrompt(m.id);
        break;
      case "conflicts":
        if (m.path !== S.path) return;
        S.conflicts = m.conflicts || {};
        S.views.forEach((_, id) => renderConflict(id));
        if (Object.keys(S.conflicts).length) toast("The agent suggested a change to a cell you're editing");
        break;
      case "show": show(m.path, m.cell); break;
      case "datasets": loadDatasets(); break;
      case "show_dataset": location.hash = "#dataset/" + m.path; break;
      case "created": location.hash = "#/" + m.path; break;
      case "deleted":
        if (m.path === S.path) { location.hash = ""; closeNotebook(); toast(`${m.path} was deleted`); }
        break;
      case "error": toast(m.message); break;
    }
  }

  // ---------------- notebook list ----------------
  async function loadList() {
    try {
      const r = await fetch("/api/notebooks");
      S.notebooks = (await r.json()).notebooks;
    } catch { return; }
    renderList();
  }

  function renderList() {
    const nav = $("#nblist");
    nav.innerHTML = "";
    if (!S.notebooks.length) { nav.innerHTML = '<div class="none">No notebooks yet.</div>'; return; }
    let lastDir = null;
    for (const nb of S.notebooks) {
      const parts = nb.path.split("/");
      const name = parts.pop();
      const dir = parts.join("/");
      if (dir !== lastDir && dir) {
        const f = document.createElement("div");
        f.className = "folder";
        f.textContent = dir + "/";
        nav.appendChild(f);
      }
      lastDir = dir;
      const a = document.createElement("a");
      a.className = "item" + (nb.path === S.path ? " active" : "");
      a.href = "#/" + nb.path;
      a.title = nb.path;
      a.innerHTML = `<span class="name">${esc(name)}</span><button class="del" title="Delete notebook">×</button>`;
      $(".del", a).onclick = e => {
        e.preventDefault(); e.stopPropagation();
        if (confirm(`Delete ${nb.path}? This removes the file.`)) send({ type: "delete", path: nb.path });
      };
      nav.appendChild(a);
    }
  }

  $("#new-nb").onclick = () => {
    let name = prompt("New notebook name (folders allowed, e.g. analysis/qc.ipynb):", "untitled.ipynb");
    if (!name) return;
    name = name.trim();
    if (!name.endsWith(".ipynb")) name += ".ipynb";
    send({ type: "create", path: name });
  };

  // ---------------- datasets ----------------
  const STATUS_LABEL = { requested: "requested", fetching: "fetching", available: "available", failed: "failed",
    withdrawn: "withdrawn", todo: "to induct", invalid: "invalid" };
  const fmtBytes = n => {
    if (n == null) return "";
    const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return i ? `${n.toFixed(1)} ${u[i]}` : `${n} B`;
  };

  async function loadDatasets() {
    try {
      const r = await fetch("/api/datasets");
      const d = await r.json();
      S.datasets = d.cards || []; S.unregistered = d.unregistered || [];
    } catch { return; }
    renderDatasets();
    if (S.dataset) renderDataset(S.dataset);
  }

  function dsItem(c) {
    const a = document.createElement("a");
    const warn = c.problems.length && c.status !== "todo";
    a.className = "item ds" + (c.path === S.dataset ? " active" : "");
    a.href = "#dataset/" + c.path;
    a.title = c.path + (c.problems.length ? "\n" + c.problems.join("\n") : "");
    a.innerHTML = `<span class="name">${esc(c.title)}</span>` +
      (warn ? '<span class="warndot" title="has problems"></span>' : "") +
      `<span class="badge s-${esc(c.status)}">${esc(STATUS_LABEL[c.status] || c.status)}</span>`;
    return a;
  }

  function renderDatasets() {
    const nav = $("#dslist");
    nav.innerHTML = "";
    const todo = S.datasets.filter(c => c.status === "todo");
    const rest = S.datasets.filter(c => c.status !== "todo");
    $("#ds-count").textContent = S.datasets.length ? String(S.datasets.length) : "";
    if (!S.datasets.length && !S.unregistered.length) {
      nav.innerHTML = '<div class="none">No datasets yet. Give the agent some data, or ask it to fetch some.</div>';
      return;
    }
    const folder = label => { const f = document.createElement("div"); f.className = "folder"; f.textContent = label; nav.appendChild(f); };
    if (todo.length) { folder("To induct"); todo.forEach(c => nav.appendChild(dsItem(c))); }
    let lastDir = null;
    for (const c of rest) {
      const parts = c.path.split("/"); parts.pop();
      if (parts.length && parts[parts.length - 1] && c.path.endsWith("/dataset.md")) parts.pop();
      const dir = parts.join("/");
      if (dir !== lastDir && dir && dir !== "datasets") folder(dir.replace(/^datasets\//, "") + "/");
      lastDir = dir;
      nav.appendChild(dsItem(c));
    }
    if (S.unregistered.length) {
      const u = document.createElement("div");
      u.className = "none unreg";
      u.title = S.unregistered.join("\n");
      u.textContent = `${S.unregistered.length} unregistered file${S.unregistered.length > 1 ? "s" : ""} in datasets/`;
      nav.appendChild(u);
    }
  }

  function openDataset(path) {
    if (S.path) { flushAllEdits(); closeNotebook(); }
    S.dataset = path;
    nbEl.hidden = true;
    $("#dsview").hidden = false;
    $("#nbtitle").textContent = path;
    renderDatasets();
    renderDataset(path);
  }

  function closeDataset() {
    if (!S.dataset) return;
    S.dataset = null;
    $("#dsview").hidden = true;
    $("#dsview").innerHTML = "";
    nbEl.hidden = false;
    $("#nbtitle").textContent = "";
    renderDatasets();
  }

  async function renderDataset(path) {
    const view = $("#dsview");
    let c;
    try {
      const r = await fetch("/api/datasets/" + path.split("/").map(encodeURIComponent).join("/"));
      if (!r.ok) { view.innerHTML = `<div class="empty"><h2>Dataset not found</h2><p>${esc(path)}</p></div>`; return; }
      c = await r.json();
    } catch { return; }
    if (S.dataset !== path) return;
    const m = c.meta || {}, src = m.source || {};
    const link = u => /^https?:\/\//.test(u) ? `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(u)}</a>` : esc(u);
    const row = (k, v) => v ? `<tr><th>${k}</th><td>${v}</td></tr>` : "";
    const val = v => Array.isArray(v) ? v.map(esc).join(", ") : esc(typeof v === "object" ? JSON.stringify(v) : v);
    const files = c.files.slice(0, 200).map(f =>
      `<li><button class="filebtn" data-file="${esc(f.path)}">${esc(f.path.replace(/^datasets\//, ""))}</button><span class="size">${fmtBytes(f.bytes)}</span></li>`).join("") +
      (c.files.length > 200 ? `<li class="more">… and ${c.files.length - 200} more</li>` : "") +
      c.remote.map(u => `<li>${link(u)} <span class="size">remote</span></li>`).join("");
    view.innerHTML = `
      <div class="ds-card">
        <div class="ds-top">
          <h1>${esc(c.title)}</h1>
          <span class="badge s-${esc(c.status)}">${esc(STATUS_LABEL[c.status] || c.status)}</span>
          <span class="grow"></span>
          <button class="btn" id="ds-load" ${c.files.length ? "" : "disabled"}
            title="Insert a cell that loads this data">Load in ${esc(S.lastNotebook ? S.lastNotebook.split("/").pop() : "notebook")}</button>
        </div>
        <div class="ds-path">${esc(c.path)} · id <code>${esc(c.id)}</code></div>
        ${c.problems.length ? `<div class="ds-problems"><b>${c.status === "todo" ? "To do" : "Problems"}</b><ul>${c.problems.map(p => `<li>${esc(p)}</li>`).join("")}</ul></div>` : ""}
        <table class="ds-meta">
          ${row("Kind", esc(m.kind || ""))}
          ${row("Source", [src.type && esc(src.type), src.provider && esc(src.provider), src.url && link(src.url)].filter(Boolean).join(" · "))}
          ${row("Query", src.query && `<code>${esc(src.query)}</code>`)}
          ${row("Version", src.version && esc(src.version))}
          ${row("Citation", src.citation && esc(src.citation))}
          ${row("DOI", src.doi && link(String(src.doi).startsWith("http") ? src.doi : "https://doi.org/" + src.doi))}
          ${row("License", src.license && esc(src.license))}
          ${row("Fetched by", src.method && `<code>${esc(src.method)}</code>`)}
          ${row("Added by", esc(m.added_by || ""))}
          ${row("Added", esc(m.added_at || ""))}
          ${row("Accessed", esc(m.accessed_at || ""))}
          ${row("Storage", esc(m.storage || ""))}
          ${row("Derived from", m.derived_from && m.derived_from.length && val(m.derived_from))}
          ${row("Sensitivity", m.sensitivity && m.sensitivity !== "public" && `<b>${esc(m.sensitivity)}</b>`)}
          ${row("Tags", m.tags && m.tags.length && val(m.tags))}
        </table>
        <h3>Files <span class="size">${c.files.length} local · ${fmtBytes(c.bytes)}</span></h3>
        <ul class="ds-files">${files || '<li class="more">none</li>'}</ul>
        <div id="ds-preview" class="ds-preview"></div>
        <div class="ds-body md">${DOMPurify.sanitize(marked.parse(c.body || ""))}</div>
      </div>`;
    view.querySelectorAll(".filebtn").forEach(b => (b.onclick = () => showPreview(c, b.dataset.file)));
    $("#ds-load").onclick = () => loadInNotebook(c);
    if (c.files.length) showPreview(c, c.files[0].path);
  }

  async function showPreview(c, file) {
    const box = $("#ds-preview");
    $("#dsview").querySelectorAll(".filebtn").forEach(b => b.classList.toggle("on", b.dataset.file === file));
    box.innerHTML = '<div class="more">loading preview…</div>';
    let p;
    try {
      const r = await fetch(`/api/datasets/${c.path.split("/").map(encodeURIComponent).join("/")}/preview?file=${encodeURIComponent(file)}`);
      p = await r.json();
    } catch { box.innerHTML = ""; return; }
    const head = `<div class="pv-title">${esc(file.split("/").pop())}</div>`;
    if (p.kind === "table") {
      box.innerHTML = head + `<div class="pv-scroll"><table><thead><tr>${p.header.map(h => `<th>${esc(h)}</th>`).join("")}</tr></thead>` +
        `<tbody>${p.rows.map(r => `<tr>${r.map(v => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    } else if (p.kind === "text") {
      box.innerHTML = head + `<pre>${esc(p.text)}</pre>`;
    } else {
      box.innerHTML = head + `<div class="more">${esc(p.note || "no preview")}</div>`;
    }
  }

  function loadSnippet(file, nbPath) {
    const rel = file;  // kernels run in the project root, so project-relative paths work from any notebook
    const ext = (file.match(/\.[^.\/]+$/) || [""])[0].toLowerCase();
    const q = JSON.stringify(rel);
    if ([".csv", ".txt"].includes(ext)) return `import pandas as pd\ndf = pd.read_csv(${q})\ndf.head()`;
    if (ext === ".tsv") return `import pandas as pd\ndf = pd.read_csv(${q}, sep="\\t")\ndf.head()`;
    if ([".xlsx", ".xls"].includes(ext)) return `import pandas as pd\ndf = pd.read_excel(${q})\ndf.head()`;
    if (ext === ".parquet") return `import pandas as pd\ndf = pd.read_parquet(${q})\ndf.head()`;
    if ([".json", ".geojson"].includes(ext)) return `import json\nwith open(${q}) as f:\n    data = json.load(f)`;
    if ([".nc", ".nc4", ".h5", ".hdf5"].includes(ext)) return `import xarray as xr\nds = xr.open_dataset(${q})\nds`;
    return `path = ${q}`;
  }

  async function loadInNotebook(c) {
    const nb = S.lastNotebook;
    if (!nb) { toast("Open a notebook first, then come back to load this dataset into it"); return; }
    const file = $("#dsview .filebtn.on")?.dataset.file || c.files[0].path;
    const source = `# dataset: ${c.id} (${c.path})\n` + loadSnippet(file, nb);
    const r = await fetch(`/api/notebooks/${nb.split("/").map(encodeURIComponent).join("/")}/cells`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ source }) });
    if (!r.ok) { toast("Couldn't add the cell: " + ((await r.json()).error || r.status)); return; }
    const cell = (await r.json()).cell;
    S.pendingShow = { path: nb, cell: cell.id };
    location.hash = "#/" + nb;
  }

  // ---------------- open / close ----------------
  function openNotebook(path) {
    if (S.path === path) return;
    closeDataset();
    S.lastNotebook = path;
    flushAllEdits();
    closeNotebook();
    S.path = path;
    $("#nbtitle").textContent = path;
    $("#toolbar").hidden = false;
    nbEl.innerHTML = '<div class="empty"><p>Loading…</p></div>';
    renderList();
    send({ type: "open", path });
  }

  function closeNotebook() {
    S.views.forEach(v => v.el.remove());
    S.views.clear();
    S.cells = []; S.exec = {}; S.conflicts = {};
    S.selected = null; S.mode = "command"; S.path = null;
    $("#nbtitle").textContent = "";
    $("#toolbar").hidden = true;
    setSave("");
    setKernel("none");
    nbEl.innerHTML = '<div class="empty"><h2>No notebook open</h2><p>Pick one on the left, or create a new one.</p></div>';
    renderList();
  }

  function routeFromHash() {
    const h = decodeURIComponent(location.hash);
    if (h.startsWith("#dataset/")) { openDataset(h.slice("#dataset/".length)); return; }
    closeDataset();
    const p = h.replace(/^#\/?/, "");
    if (p) openNotebook(p); else if (S.path) closeNotebook();
  }
  window.addEventListener("hashchange", routeFromHash);

  function show(path, cellId) {
    if (path !== S.path) {
      S.pendingShow = { path, cell: cellId };
      location.hash = "#/" + path;
    } else if (cellId) reveal(cellId);
  }

  function reveal(cellId) {
    const v = S.views.get(cellId);
    if (!v) return;
    select(cellId);
    v.el.scrollIntoView({ block: "center", behavior: "smooth" });
    v.el.classList.remove("flash"); void v.el.offsetWidth; v.el.classList.add("flash");
  }

  // ---------------- kernel ----------------
  function setKernel(status) {
    S.kernel = status;
    const k = $("#kernel");
    k.className = "kernel " + status;
    $(".label", k).textContent = { none: "no kernel", idle: "Python · idle", busy: "Python · busy",
      starting: "starting kernel…", restarting: "restarting…" }[status] || status;
  }

  function applyKernelState(k) {
    S.exec = {};
    if (k.running) S.exec[k.running] = "running";
    (k.queued || []).forEach(id => (S.exec[id] = "queued"));
  }

  // ---------------- rendering ----------------
  function syncAll(cells) {
    if (nbEl.querySelector(".empty")) nbEl.innerHTML = "";
    const keep = new Set(cells.map(c => c.id));
    for (const [id, v] of S.views) if (!keep.has(id)) { v.el.remove(); S.views.delete(id); }
    S.cells = cells;
    cells.forEach((c, i) => {
      let v = S.views.get(c.id);
      if (!v) v = buildView(c);
      else updateView(v, c);
      if (nbEl.children[i] !== v.el) nbEl.insertBefore(v.el, nbEl.children[i] || null);
    });
    if (!S.selected || !S.views.has(S.selected)) select(cells[0]?.id);
    if (!S.dirty) setSave("saved");
  }

  function buildView(cell) {
    const el = document.createElement("div");
    el.dataset.id = cell.id;
    el.innerHTML = `
      <div class="prompt"></div>
      <div class="cell-body">
        <div class="editor"></div>
        <div class="md-render" hidden></div>
        <div class="outputs"></div>
      </div>
      <div class="cell-tools">
        <button data-t="run" title="Run (Shift+Enter)">▶</button>
        <button data-t="up" title="Move up">↑</button>
        <button data-t="down" title="Move down">↓</button>
        <button data-t="type" title="Switch code/markdown (Y / M)"></button>
        <button data-t="del" title="Delete (D, D)">🗑</button>
      </div>`;
    const v = { el, cell, cm: null, prompt: $(".prompt", el), editorEl: $(".editor", el),
      mdEl: $(".md-render", el), outEl: $(".outputs", el), editingMd: false };
    S.views.set(cell.id, v);

    el.addEventListener("mousedown", e => {
      if (e.target.closest(".cell-tools, .conflict")) return;
      select(cell.id, { keepMode: true });
    });
    v.mdEl.addEventListener("dblclick", () => editCell(cell.id));
    el.querySelectorAll(".cell-tools button").forEach(b => b.addEventListener("click", e => {
      e.stopPropagation();
      const id = el.dataset.id;
      ({ run: () => runCells([id]), up: () => moveCell(id, -1), down: () => moveCell(id, 1),
        type: () => setType(id, cellById(id).cell_type === "code" ? "markdown" : "code"),
        del: () => deleteCell(id) })[b.dataset.t]();
    }));

    makeEditor(v);
    updateView(v, cell, true);
    return v;
  }

  function makeEditor(v) {
    v.editorEl.innerHTML = "";
    const isCode = v.cell.cell_type === "code";
    const cm = CodeMirror(v.editorEl, {
      value: text(v.cell.source),
      mode: isCode ? "python" : "markdown",
      indentUnit: 4,
      lineWrapping: !isCode,
      matchBrackets: true,
      autoCloseBrackets: true,
      viewportMargin: Infinity,
      extraKeys: {
        "Shift-Enter": () => runAndAdvance(),
        "Ctrl-Enter": () => runCells([v.el.dataset.id]),
        "Cmd-Enter": () => runCells([v.el.dataset.id]),
        "Alt-Enter": () => { runCells([v.el.dataset.id]); insertCell("below", "code", true); },
        "Esc": () => commandMode(),
        "Ctrl-S": () => save(), "Cmd-S": () => save(),
        "Tab": cm => cm.somethingSelected() ? cm.indentSelection("add") : cm.replaceSelection("    ", "end"),
        "Shift-Tab": cm => cm.indentSelection("subtract"),
      },
    });
    cm.on("change", (_cm, change) => {
      if (change.origin === "setValue" || change.origin === "remote") return;
      const id = v.el.dataset.id;
      const c = cellById(id);
      if (c) c.source = cm.getValue();
      queueEdit(id);
    });
    cm.on("focus", () => {
      const id = v.el.dataset.id;
      select(id, { keepMode: true });
      S.mode = "edit";
      v.el.classList.add("editing");
      send({ type: "focus", path: S.path, id });
    });
    cm.on("blur", () => {
      const id = v.el.dataset.id;
      v.el.classList.remove("editing");
      S.mode = "command"; // focusing another editor sets it back to "edit"
      flushEdit(id);
      setTimeout(() => {
        if (!document.activeElement?.closest?.(".CodeMirror")) send({ type: "focus", path: S.path, id: null });
      }, 0);
    });
    v.cm = cm;
  }

  function updateView(v, cell, fresh = false) {
    const typeChanged = !fresh && v.cell.cell_type !== cell.cell_type;
    v.cell = cell;
    v.el.className = "cell " + cell.cell_type + (S.selected === cell.id ? " selected" : "");
    if (typeChanged) { makeEditor(v); v.editingMd = false; }
    else if (!fresh) setCM(v.cm, text(cell.source));
    $('[data-t="type"]', v.el).textContent = cell.cell_type === "code" ? "M↓" : "{ }";
    $('[data-t="type"]', v.el).title = cell.cell_type === "code" ? "Make markdown (M)" : "Make code (Y)";
    if (cell.cell_type === "markdown") renderMarkdown(v);
    else { v.mdEl.hidden = true; v.editorEl.hidden = false; }
    renderOutputs(v);
    renderPrompt(cell.id);
    renderConflict(cell.id);
    if (v.cm) setTimeout(() => v.cm.refresh(), 0);
  }

  // Replace only the changed middle, so a remote edit doesn't throw away the cursor.
  function setCM(cm, value) {
    const cur = cm.getValue();
    if (cur === value) return;
    let a = 0;
    while (a < cur.length && a < value.length && cur[a] === value[a]) a++;
    let b = 0;
    while (b < cur.length - a && b < value.length - a && cur[cur.length - 1 - b] === value[value.length - 1 - b]) b++;
    cm.replaceRange(value.slice(a, value.length - b), cm.posFromIndex(a), cm.posFromIndex(cur.length - b), "remote");
  }

  function renderMarkdown(v) {
    const src = text(v.cell.source);
    if (v.editingMd) { v.mdEl.hidden = true; v.editorEl.hidden = false; return; }
    v.editorEl.hidden = true;
    v.mdEl.hidden = false;
    v.mdEl.classList.toggle("placeholder", !src.trim());
    v.mdEl.innerHTML = src.trim() ? DOMPurify.sanitize(marked.parse(src)) : "Empty markdown cell. Double-click or press Enter to edit.";
  }

  function renderPrompt(id) {
    const v = S.views.get(id);
    if (!v) return;
    const c = v.cell;
    const st = S.exec[id];
    v.prompt.className = "prompt" + (st ? " " + st : "");
    if (c.cell_type !== "code") { v.prompt.textContent = ""; return; }
    v.prompt.textContent = st ? "[*]:" : `[${c.execution_count ?? " "}]:`;
    v.prompt.title = st === "queued" ? "queued" : st === "running" ? "running" : "";
  }

  const MIME_ORDER = ["text/html", "image/svg+xml", "image/png", "image/jpeg", "text/markdown", "text/latex", "application/json", "text/plain"];

  function renderOutputs(v) {
    const outs = v.cell.cell_type === "code" ? (v.cell.outputs || []) : [];
    v.outEl.innerHTML = "";
    for (const o of outs) {
      const wrap = document.createElement("div");
      wrap.className = "output";
      const body = document.createElement("div");
      body.className = "out-body";
      if (o.output_type === "execute_result") {
        const p = document.createElement("div");
        p.className = "out-prompt";
        p.textContent = `Out[${o.execution_count ?? " "}]:`;
        wrap.appendChild(p);
      }
      if (o.output_type === "stream") {
        body.innerHTML = `<pre class="${o.name === "stderr" ? "stderr" : ""}">${ansi.ansi_to_html(fixCR(text(o.text)))}</pre>`;
      } else if (o.output_type === "error") {
        const tb = (o.traceback || []).join("\n") || `${o.ename}: ${o.evalue}`;
        body.innerHTML = `<pre class="error">${ansi.ansi_to_html(tb)}</pre>`;
      } else {
        const data = o.data || {};
        const mime = MIME_ORDER.find(m => m in data);
        const val = mime ? text(data[mime]) : "";
        if (mime === "text/html" || mime === "image/svg+xml") body.innerHTML = val; // trusted: local, single user
        else if (mime === "image/png" || mime === "image/jpeg") {
          const img = new Image();
          img.src = `data:${mime};base64,${val.replace(/\s/g, "")}`;
          const md = (o.metadata || {})[mime] || {};
          if (md.width) img.width = md.width;
          body.appendChild(img);
        } else if (mime === "text/markdown") body.innerHTML = DOMPurify.sanitize(marked.parse(val));
        else if (mime === "application/json") body.innerHTML = `<pre>${esc(JSON.stringify(data[mime], null, 2))}</pre>`;
        else if (mime) body.innerHTML = `<pre>${ansi.ansi_to_html(val)}</pre>`;
      }
      wrap.appendChild(body);
      v.outEl.appendChild(wrap);
    }
  }

  // Terminal-style carriage returns (progress bars): keep the text after the last \r on each line.
  function fixCR(s) {
    if (!s.includes("\r")) return s;
    return s.replace(/\r\n/g, "\n").split("\n").map(l => l.slice(l.lastIndexOf("\r") + 1)).join("\n");
  }

  function renderConflict(id) {
    const v = S.views.get(id);
    if (!v) return;
    $(".conflict", v.el)?.remove();
    const theirs = S.conflicts[id];
    if (!theirs) return;
    const box = document.createElement("div");
    box.className = "conflict";
    box.innerHTML = `
      <div class="row">
        <span class="msg">⚠ The agent changed this cell while you were editing it. You're seeing your version.</span>
        <button class="btn small" data-c="view">Show theirs</button>
        <button class="btn small primary" data-c="theirs">Use theirs</button>
        <button class="btn small" data-c="mine">Keep mine</button>
      </div>
      <pre hidden>${esc(text(theirs.source))}</pre>`;
    box.querySelector('[data-c="view"]').onclick = e => {
      const pre = $("pre", box); pre.hidden = !pre.hidden;
      e.target.textContent = pre.hidden ? "Show theirs" : "Hide theirs";
    };
    box.querySelector('[data-c="theirs"]').onclick = () => send({ type: "resolve", path: S.path, id, take: "theirs" });
    box.querySelector('[data-c="mine"]').onclick = () => send({ type: "resolve", path: S.path, id, take: "mine" });
    $(".cell-body", v.el).appendChild(box);
  }

  // ---------------- ops from the server ----------------
  function applyOp(op) {
    switch (op.kind) {
      case "insert": {
        if (S.views.has(op.cell.id)) return;
        const i = Math.min(op.index ?? S.cells.length, S.cells.length);
        S.cells.splice(i, 0, op.cell);
        const v = buildView(op.cell);
        if (nbEl.querySelector(".empty")) nbEl.innerHTML = "";
        nbEl.insertBefore(v.el, nbEl.children[i] || null);
        if (!S.selected) select(op.cell.id);
        break;
      }
      case "update":
      case "replace_cell": {
        const i = idx(op.id);
        if (i < 0) return;
        S.cells[i] = op.cell;
        updateView(S.views.get(op.id), op.cell);
        break;
      }
      case "delete": removeLocal(op.id); break;
      case "move": moveLocal(op.id, op.index); break;
      case "outputs": {
        const c = cellById(op.id);
        if (!c) return;
        c.outputs = op.outputs;
        c.execution_count = op.execution_count;
        const v = S.views.get(op.id);
        renderOutputs(v); renderPrompt(op.id);
        break;
      }
      case "clear_outputs":
        S.cells.forEach(c => { if (c.cell_type === "code") { c.outputs = []; c.execution_count = null; } });
        S.views.forEach(v => { renderOutputs(v); renderPrompt(v.cell.id); });
        break;
    }
  }

  function removeLocal(id) {
    const i = idx(id);
    if (i < 0) return;
    S.cells.splice(i, 1);
    const v = S.views.get(id);
    v?.el.remove();
    S.views.delete(id);
    if (S.selected === id) select(S.cells[Math.min(i, S.cells.length - 1)]?.id);
  }

  function moveLocal(id, to) {
    const i = idx(id);
    if (i < 0) return;
    const [c] = S.cells.splice(i, 1);
    S.cells.splice(to, 0, c);
    const v = S.views.get(id);
    v.el.remove();
    nbEl.insertBefore(v.el, nbEl.children[to] || null);
    v.cm.refresh();
  }

  // ---------------- local actions ----------------
  function select(id, { keepMode = false } = {}) {
    if (!id) return;
    if (S.selected && S.views.get(S.selected)) S.views.get(S.selected).el.classList.remove("selected");
    S.selected = id;
    const v = S.views.get(id);
    if (!v) return;
    v.el.classList.add("selected");
    if (!keepMode) S.mode = "command";
  }

  function editCell(id) {
    const v = S.views.get(id);
    if (!v) return;
    select(id);
    if (v.cell.cell_type === "markdown") { v.editingMd = true; renderMarkdown(v); v.cm.refresh(); }
    S.mode = "edit";
    v.cm.focus();
  }

  function commandMode() {
    const v = S.views.get(S.selected);
    S.mode = "command";
    if (v) {
      if (v.cell.cell_type === "markdown" && v.editingMd) { v.editingMd = false; renderMarkdown(v); }
      v.cm.getInputField().blur();
      v.el.focus?.();
    }
    document.activeElement?.blur?.();
  }

  function queueEdit(id) {
    S.dirty = true;
    setSave("unsaved");
    clearTimeout(pendingEdits.get(id));
    pendingEdits.set(id, setTimeout(() => flushEdit(id), 250));
  }

  function flushEdit(id) {
    if (!pendingEdits.has(id)) return;
    clearTimeout(pendingEdits.get(id));
    pendingEdits.delete(id);
    const c = cellById(id);
    if (c) sendOp({ kind: "update", id, source: text(c.source) });
  }

  function flushAllEdits() { [...pendingEdits.keys()].forEach(flushEdit); }

  function save() { flushAllEdits(); send({ type: "save", path: S.path }); }

  function runCells(ids) {
    flushAllEdits();
    const code = [];
    for (const id of ids) {
      const v = S.views.get(id);
      if (!v) continue;
      if (v.cell.cell_type === "markdown") { v.editingMd = false; renderMarkdown(v); }
      else if (v.cell.cell_type === "code") { code.push(id); S.exec[id] = "queued"; renderPrompt(id); }
    }
    if (code.length) send({ type: "run", path: S.path, ids: code });
  }

  function runAndAdvance() {
    const id = S.selected;
    if (!id) return;
    runCells([id]);
    const i = idx(id);
    if (i === S.cells.length - 1) insertCell("below", "code", true);
    else { commandMode(); select(S.cells[i + 1].id); scrollToSelected(); }
  }

  function insertCell(where, type = "code", edit = true) {
    const ref = S.selected ? idx(S.selected) : S.cells.length - 1;
    const index = where === "above" ? Math.max(ref, 0) : ref + 1;
    const cell = { id: uid(), cell_type: type, source: "", metadata: {} };
    if (type === "code") { cell.outputs = []; cell.execution_count = null; }
    applyOp({ kind: "insert", cell, index });
    sendOp({ kind: "insert", cell: { id: cell.id, cell_type: type, source: "" }, index });
    select(cell.id);
    if (edit) editCell(cell.id);
    scrollToSelected();
  }

  function deleteCell(id) {
    if (!id) return;
    pendingEdits.delete(id);
    removeLocal(id);
    sendOp({ kind: "delete", id });
  }

  function moveCell(id, delta) {
    const i = idx(id);
    const to = i + delta;
    if (i < 0 || to < 0 || to >= S.cells.length) return;
    moveLocal(id, to);
    sendOp({ kind: "move", id, index: to });
  }

  function setType(id, type) {
    const c = cellById(id);
    if (!c || c.cell_type === type) return;
    flushEdit(id);
    const fresh = { id, cell_type: type, source: c.source, metadata: c.metadata || {} };
    if (type === "code") { fresh.outputs = []; fresh.execution_count = null; }
    S.cells[idx(id)] = fresh;
    updateView(S.views.get(id), fresh);
    sendOp({ kind: "update", id, cell_type: type });
  }

  function scrollToSelected() {
    S.views.get(S.selected)?.el.scrollIntoView({ block: "nearest" });
  }

  // ---------------- toolbar ----------------
  $("#toolbar").addEventListener("click", e => {
    const b = e.target.closest("[data-act]");
    if (!b || !S.path) return;
    ({
      "add-code": () => insertCell("below", "code"),
      "add-md": () => insertCell("below", "markdown"),
      run: () => runAndAdvance(),
      "run-all": () => runCells(S.cells.map(c => c.id)),
      interrupt: () => send({ type: "interrupt", path: S.path }),
      restart: () => confirm("Restart the kernel? All variables will be lost.") && send({ type: "restart", path: S.path }),
      clear: () => { applyOp({ kind: "clear_outputs" }); sendOp({ kind: "clear_outputs" }); },
    })[b.dataset.act]();
  });

  // ---------------- command-mode keyboard (Jupyter style) ----------------
  let lastKey = { k: null, t: 0 };
  document.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); if (S.path) save(); return; }
    if (!S.path || S.mode === "edit") return;
    const t = e.target;
    if (t?.closest?.(".CodeMirror") || ["INPUT", "TEXTAREA"].includes(t?.tagName)) return;
    const id = S.selected;
    const twice = k => {
      const hit = lastKey.k === k && Date.now() - lastKey.t < 600;
      lastKey = hit ? { k: null, t: 0 } : { k, t: Date.now() };
      return hit;
    };
    const i = idx(id);
    let handled = true;
    if (e.key === "Enter" && e.shiftKey) runAndAdvance();
    else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) runCells([id]);
    else if (e.key === "Enter" && e.altKey) { runCells([id]); insertCell("below", "code"); }
    else if (e.key === "Enter") editCell(id);
    else if (e.key === "ArrowUp" || e.key === "k") { if (i > 0) { select(S.cells[i - 1].id); scrollToSelected(); } }
    else if (e.key === "ArrowDown" || e.key === "j") { if (i < S.cells.length - 1) { select(S.cells[i + 1].id); scrollToSelected(); } }
    else if (e.key === "a") insertCell("above", "code");
    else if (e.key === "b") insertCell("below", "code");
    else if (e.key === "m") setType(id, "markdown");
    else if (e.key === "y") setType(id, "code");
    else if (e.key === "d") { if (twice("d")) deleteCell(id); }
    else if (e.key === "i") { if (twice("i")) send({ type: "interrupt", path: S.path }); }
    else if (e.key === "0") { if (twice("0") && confirm("Restart the kernel? All variables will be lost.")) send({ type: "restart", path: S.path }); }
    else handled = false;
    if (handled) e.preventDefault();
  });

  window.addEventListener("beforeunload", flushAllEdits);

  // ---------------- boot ----------------
  connect();
  routeFromHash();
})();
