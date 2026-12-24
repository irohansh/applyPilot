// Referral outreach page. Recipient lists and previews live only in this
// page's memory; sent mails are stored in Supabase via the API.
"use strict";

const PH_RX = /\{([A-Za-z_]+)\}/g;
const st = {
  apps: [], templates: [], recipients: [], mails: [], status: null, history: [],
};

// ---------- Gmail status ----------

async function loadStatus() {
  let s;
  try { s = await api("/api/gmail/status"); } catch { return; }
  st.status = s;
  const pill = $("#gmail-status");
  const state = !s.configured ? "down" : s.connected ? "ok" : "checking";
  pill.dataset.state = state;
  $(".label", pill).textContent = !s.configured ? "Not set up" : s.connecting ? "Waiting for Google…"
    : s.connected ? "Connected" : "Not connected";
  $("#gmail-help").hidden = s.configured;
  $("#gmail-connect").hidden = !s.configured || s.connected || !!s.config_problem;
  $("#gmail-connect").disabled = s.connecting;
  $("#gmail-disconnect").hidden = !s.connected;
  const snd = s.sender;
  $("#send-counts").textContent = s.db_ready
    ? `Sent today: ${s.sent_today} / ${s.daily_limit} · queued: ${s.queued} · ${s.delay_seconds}s between mails` : "";
  $("#send-resume").hidden = !(s.connected && s.queued && !snd.running);
  $("#send-stop").hidden = !snd.running;
  $("#send-cancel").hidden = !s.queued;
  const msg = $("#sender-msg");
  const text = snd.running ? `Sending${snd.current ? " to " + snd.current : ""}… (${snd.sent} sent${snd.failed ? ", " + snd.failed + " failed" : ""})`
    : s.config_problem || snd.message || s.connect_error;
  msg.hidden = !text;
  msg.className = `notice ${/^Stopped|failed|limit/i.test(text || "") || s.connect_error || s.config_problem ? "warn" : ""}`;
  msg.textContent = text || "";
  const dbm = $("#db-msg");
  dbm.hidden = s.db_ready !== false;
  dbm.textContent = s.db_error ? `Supabase: ${s.db_error}` : "";
  if (snd.running || (lastRunning && !snd.running)) loadHistory();
  lastRunning = snd.running;
  schedule(snd.running || s.connecting ? 3000 : 20000);
}
let lastRunning = false;
let statusTimer = null;
function schedule(ms) { clearTimeout(statusTimer); statusTimer = setTimeout(loadStatus, ms); }

$("#gmail-connect").addEventListener("click", async () => {
  try { await api("/api/gmail/connect", { method: "POST" }); toast("Finish signing in on the Google page that opened.", { level: "ok" }); }
  catch (e) { toast(e.message); }
  loadStatus();
});
$("#gmail-disconnect").addEventListener("click", async () => {
  if (!confirm("Disconnect Gmail? ApplyPilot will forget its access token.")) return;
  try { await api("/api/gmail/disconnect", { method: "POST" }); } catch (e) { toast(e.message); }
  loadStatus();
});
$("#send-resume").addEventListener("click", async () => {
  try { await api("/api/outreach/resume", { method: "POST" }); } catch (e) { toast(e.message); }
  loadStatus();
});
$("#send-stop").addEventListener("click", async () => {
  try { await api("/api/outreach/stop", { method: "POST" }); } catch (e) { toast(e.message); }
  loadStatus();
});
$("#send-cancel").addEventListener("click", async () => {
  if (!confirm("Cancel all queued mails? They won't be sent.")) return;
  try { const r = await api("/api/outreach/cancel-queued", { method: "POST" }); toast(`Cancelled ${r.cancelled}.`, { level: "ok" }); }
  catch (e) { toast(e.message); }
  loadStatus(); loadHistory();
});

// ---------- applications ----------

async function loadApps() {
  try { st.apps = await api("/api/applications"); } catch (e) { toast(`Applications: ${e.message}`); return; }
  const sel = $("#o-app");
  const keep = sel.value || new URLSearchParams(location.search).get("application") || "";
  sel.replaceChildren(el("option", { value: "", textContent: "(none)" }),
    ...st.apps.map((a) => el("option", { value: a.id, textContent: `${a.company || "?"} – ${a.role || "?"} (${a.status})` })));
  sel.value = st.apps.some((a) => a.id === keep) ? keep : "";
  appChanged();
}
function currentApp() { return st.apps.find((a) => a.id === $("#o-app").value) || null; }
function appChanged() {
  const a = currentApp();
  $("#o-app-info").textContent = a ? `{company} = ${a.company || "(empty)"} · {role} = ${a.role || "(empty)"} · {job_link} = ${a.url || "(empty)"}` : "No application: {company}, {role} and {job_link} will be unfilled.";
  if (a && a.resume && [...$("#o-resume").options].some((o) => o.value === a.resume)) $("#o-resume").value = a.resume;
  loadHistory();
  invalidatePreview();
}
$("#o-app").addEventListener("change", appChanged);

// ---------- templates ----------

async function loadTemplates(selectId) {
  try { st.templates = await api("/api/templates"); } catch (e) { toast(`Templates: ${e.message}`); return; }
  const sel = $("#o-template");
  sel.replaceChildren(el("option", { value: "", textContent: "New template…" }),
    ...st.templates.map((t) => el("option", { value: t.id, textContent: t.name })));
  sel.value = selectId || sel.value || (st.templates[0]?.id ?? "");
  if (![...sel.options].some((o) => o.value === sel.value)) sel.value = "";
  templateChanged();
}
function templateChanged() {
  const t = st.templates.find((x) => x.id === $("#o-template").value);
  $("#t-name").value = t?.name ?? "";
  $("#t-subject").value = t?.subject ?? "";
  $("#t-body").value = t?.body ?? "";
  $("#t-delete").hidden = !t;
  invalidatePreview();
}
$("#o-template").addEventListener("change", templateChanged);
$("#t-save").addEventListener("click", async () => {
  const body = { name: $("#t-name").value.trim(), subject: $("#t-subject").value, body: $("#t-body").value };
  if (!body.name) { toast("Give the template a name."); return; }
  const id = $("#o-template").value;
  try {
    const t = await api(id ? `/api/templates/${id}` : "/api/templates", { method: id ? "PUT" : "POST", body });
    await loadTemplates(t.id);
    toast("Template saved.", { level: "ok" });
  } catch (e) { toast(`Not saved: ${e.message}`); }
});
$("#t-delete").addEventListener("click", async () => {
  const id = $("#o-template").value;
  if (!id || !confirm("Delete this template?")) return;
  try { await api(`/api/templates/${id}`, { method: "DELETE" }); await loadTemplates(""); } catch (e) { toast(e.message); }
});
for (const b of $$(".ph")) {
  b.addEventListener("click", () => {
    const target = document.activeElement === $("#t-subject") ? $("#t-subject") : $("#t-body");
    const ph = `{${b.dataset.ph}}`;
    const { selectionStart: s = target.value.length, selectionEnd: e = target.value.length } = target;
    target.value = target.value.slice(0, s) + ph + target.value.slice(e);
    target.focus();
    target.selectionStart = target.selectionEnd = s + ph.length;
    invalidatePreview();
  });
}
for (const id of ["#t-subject", "#t-body", "#o-resume"]) $(id).addEventListener("input", invalidatePreview);

// ---------- recipients ----------

$("#r-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  if (f.size > 200000) { toast("That file is too large (200 KB max)."); return; }
  $("#r-text").value = await f.text();
  parseList();
});
$("#r-parse").addEventListener("click", parseList);

async function parseList() {
  try {
    const r = await api("/api/outreach/parse", { method: "POST", body: { text: $("#r-text").value } });
    st.recipients = r.recipients.map((x) => ({ ...x, previous: r.previous[x.email] || [] }));
  } catch (e) { toast(e.message); return; }
  renderRecipients();
  invalidatePreview();
}

function note(r) {
  if (!r.valid) return el("span", { className: "bad", textContent: r.error });
  if (r.duplicate) return el("span", { className: "muted", textContent: r.error });
  const parts = [];
  if (r.name_source === "address") parts.push(el("span", { className: "muted", textContent: "name from address · " }));
  if (!r.name) parts.push(el("span", { className: "warn-text", textContent: "no name: add one if your template uses {name} · " }));
  if (r.previous.length) {
    const p = r.previous[0];
    parts.push(el("span", { className: "warn-text", textContent: `mailed before (${p.status}${p.sent_at ? " " + p.sent_at.slice(0, 10) : ""})` }));
  }
  return el("span", {}, ...parts);
}

function renderRecipients() {
  const table = $("#r-table");
  table.hidden = !st.recipients.length;
  $("tbody", table).replaceChildren(...st.recipients.map((r, i) => {
    const name = el("input", { value: r.name, placeholder: "Name", ariaLabel: `Name for ${r.email}`, disabled: !r.valid || r.duplicate });
    name.addEventListener("input", () => { r.name = name.value; r.name_source = name.value ? "given" : ""; invalidatePreview(); });
    const rm = el("button", { type: "button", className: "link danger", textContent: "Remove" });
    rm.addEventListener("click", () => { st.recipients.splice(i, 1); renderRecipients(); invalidatePreview(); });
    return el("tr", { className: !r.valid || r.duplicate ? "dim" : "" },
      el("td", { className: "mono", textContent: r.email || "(empty)" }), el("td", {}, name), el("td", { className: "small" }, note(r)), el("td", {}, rm));
  }));
}

function sendable() { return st.recipients.filter((r) => r.valid && !r.duplicate); }

// ---------- preview ----------

function invalidatePreview() {
  if (!st.mails.length) return;
  st.mails = [];
  $("#p-list").replaceChildren(el("p", { className: "muted", textContent: "Something changed. Click Preview mails again." }));
  $("#p-actions").hidden = true;
}

function localProblems(m) {
  const out = [];
  if (!m.subject.trim()) out.push("Subject is empty");
  if (!m.body.trim()) out.push("Body is empty");
  const left = [...new Set([...(m.subject + "\n" + m.body).matchAll(PH_RX)].map((x) => x[1]))].sort();
  if (left.length) out.push("Unfilled: " + left.map((p) => `{${p}}`).join(", "));
  return out;
}

$("#p-build").addEventListener("click", async () => {
  const recips = sendable();
  if (!recips.length) { toast("Check a recipient list first."); return; }
  try {
    const r = await api("/api/outreach/preview", { method: "POST", body: {
      application_id: $("#o-app").value || null, subject: $("#t-subject").value, body: $("#t-body").value,
      recipients: recips.map((x) => ({ email: x.email, name: x.name })) } });
    st.mails = r.mails.map((m) => ({ ...m, id: crypto.randomUUID(), repeatOk: false }));
  } catch (e) { toast(e.message); return; }
  renderMails();
});

function renderMails() {
  $("#p-list").replaceChildren(...st.mails.map((m, i) => {
    const subj = el("input", { value: m.subject, maxLength: 300, ariaLabel: `Subject for ${m.email}` });
    const body = el("textarea", { value: m.body, rows: Math.min(14, m.body.split("\n").length + 1), ariaLabel: `Body for ${m.email}` });
    const probs = el("div", { className: "bad small" });
    const update = () => { m.problems = localProblems(m); probs.textContent = m.problems.join(" · "); card.classList.toggle("blocked", m.problems.length > 0); summary(); };
    subj.addEventListener("input", () => { m.subject = subj.value.replace(/[\r\n]+/g, " "); update(); });
    body.addEventListener("input", () => { m.body = body.value; update(); });
    const rm = el("button", { type: "button", className: "link danger", textContent: "Don't send" });
    rm.addEventListener("click", () => { st.mails.splice(i, 1); renderMails(); });
    let repeat = null;
    if (m.previous.length) {
      const p = m.previous[0];
      const cb = el("input", { type: "checkbox" });
      cb.addEventListener("change", () => { m.repeatOk = cb.checked; summary(); });
      repeat = el("label", { className: "warn-text small inline-check" }, cb,
        document.createTextNode(` You mailed ${m.email} before (${p.status}${p.sent_at ? ", " + p.sent_at.slice(0, 10) : ""}: “${p.subject}”). Send again anyway`));
    }
    const card = el("div", { className: "mail" },
      el("div", { className: "row-between" }, el("strong", { textContent: `To: ${m.name ? m.name + " <" + m.email + ">" : m.email}` }), rm),
      el("label", { className: "field" }, "Subject", subj), el("label", { className: "field" }, "Body", body), probs, repeat);
    update();
    return card;
  }));
  $("#p-actions").hidden = !st.mails.length;
  summary();
}

function summary() {
  const blocked = st.mails.filter((m) => m.problems.length).length;
  const repeats = st.mails.filter((m) => m.previous.length && !m.repeatOk).length;
  const left = st.status?.db_ready ? st.status.daily_limit - st.status.sent_today - st.status.queued : null;
  const bits = [`${st.mails.length} mail(s)`];
  if (blocked) bits.push(`${blocked} need fixing`);
  if (repeats) bits.push(`${repeats} repeat(s) not confirmed`);
  if (left !== null) bits.push(`${Math.max(left, 0)} left today`);
  if ($("#o-resume").value) bits.push(`attaching ${$("#o-resume").value}`);
  $("#p-summary").textContent = bits.join(" · ");
  $("#p-send").disabled = !st.mails.length || blocked > 0 || repeats > 0 || !st.status?.connected || (left !== null && st.mails.length > left);
  $("#p-send").textContent = `Send all (${st.mails.length})`;
}

$("#p-send").addEventListener("click", async () => {
  if (!confirm(`Send ${st.mails.length} mail(s), one at a time, ${st.status?.delay_seconds ?? 45}s apart?`)) return;
  const btn = $("#p-send");
  btn.disabled = true;
  try {
    const r = await api("/api/outreach/send", { method: "POST", body: {
      application_id: $("#o-app").value || null, resume: $("#o-resume").value,
      mails: st.mails.map((m) => ({ id: m.id, email: m.email, name: m.name, subject: m.subject, body: m.body })),
      confirm_repeat: st.mails.filter((m) => m.repeatOk).map((m) => m.email) } });
    toast(`Queued ${r.queued} mail(s). Sending one every ${r.delay_seconds}s.`, { level: "ok" });
    st.mails = [];
    $("#p-list").replaceChildren();
    $("#p-actions").hidden = true;
  } catch (e) {
    if (e.kind === "repeat") toast("Some of these people were mailed before. Tick “Send again anyway” to confirm.");
    else toast(`Not sent: ${e.message}`, { retry: () => $("#p-send").click() });
    btn.disabled = false;
  }
  loadStatus(); loadHistory();
});

// ---------- history ----------

async function loadHistory() {
  const appId = $("#h-all").checked ? "" : $("#o-app").value;
  try { st.history = await api(`/api/outreach${appId ? "?application_id=" + appId : ""}`); } catch { return; }
  $("#h-count").textContent = `· ${st.history.length}`;
  const actions = { sent: [["replied", "Mark replied"]], replied: [["sent", "Undo replied"]],
                    failed: [["queued", "Retry"]], queued: [["cancelled", "Cancel"]], cancelled: [["queued", "Queue again"]] };
  $("#h-table tbody").replaceChildren(...(st.history.length ? st.history.map((h) => {
    const btns = (actions[h.status] || []).map(([to, label]) => {
      const b = el("button", { type: "button", className: "link", textContent: label });
      b.addEventListener("click", async () => {
        try { await api(`/api/outreach/${h.id}`, { method: "PATCH", body: { status: to } }); } catch (e) { toast(e.message); }
        loadHistory(); loadStatus();
      });
      return b;
    });
    return el("tr", {},
      el("td", {}, el("div", { textContent: h.name || "" }), el("div", { className: "mono small muted", textContent: h.email })),
      el("td", { className: "notes-cell", textContent: h.subject, title: h.subject }),
      el("td", {}, el("span", { className: `pill s-${h.status}`, textContent: h.status, title: h.error || "" }),
        h.error ? el("div", { className: "bad small", textContent: h.error }) : null),
      el("td", { className: "mono", textContent: h.replied_at ? `replied ${h.replied_at.slice(0, 10)}` : (h.sent_at || "").slice(0, 10) }),
      el("td", { className: "actions" }, ...btns));
  }) : [el("tr", {}, el("td", { colSpan: 5, className: "empty muted", textContent: "No mails yet." }))]));
}
$("#h-all").addEventListener("change", loadHistory);

// ---------- start ----------

loadStatus();
loadApps();
loadTemplates();
