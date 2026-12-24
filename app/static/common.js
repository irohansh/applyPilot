// Shared by the dashboard and the outreach page. Page data is always inserted
// with textContent, never innerHTML.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  for (const c of children) if (c != null) node.append(c);
  return node;
};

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
