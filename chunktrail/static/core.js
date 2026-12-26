// Shared helpers: elements, requests, pictures, dialogs.
export const $ = (s) => document.querySelector(s);
export const ROLE = { viewer: 1, reviewer: 2, admin: 3 };
export const STATUS = { queued: "Waiting", processing: "Processing", needs_review: "Needs review", approved: "Approved", rejected: "Rejected", superseded: "Replaced", withdrawn: "Withdrawn", failed: "Failed" };
export const PAGE = 60;             // rows and chunks drawn at once
export const S = { list: { text: "", group: "all", type: "", old: false }, limit: PAGE, find: { text: "", kind: "" }, zoom: 100, session: null, key: null, me: null, docs: [], doc: null, chunks: [], changes: null, stage: "import", page: 1, pick: null, images: new Map(), query: null, ask: null, trial: null, compare: null, ticket: 0 };
export const app = { route: null }; // set by app.js

// Build elements from data. Text is always set as text, never as markup.
export function h(tag, props = {}, ...kids) {
  const [name, ...cls] = tag.split(".");
  const el = document.createElement(name || "div");
  if (cls.length) el.className = cls.join(" ");
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className += " " + v;
    else if (k === "style") el.style.cssText = v;
    else if (k in el && typeof v !== "string" && k !== "list") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(9)) if (kid != null && kid !== false) el.append(kid);
  return el;
}
const svg = (name, props) => { const e = document.createElementNS("http://www.w3.org/2000/svg", name); for (const k in props) e.setAttribute(k, props[k]); return e; };
export function icon(status) {
  const s = svg("svg", { viewBox: "0 0 16 16", class: "mk", "aria-hidden": "true" });
  s.append(svg("circle", { cx: 8, cy: 8, r: 7 }));
  if (status === "done") s.append(svg("path", { d: "M4.6 8.3l2.3 2.3 4.6-4.9" }));
  if (status === "failed") s.append(svg("path", { d: "M5.4 5.4l5.2 5.2M10.6 5.4l-5.2 5.2" }));
  return s;
}
const ICONS = {
  overview: "M3 3h6v7H3zM11 3h6v4h-6zM11 9h6v8h-6zM3 12h6v5H3z", documents: "M5 2.5h6.5L15 6v11.5H5zM11.5 2.5V6H15M7.5 10h5M7.5 13h5", search: "M9 3.5a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11zM13 13l4 4",
  ask: "M3 4h14v9.5H9L5.5 17v-3.5H3zM7 8h6M7 10.5h3.5", ai: "M10 2.5l7 3.5-7 3.5L3 6zM3 10l7 3.5 7-3.5M3 14l7 3.5 7-3.5", usage: "M3 17V3M3 17h14M6.5 14v-4M10 14V6M13.5 14v-6",
  types: "M3 6h8M15 6h2M3 14h2M9 14h8M13 4v4M7 12v4", connect: "M7 6L3 10l4 4M13 6l4 4-4 4M11.5 4l-3 12", audit: "M10 2.5l6 2.2v4.8c0 4-2.6 6.700-6 8-3.4-1.300-6-4-6-8V4.700zM7.300 10l2 2 3.500-4", menu: "M3 5h14M3 10h14M3 15h14", arrow: "M4 10h11M11 6l4 4-4 4", upload: "M10 13V3.500M6.500 7L10 3.500 13.500 7M3.500 13v3.500h13V13" };
export function glyph(name) { const s = svg("svg", { viewBox: "0 0 20 20", class: "gl", "aria-hidden": "true" }); s.append(svg("path", { d: ICONS[name] })); return s; }

export const tag = (text) => h("span.tag", {}, text);
export const state = (text, cls = "") => h("span.status", { class: cls }, text);
export const pct = (v, d = 0) => (v * 100).toFixed(d) + "%";
export const num = (n) => Number(n || 0).toLocaleString();
export const when = (t) => t ? new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
export const can = (role) => S.me && ROLE[S.me.role] >= ROLE[role];
export const words = (n, one, many = one + "s") => `${num(n)} ${n === 1 ? one : many}`;
export const crumbs = (c) => c.path.length ? c.path.join(" › ") : "Start of document";
export const pages = (c) => c.page_start ? (c.page_end > c.page_start ? `pages ${c.page_start}–${c.page_end}` : `page ${c.page_start}`) : c.seq ? `block ${c.seq}` : "";
export const title = (text, lead, ...actions) => h("div.top", {}, h("div.grow", {}, h("h1", {}, text), lead && h("p.soft", {}, lead)), actions);
export const card = (head, ...kids) => h("section.card", {}, head && h("h2", {}, head), kids);
export const figs = (...list) => h("div.figs", {}, list.map(([n, label]) => h("div", {}, h("b", {}, n), h("span.small.soft", {}, label))));
export const select = (props, list, now) => h("select", props, list.map(([v, l]) => h("option", { value: v, selected: v === now }, l)));
export const loading = () => h("p.pad.soft.loading", {}, "Loading…");
export const more = (count, again) => count <= S.limit ? "" : h("div.pad", {}, h("div.row", {}, h("button", { onclick: () => { S.limit += PAGE; again(); } }, `Show ${Math.min(PAGE, count - S.limit)} more`), h("span.soft.small", {}, `${S.limit} of ${num(count)} shown`)));
export const show = (...kids) => $("#app").replaceChildren(...kids);

let toastTimer;
export function toast(text) {
  $("#toast").textContent = text; $("#toast").classList.add("on");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $("#toast").classList.remove("on"), 4500);
}
export async function call(path, opts = {}) {
  const init = { method: opts.method || (opts.json ? "POST" : "GET"), headers: { "X-API-Key": S.key } };
  if (opts.json) { init.body = JSON.stringify(opts.json); init.headers["Content-Type"] = "application/json"; }
  if (opts.form) init.body = opts.form;
  let r;
  try { r = await fetch("/api/v1" + path, init); } catch { throw new Error("The server cannot be reached."); }
  if (!r.ok) {
    let msg = `Request failed (${r.status})`;
    try { const d = (await r.json()).detail; msg = typeof d === "string" ? d : d.map((x) => `${x.loc.at(-1)}: ${x.msg}`).join("; "); } catch { /* no body */ }
    throw new Error(msg);
  }
  return opts.raw ? r : r.json();
}
export const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };
// Run a form's action once at a time, and show that it is working.
export const busy = (form, fn) => guard(async (e) => {
  e?.preventDefault(); const b = form.querySelector("button.go"); if (b.disabled) return;
  b.disabled = true; form.classList.add("busy");
  try { await fn(); } finally { b.disabled = false; form.classList.remove("busy"); }
});
export async function download(path, opts = {}) {
  const r = await call(path, { ...opts, raw: true });
  const name = /filename="?([^";]+)/.exec(r.headers.get("Content-Disposition") || "")?.[1] || "download";
  const a = h("a", { href: URL.createObjectURL(await r.blob()), download: name });
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000); toast(`Saved ${name}`);
}
export async function picture(path) {
  if (!S.images.has(path)) {
    if (S.images.size > 30) { const [k, v] = S.images.entries().next().value; S.images.delete(k); v.then(URL.revokeObjectURL, () => {}); }
    const p = call(path, { raw: true }).then((r) => r.blob()).then(URL.createObjectURL);
    S.images.set(path, p); p.catch(() => S.images.delete(path));
  }
  return S.images.get(path);
}
export function ask(heading, fields, action, bad) {
  return new Promise((resolve) => {
    const d = $("#dialog"); let out = null;
    const form = h("form", { method: "dialog", onsubmit: () => { out = Object.fromEntries(new FormData(form)); } },
      h("h2", {}, heading),
      fields.map((f) => h("label.f", {}, f.label, h("input", { name: f.name, value: f.value || "", required: true, minlength: String(f.min || 3), autocomplete: "off" }))),
      h("div.row", {}, h("button" + (bad ? ".bad" : ".go"), {}, action), h("button", { type: "button", onclick: () => d.close() }, "Cancel")));
    d.replaceChildren(form); d.onclose = () => resolve(out); d.showModal();
  });
}
export function code(text) {
  return h("div.code", {}, h("pre", { tabIndex: 0 }, text), h("button.quiet", { type: "button", onclick: guard(async () => { await navigator.clipboard.writeText(text); toast("Copied"); }) }, "Copy"));
}
export function grid(rows) { return h("div.wrap", {}, h("table.grid", {}, rows.map((r, i) => r.some(Boolean) && h("tr", {}, r.map((c) => h(i ? "td" : "th", {}, c)))))); }
// Open a document at the place a search result or a source points to.
// A passage can hold several chunks. The hint, such as the answer, decides which one is shown.
export function openAt(p, hint = "") {
  S.jump = { document_id: p.document_id, chunk_ids: p.chunk_id ? [p.chunk_id] : p.chunk_ids || [], hint, stage: p.kind === "values" ? "extract" : "chunk" };
  location.hash = `#/documents/${p.document_id}`;
}
