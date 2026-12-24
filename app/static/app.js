// ApplyPilot tracker. Page data is inserted with textContent, never
// innerHTML, because company/role strings may come from scraped pages.
// Application records live only in Supabase and in this page's memory;
// localStorage holds view preferences (view, filters, sort) and nothing else.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  for (const c of children) if (c != null) node.append(c);
  return node;
};
const STATUSES = window.STATUSES;

async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, {
      headers: opts.body ? { "Content-Type": "application/json" } : {},
      ...opts,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    const err = new Error("Can't reach the ApplyPilot server. Is it still running?");
    err.kind = "server";
    throw err;
  }
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    let msg = data?.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => `${d.loc?.slice(-1)[0] ?? ""}: ${d.msg}`).join("; ");
    const err = new Error(typeof msg === "string" ? msg : `HTTP ${res.status}`);
    err.status = res.status;
    err.kind = data?.kind;
    err.data = data;
    throw err;
  }
  return data;
}

// ---------- dates ----------

function todayISO() {
  const d = new Date();
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}
function addDays(iso, n) {
  const d = new Date(iso + "T00:00:00");
  d.setDate(d.getDate() + n);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}
function followBadge(a, prefix = "") {
  if (!a.follow_up_on) return null;
  const t = todayISO();
  const cls = a.follow_up_on < t ? "overdue" : a.follow_up_on === t ? "today" : "later";
  const label = cls === "overdue" ? `${a.follow_up_on} · overdue` : cls === "today" ? "today" : a.follow_up_on;
  return el("span", { className: `follow ${cls}`, textContent: prefix + label, title: "Follow-up date" });
}

// ---------- preferences (no records) ----------

const PREF_KEY = "applypilot.prefs.v1";
const state = {
  view: "table", q: "", statuses: [], follow_up: "", applied_from: "", applied_to: "", resume: "",
  sort: { key: "", dir: 1 },
  apps: [],
  failedChanges: 0,
};
try {
  Object.assign(state, JSON.parse(localStorage.getItem(PREF_KEY) || "{}"), { apps: [], failedChanges: 0 });
} catch { /* storage unavailable */ }
function savePrefs() {
  const { view, q, statuses, follow_up, applied_from, applied_to, resume, sort } = state;
  try { localStorage.setItem(PREF_KEY, JSON.stringify({ view, q, statuses, follow_up, applied_from, applied_to, resume, sort })); }
  catch { /* ignore */ }
}

function filterParams() {
  const p = new URLSearchParams();
  if (state.q) p.set("q", state.q);
  for (const s of state.statuses) p.append("status", s);
  for (const k of ["follow_up", "applied_from", "applied_to", "resume"]) if (state[k]) p.set(k, state[k]);
  return p;
}

// ---------- Supabase status ----------

function setDbStatus(ok, message) {
  const box = $("#db-status");
  box.dataset.state = ok ? "ok" : "down";
  $(".label", box).textContent = ok ? "Supabase connected" : "Supabase unavailable";
  box.title = ok ? "" : message;
}
async function checkHealth() {
  try { await api("/api/health"); setDbStatus(true); return true; }
  catch (e) { setDbStatus(false, e.message); return false; }
}

// ---------- toasts ----------

function toast(message, { retry, onDismiss, level = "err", timeout = retry ? 0 : 5000 } = {}) {
  const t = el("div", { className: `toast ${level}` }, el("span", { textContent: message }));
  const close = () => t.remove();
  if (retry) {
    const b = el("button", { type: "button", textContent: "Retry" });
    b.addEventListener("click", () => { close(); retry(); });
    t.append(b);
  }
  const x = el("button", { type: "button", className: "link", textContent: "✕", ariaLabel: "Dismiss" });
  x.addEventListener("click", () => { close(); onDismiss?.(); });
  t.append(x);
  $("#toasts").append(t);
  if (timeout) setTimeout(close, timeout);
  return t;
}

// ---------- loading ----------

let loadSeq = 0;
async function loadApps() {
  const seq = ++loadSeq;
  try {
    const apps = await api(`/api/applications?${filterParams()}`);
    if (seq !== loadSeq) return;
    state.apps = apps;
    $("#load-error").hidden = true;
    setDbStatus(true);
  } catch (e) {
    if (seq !== loadSeq) return;
    state.apps = [];
    $("#load-error .msg").textContent = `Couldn't load applications: ${e.message}`;
    $("#load-error").hidden = false;
    if (e.kind) setDbStatus(false, e.message);
  }
  render();
}
$("#load-retry").addEventListener("click", loadApps);

// ---------- rendering ----------

function sorted(apps) {
  const { key, dir } = state.sort;
  if (!key) return apps;
  const val = (a) => key === "status" ? STATUSES.indexOf(a.status) : (a[key] ?? "").toString().toLowerCase();
  return [...apps].sort((x, y) => {
    const a = val(x), b = val(y);
    if (a === b) return 0;
    if (a === "") return 1;           // empty values last
    if (b === "") return -1;
    return (a < b ? -1 : 1) * dir;
  });
}

function companyNode(a) {
  const text = a.company || "(unknown)";
  return /^https?:\/\//i.test(a.url)
    ? el("a", { href: a.url, target: "_blank", rel: "noopener noreferrer", textContent: text })
    : document.createTextNode(text);
}

function statusSelect(a) {
  const sel = el("select", { className: "status-select", ariaLabel: `Status of ${a.company || "application"}` });
  for (const s of STATUSES) sel.append(el("option", { value: s, textContent: s, selected: s === a.status }));
  sel.dataset.status = a.status;
  sel.addEventListener("change", () => changeStatus(a, sel.value));
  return sel;
}

function editButton(a) {
  const b = el("button", { type: "button", className: "link", textContent: "Edit" });
  b.addEventListener("click", () => openDialog(a));
  return b;
}

function tableRow(a) {
  const firstLine = (a.notes || "").split("\n")[0];
  return el("tr", {},
    el("td", {}, companyNode(a)),
    el("td", { textContent: a.role }),
    el("td", {}, statusSelect(a)),
    el("td", { className: "mono", textContent: a.applied_on || "" }),
    el("td", {}, followBadge(a)),
    el("td", { className: "notes-cell", textContent: firstLine, title: a.notes || "" }),
    el("td", { className: "small", textContent: a.resume }),
    el("td", { className: "actions" }, editButton(a)),
  );
}

function card(a) {
  const c = el("div", { className: "board-card", draggable: true });
  c.dataset.id = a.id;
  c.append(
    el("div", { className: "card-company" }, companyNode(a)),
    el("div", { className: "card-role", textContent: a.role || "" }),
    el("div", { className: "card-meta" },
      a.applied_on ? el("span", { textContent: `Applied ${a.applied_on}` }) : null,
      followBadge(a, "Follow up ")),
    el("div", { className: "card-actions" }, statusSelect(a), editButton(a)),
  );
  c.addEventListener("dragstart", (e) => {
    e.dataTransfer.setData("text/plain", a.id);
    e.dataTransfer.effectAllowed = "move";
    c.classList.add("dragging");
  });
  c.addEventListener("dragend", () => c.classList.remove("dragging"));
  return c;
}

function render() {
  const apps = sorted(state.apps);
  $("#counts").textContent = `· ${apps.length}`;
  const filtered = state.q || state.statuses.length || state.follow_up || state.applied_from || state.applied_to || state.resume;
  const empty = $("#empty");
  empty.hidden = apps.length > 0 || !$("#load-error").hidden;
  empty.textContent = filtered ? "No matches." : "No applications yet. Add one, or start an application above.";

  for (const b of $$(".seg button")) b.classList.toggle("active", b.dataset.view === state.view);
  $("#table-view").hidden = state.view !== "table";
  $("#board-view").hidden = state.view !== "board";

  for (const b of $$("button.sort")) {
    const on = b.dataset.sort === state.sort.key;
    b.dataset.dir = on ? (state.sort.dir > 0 ? "asc" : "desc") : "";
    b.closest("th").ariaSort = on ? (state.sort.dir > 0 ? "ascending" : "descending") : "none";
  }

  if (state.view === "table") {
    $("#apps tbody").replaceChildren(...apps.map(tableRow));
  } else {
    for (const col of $$(".column")) {
      const items = apps.filter((a) => a.status === col.dataset.status);
      $(".cards", col).replaceChildren(...items.map(card));
      $(".count", col).textContent = items.length;
    }
  }
}

// ---------- status changes (table select + board drag) ----------

async function changeStatus(a, status) {
  if (a.status === status) return;
  const before = a.status;
  a.status = status;          // optimistic
  render();
  try {
    const row = await api(`/api/applications/${a.id}`, { method: "PATCH", body: { status } });
    Object.assign(a, row);
    render();
  } catch (e) {
    a.status = before;
    render();
    state.failedChanges++;
    if (e.kind) setDbStatus(false, e.message);
    toast(`Couldn't move ${a.company || "application"} to ${status}: ${e.message}`, {
      retry: () => { state.failedChanges--; changeStatus(a, status); },
      onDismiss: () => { state.failedChanges--; },
    });
  }
}

for (const col of $$(".column")) {
  col.addEventListener("dragover", (e) => { e.preventDefault(); col.classList.add("drop"); });
  col.addEventListener("dragleave", (e) => { if (!col.contains(e.relatedTarget)) col.classList.remove("drop"); });
  col.addEventListener("drop", (e) => {
    e.preventDefault();
    col.classList.remove("drop");
    const a = state.apps.find((x) => x.id === e.dataTransfer.getData("text/plain"));
    if (a) changeStatus(a, col.dataset.status);
  });
}

// ---------- filters, sort, view ----------

function syncFilterInputs() {
  $("#search").value = state.q;
  for (const c of $$("#status-chips .chip")) {
    const on = state.statuses.includes(c.dataset.status);
    c.classList.toggle("active", on);
    c.ariaPressed = String(on);
  }
  $("#f-follow").value = state.follow_up;
  $("#f-from").value = state.applied_from;
  $("#f-to").value = state.applied_to;
  $("#f-resume").value = state.resume;
  if ($("#f-resume").value !== state.resume) state.resume = "";   // that resume file is gone
}
function filtersChanged() { savePrefs(); syncFilterInputs(); loadApps(); }

let searchTimer;
$("#search").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.q = e.target.value.trim(); filtersChanged(); }, 250);
});
$("#status-chips").addEventListener("click", (e) => {
  const chip = e.target.closest(".chip");
  if (!chip) return;
  const s = chip.dataset.status;
  state.statuses = state.statuses.includes(s) ? state.statuses.filter((x) => x !== s) : [...state.statuses, s];
  filtersChanged();
});
$("#f-follow").addEventListener("change", (e) => { state.follow_up = e.target.value; filtersChanged(); });
$("#f-from").addEventListener("change", (e) => { state.applied_from = e.target.value; filtersChanged(); });
$("#f-to").addEventListener("change", (e) => { state.applied_to = e.target.value; filtersChanged(); });
$("#f-resume").addEventListener("change", (e) => { state.resume = e.target.value; filtersChanged(); });
$("#clear-filters").addEventListener("click", () => {
  Object.assign(state, { q: "", statuses: [], follow_up: "", applied_from: "", applied_to: "", resume: "" });
  filtersChanged();
});
for (const b of $$("button.sort")) b.addEventListener("click", () => {
  const key = b.dataset.sort;
  state.sort = state.sort.key !== key ? { key, dir: 1 } : state.sort.dir > 0 ? { key, dir: -1 } : { key: "", dir: 1 };
  savePrefs();
  render();
});
for (const b of $$(".seg button")) b.addEventListener("click", () => {
  state.view = b.dataset.view;
  savePrefs();
  render();
});

// ---------- CSV export ----------

$("#export-btn").addEventListener("click", async () => {
  const btn = $("#export-btn");
  btn.disabled = true;
  try {
    const res = await fetch(`/api/export.csv?${filterParams()}`);
    if (!res.ok) {
      const data = await res.json().catch(() => null);
      throw new Error(data?.detail || `HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "applications.csv";
    const a = el("a", { href: URL.createObjectURL(blob), download: name });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  } catch (e) {
    toast(`Export failed: ${e.message}`, { retry: () => $("#export-btn").click() });
  } finally {
    btn.disabled = false;
  }
});

// ---------- add / edit dialog ----------

const dialog = $("#edit-dialog");
const form = $("#edit-form");
const FIELDS = ["company", "role", "job_id", "url", "resume", "status", "applied_on", "follow_up_on", "notes"];
let editing = null;     // the application being edited, or null when adding
let newId = null;       // UUID for a new application, reused by Retry
let forceSave = false;
let dirty = false;

function showFormError(message) {
  $("#edit-error .msg").textContent = message;
  $("#edit-error").hidden = !message;
}

function openDialog(a = null) {
  form.reset();
  editing = a;
  newId = a ? null : crypto.randomUUID();
  forceSave = false;
  dirty = false;
  $("#edit-dups").hidden = true;
  showFormError("");
  $("#edit-save").textContent = "Save";
  $("#edit-title").textContent = a ? "Edit application" : "Add application";
  $("#edit-delete").hidden = !a;
  if (a) for (const k of FIELDS) form.elements[k].value = a[k] ?? "";
  dialog.showModal();
  form.elements.company.focus();
}

function closeDialog(force = false) {
  if (!force && dirty && !confirm("Discard unsaved changes?")) return;
  dirty = false;
  dialog.close();
}

form.addEventListener("input", () => { dirty = true; });
$("#add-btn").addEventListener("click", () => openDialog());
$("#edit-cancel").addEventListener("click", () => closeDialog());
dialog.addEventListener("cancel", (e) => { e.preventDefault(); closeDialog(); });
for (const b of $$("[data-follow]", form)) b.addEventListener("click", () => {
  const v = b.dataset.follow;
  form.elements.follow_up_on.value = v === "clear" ? "" : addDays(todayISO(), Number(v));
  dirty = true;
});

async function save() {
  const f = form.elements;
  const body = {};
  for (const k of FIELDS) body[k] = f[k].value;
  body.applied_on = body.applied_on || null;
  body.follow_up_on = body.follow_up_on || null;
  $("#edit-save").disabled = true;
  $("#edit-retry").disabled = true;
  try {
    if (editing) {
      const row = await api(`/api/applications/${editing.id}`, { method: "PATCH", body });
      Object.assign(editing, row);
    } else {
      await api("/api/applications", { method: "POST", body: { ...body, id: newId, force: forceSave } });
    }
    closeDialog(true);
    loadApps();
  } catch (err) {
    if (err.status === 409 && err.data?.duplicates) {
      const box = $("#edit-dups");
      box.replaceChildren(el("strong", { textContent: "Possible duplicate:" }), dupList(err.data.duplicates));
      box.hidden = false;
      forceSave = true;
      $("#edit-save").textContent = "Save anyway";
      showFormError("");
    } else {
      // Keep everything on screen; Retry re-sends the same request (same ID).
      showFormError(`Not saved: ${err.message}`);
      if (err.kind) setDbStatus(false, err.message);
    }
  } finally {
    $("#edit-save").disabled = false;
    $("#edit-retry").disabled = false;
  }
}

form.addEventListener("submit", (e) => { e.preventDefault(); save(); });
$("#edit-retry").addEventListener("click", save);

$("#edit-delete").addEventListener("click", async () => {
  if (!editing || !confirm(`Delete ${editing.company || "this"} – ${editing.role || "application"}?`)) return;
  try {
    await api(`/api/applications/${editing.id}`, { method: "DELETE" });
    closeDialog(true);
    loadApps();
  } catch (e) {
    if (e.status === 404) { closeDialog(true); loadApps(); return; }
    showFormError(`Not deleted: ${e.message}`);
  }
});

function dupList(dups) {
  return el("ul", {}, ...dups.map((d) => el("li", {
    textContent: `${d.company || "?"} – ${d.role || "?"} (${d.status}${d.applied_on ? ", " + d.applied_on : ""}): ${d.match}`,
  })));
}

window.addEventListener("beforeunload", (e) => {
  if ((dialog.open && dirty) || state.failedChanges > 0) e.preventDefault();
});

// ---------- run: pre-flight + progress ----------

async function startRun(force = false) {
  const box = $("#run-check");
  box.className = "notice";
  box.hidden = true;
  const btn = $("#run-form button[type=submit]");
  btn.disabled = true;
  try {
    await api("/api/run/start", {
      method: "POST",
      body: { url: $("#run-url").value, resume: $("#run-resume").value, force },
    });
    setDbStatus(true);
    lastPauseId = -1;
    pollRun();
    loadApps();
  } catch (err) {
    if (err.status === 409 && err.kind === "duplicate") {
      box.classList.add("warn");
      const again = el("button", { type: "button", textContent: "Start anyway" });
      again.addEventListener("click", () => startRun(true));
      box.replaceChildren(el("strong", { textContent: "You may have applied to this job already:" }),
        dupList(err.data.duplicates), el("div", { className: "dialog-actions" }, again));
    } else {
      box.classList.add("err");
      if (err.kind) setDbStatus(false, err.message);
      box.replaceChildren(el("div", { textContent: `Can't start: ${err.message}` }));
    }
    box.hidden = false;
  } finally {
    btn.disabled = false;
  }
}

$("#run-form").addEventListener("submit", (e) => { e.preventDefault(); startRun(false); });

// ---------- resume upload ----------

function setResumeOptions(resumes, selectName) {
  const names = resumes.map((r) => r.name);
  const fill = (sel, first) => {
    const keep = sel.value;
    const opts = names.map((n) => el("option", { value: n, textContent: n }));
    sel.replaceChildren(...(first ? [first] : []), ...opts);
    sel.value = names.includes(keep) || (first && keep === "") ? keep : (names[0] ?? "");
  };
  const run = $("#run-resume");
  fill(run, names.length ? null : el("option", { value: "", textContent: "No resumes yet. Upload one" }));
  if (selectName) run.value = selectName;
  fill($("#f-resume"), el("option", { value: "", textContent: "Any" }));
  fill($('#edit-dialog select[name="resume"]'), el("option", { value: "", textContent: "(none)" }));
}

async function uploadResume(file, replace = false) {
  const form = new FormData();
  form.append("file", file);
  if (replace) form.append("replace", "true");
  let res;
  try {
    res = await fetch("/api/resumes", { method: "POST", body: form });
  } catch {
    throw new Error("Can't reach the ApplyPilot server. Is it still running?");
  }
  const data = await res.json().catch(() => null);
  if (res.status === 409 && !replace) {
    if (confirm(`${data?.detail ?? "That resume already exists"}. Replace it?`)) return uploadResume(file, true);
    return null;
  }
  if (!res.ok) {
    let msg = data?.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join("; ");
    throw new Error(typeof msg === "string" ? msg : `HTTP ${res.status}`);
  }
  return data;
}

$("#resume-upload-btn").addEventListener("click", () => $("#resume-file").click());
$("#resume-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";            // allow picking the same file again
  if (!file) return;
  const btn = $("#resume-upload-btn");
  const box = $("#run-check");
  btn.disabled = true;
  btn.textContent = "Uploading…";
  try {
    const data = await uploadResume(file);
    if (!data) return;
    setResumeOptions(data.resumes, data.name);
    box.className = "notice";
    box.replaceChildren(el("div", { textContent: `Uploaded ${data.name}. It's selected for this application.` }));
    box.hidden = false;
  } catch (err) {
    box.className = "notice err";
    box.replaceChildren(el("div", { textContent: `Upload failed: ${err.message}` }));
    box.hidden = false;
  } finally {
    btn.disabled = false;
    btn.textContent = "Upload resume";
  }
});

let lastPauseId = -1;
let lastPhase = "";
let lastRunInfo = "";

function attentionItem(it) {
  const li = el("li", { className: "attn" });
  li.dataset.fid = it.fid;
  li.append(el("div", { className: "attn-label" },
    el("strong", { textContent: it.label || "(unlabelled field)" }),
    it.required ? el("span", { className: "req", textContent: "required" }) : null));
  li.append(el("div", { className: "muted small", textContent: it.reason }));
  if (!it.answerable) return li;
  let input;
  if (it.field_kind === "checkboxes") {
    input = el("div", { className: "attn-choices" }, ...it.options.map((o) =>
      el("label", { className: "inline-check" }, el("input", { type: "checkbox", value: o }), document.createTextNode(" " + o))));
    input.dataset.multi = "1";
  } else if (it.options.length) {
    input = el("select", {}, el("option", { value: "", textContent: "Choose…" }),
      ...it.options.map((o) => el("option", { value: o, textContent: o })));
  } else if (it.field_kind === "textarea") {
    input = el("textarea", { rows: 3 });
  } else {
    input = el("input", { type: "text" });
  }
  input.classList.add("attn-input");
  input.setAttribute("aria-label", `Answer: ${it.label}`);
  li.append(input);
  if (it.rememberable) {
    li.append(el("label", { className: "inline-check small muted" },
      el("input", { type: "checkbox", className: "attn-remember" }),
      document.createTextNode(" Remember this answer for future applications")));
  }
  return li;
}

function collectAnswers() {
  const answers = {}, remember = [];
  for (const li of $$("#run-attention li.attn")) {
    const input = $(".attn-input", li);
    if (!input) continue;
    const value = input.dataset.multi
      ? $$("input[type=checkbox]:checked", input).map((c) => c.value)
      : input.value.trim();
    if (value.length) {
      answers[li.dataset.fid] = value;
      if ($(".attn-remember", li)?.checked) remember.push(li.dataset.fid);
    }
  }
  return { answers, remember };
}

async function runAction(path, body) {
  try {
    return await api(path, { method: "POST", body });
  } catch (err) {
    toast(err.message);
    return null;
  } finally {
    pollRun();
  }
}

$("#run-continue").addEventListener("click", () => runAction("/api/run/continue", collectAnswers()));
$("#run-stop").addEventListener("click", () => runAction("/api/run/stop"));
$("#run-applied").addEventListener("click", async () => {
  if (await runAction("/api/run/mark-applied")) loadApps();
});

async function pollRun() {
  let r;
  try { r = await api("/api/run"); } catch { return; }   // server restarting
  const phase = $("#run-phase");
  phase.textContent = r.phase;
  phase.dataset.phase = r.phase;
  let host = "";
  try { host = new URL(r.url).hostname; } catch { /* idle */ }
  $("#run-summary").textContent = r.phase === "idle" ? "No run in progress"
    : [r.company || host, r.role, r.page ? `page ${r.page}` : "", r.resume].filter(Boolean).join(" · ");

  const waiting = r.phase === "paused" || r.phase === "review";
  $("#run-continue").hidden = !waiting;
  $("#run-continue").textContent = r.phase === "review" ? "Check the page again" : "Continue";
  $("#run-stop").hidden = !["running", "paused", "review"].includes(r.phase);
  $("#run-applied").hidden = !(r.application_id && ["paused", "review", "stopped", "error"].includes(r.phase));

  const pause = $("#run-pause");
  pause.hidden = !r.pause_reason;
  pause.className = `notice ${r.phase === "error" ? "err" : r.phase === "applied" ? "ok" : "warn"}`;
  if (r.pause_id !== lastPauseId) {      // redraw only on a new pause, so typing isn't wiped
    lastPauseId = r.pause_id;
    $("#run-pause-reason").textContent = r.pause_reason;
    $("#run-attention").replaceChildren(...r.attention.map(attentionItem));
  }
  const info = `${r.application_id}|${r.company}|${r.role}`;
  if ((r.phase === "applied" && lastPhase && lastPhase !== "applied") || (lastRunInfo && info !== lastRunInfo)) loadApps();
  lastPhase = r.phase;
  lastRunInfo = info;

  $("#run-events").replaceChildren(...r.events.slice().reverse().map((ev) =>
    el("li", { className: ev.level, textContent: `${ev.ts.slice(11, 19)}  ${ev.message}` })));
}

// ---------- start ----------

syncFilterInputs();
render();
checkHealth().then(loadApps);
setInterval(checkHealth, 30000);
pollRun();
setInterval(pollRun, 2000);
