// ApplyPilot dashboard. All page data is inserted with textContent, never
// innerHTML, because company/role strings may come from scraped pages.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  for (const c of children) node.append(c);
  return node;
};

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    const err = new Error(typeof data?.detail === "string" ? data.detail : `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

// ---------- applications table ----------

const state = { q: "", status: "" };

function notionCell(a) {
  if (a.notion_error) return el("span", { className: "sync err", title: a.notion_error, textContent: "error" });
  if (a.notion_page_id && !a.notion_dirty) return el("span", { className: "sync ok", textContent: "synced" });
  return el("span", { className: "sync pending", textContent: "pending" });
}

function statusSelect(a) {
  const sel = el("select", { className: "status-select", ariaLabel: "Status" });
  for (const s of window.STATUSES) sel.append(el("option", { value: s, textContent: s, selected: s === a.status }));
  sel.dataset.status = a.status;
  sel.addEventListener("change", async () => {
    try {
      await api(`/api/applications/${a.id}`, { method: "PATCH", body: { status: sel.value } });
      loadApps();
    } catch (e) { alert(e.message); sel.value = a.status; }
  });
  return sel;
}

function row(a) {
  const company = /^https?:\/\//i.test(a.url)
    ? el("a", { href: a.url, target: "_blank", rel: "noopener noreferrer", textContent: a.company || "(unknown)" })
    : document.createTextNode(a.company || "(unknown)");
  const edit = el("button", { type: "button", className: "link", textContent: "Edit" });
  edit.addEventListener("click", () => openDialog(a));
  const del = el("button", { type: "button", className: "link danger", textContent: "Delete" });
  del.addEventListener("click", async () => {
    if (!confirm(`Delete ${a.company || "this"} – ${a.role || "application"}?`)) return;
    await api(`/api/applications/${a.id}`, { method: "DELETE" });
    loadApps();
  });
  return el("tr", {},
    el("td", {}, company),
    el("td", { textContent: a.role }),
    el("td", { className: "mono", textContent: a.job_id }),
    el("td", {}, statusSelect(a)),
    el("td", { className: "mono", textContent: a.applied_on || "" }),
    el("td", { className: "small", textContent: a.resume }),
    el("td", {}, notionCell(a)),
    el("td", { className: "actions" }, edit, del),
  );
}

async function loadApps() {
  const params = new URLSearchParams(state);
  const apps = await api(`/api/applications?${params}`);
  $("#apps tbody").replaceChildren(...apps.map(row));
  $("#empty").hidden = apps.length > 0;
  $("#empty").textContent = state.q || state.status ? "No matches." : "No applications yet.";
  $("#counts").textContent = `${apps.length} shown`;
}

let searchTimer;
$("#search").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.q = e.target.value.trim(); loadApps(); }, 200);
});
$("#status-chips").addEventListener("click", (e) => {
  const chip = e.target.closest(".chip");
  if (!chip) return;
  for (const c of document.querySelectorAll(".chip")) c.classList.toggle("active", c === chip);
  state.status = chip.dataset.status;
  loadApps();
});

// ---------- add / edit dialog ----------

const dialog = $("#edit-dialog");
const form = $("#edit-form");
let forceSave = false;

function dupList(dups) {
  return el("ul", {}, ...dups.map((d) => el("li", {
    textContent: `${d.company || "?"} – ${d.role || "?"} (${d.status}${d.applied_on ? ", " + d.applied_on : ""}): ${d.match}`,
  })));
}

function openDialog(a = null) {
  form.reset();
  forceSave = false;
  $("#edit-dups").hidden = true;
  $("#edit-save").textContent = "Save";
  $("#edit-title").textContent = a ? "Edit application" : "Add application";
  form.elements.id.value = a?.id ?? "";
  if (a) for (const k of ["company", "role", "job_id", "url", "resume", "status", "applied_on", "notes"]) {
    form.elements[k].value = a[k] ?? "";
  }
  dialog.showModal();
}

$("#add-btn").addEventListener("click", () => openDialog());
$("#edit-cancel").addEventListener("click", () => dialog.close());

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = form.elements;
  const body = {};
  for (const k of ["company", "role", "job_id", "url", "resume", "status", "notes"]) body[k] = f[k].value;
  body.applied_on = f.applied_on.value || null;
  try {
    if (f.id.value) {
      await api(`/api/applications/${f.id.value}`, { method: "PATCH", body });
    } else {
      await api("/api/applications", { method: "POST", body: { ...body, force: forceSave } });
    }
    dialog.close();
    loadApps();
  } catch (err) {
    if (err.status === 409 && err.data?.duplicates) {
      const box = $("#edit-dups");
      box.replaceChildren(el("strong", { textContent: "Possible duplicate:" }), dupList(err.data.duplicates));
      box.hidden = false;
      forceSave = true;
      $("#edit-save").textContent = "Save anyway";
    } else {
      alert(err.message);
    }
  }
});

// ---------- run: pre-flight + progress ----------

$("#run-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const box = $("#run-check");
  box.className = "notice";
  try {
    const res = await api("/api/run/check", {
      method: "POST",
      body: { url: $("#run-url").value, resume: $("#run-resume").value },
    });
    const j = res.job;
    const parts = [el("div", { textContent: `Detected: ${j.ats} · company "${j.company || "?"}" · job ID "${j.job_id || "?"}"` })];
    if (res.duplicates.length) {
      box.classList.add("warn");
      parts.push(el("strong", { textContent: "You may have applied already:" }), dupList(res.duplicates));
    }
    parts.push(el("div", { className: "muted", textContent: "Automatic filling is not built yet (stage 3)." }));
    box.replaceChildren(...parts);
  } catch (err) {
    box.classList.add("err");
    box.replaceChildren(el("div", { textContent: err.message }));
  }
  box.hidden = false;
});

async function pollRun() {
  try {
    const r = await api("/api/run");
    const phase = $("#run-phase");
    phase.textContent = r.phase;
    phase.dataset.phase = r.phase;
    $("#run-summary").textContent = r.phase === "idle" ? "No run in progress"
      : `${r.url} · page ${r.page} · ${r.resume}`;
    const pause = $("#run-pause");
    pause.hidden = !r.pause_reason;
    pause.textContent = r.pause_reason ? `Paused: ${r.pause_reason}` : "";
    $("#run-events").replaceChildren(...r.events.slice().reverse().map((ev) =>
      el("li", { className: ev.level, textContent: `${ev.ts.slice(11, 19)}  ${ev.message}` })));
  } catch { /* server restarting */ }
}

loadApps();
pollRun();
setInterval(pollRun, 2000);
