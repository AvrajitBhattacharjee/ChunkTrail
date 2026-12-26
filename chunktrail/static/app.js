// Frame, sign-in and routing.
import { $, S, ROLE, app, h, glyph, call, can, guard, toast, show, title, loading } from "./core.js";
import { showDocuments } from "./documents.js";
import { showOverview, showSearch, showConnect, showTypes, showAudit } from "./pages.js";
import { showAsk, showAi, showUsage } from "./ai.js";

const NAV = [
  ["Work", [["overview", "Overview", "viewer", showOverview], ["documents", "Documents", "viewer", showDocuments], ["search", "Search", "viewer", showSearch]]],
  ["AI", [["ask", "Ask", "viewer", showAsk], ["ai", "AI pipeline", "viewer", showAi], ["usage", "AI usage", "admin", showUsage]]],
  ["Setup", [["connect", "Integration", "viewer", showConnect], ["types", "Document types", "viewer", showTypes], ["audit", "Audit trail", "admin", showAudit]]],
];
const PAGES = Object.fromEntries(NAV.flatMap(([, list]) => list).map((p) => [p[0], p]));

function menu(open) { document.body.classList.toggle("menu", open); $("#menu").setAttribute("aria-expanded", String(open)); }
function frame() {
  const at = location.hash.split("/")[1]?.split("?")[0] || "overview";
  document.body.classList.toggle("out", !S.me);
  menu(false);
  if (!S.me) { $("#nav").replaceChildren(); $("#who").replaceChildren(); return; }
  $("#nav").replaceChildren(...NAV.map(([name, list]) => h("div.group", {}, h("span", {}, name), list.filter(([, , role]) => can(role)).map(([k, label]) => h("a", { href: `#/${k}`, "aria-current": k === at ? "page" : null }, glyph(k), label)))));
  const initials = S.me.name.split(/\s+/).map((w) => w[0]).slice(0, 2).join("").toUpperCase();
  $("#who").replaceChildren(h("span.avatar", { "aria-hidden": "true" }, initials), S.session.demo
    ? h("select", { "aria-label": "Signed in as", onchange: (e) => signIn(e.target.value) }, S.session.users.map((u) => h("option", { value: u.key, selected: u.key === S.key }, `${u.name} (${u.role})`)))
    : [h("span", {}, S.me.name, h("small", {}, S.me.role)), h("button.quiet", { onclick: () => { sessionStorage.clear(); location.reload(); } }, "Sign out")]);
  $("#foot").replaceChildren(h("a", { href: "/docs", target: "_blank", rel: "noopener" }, "API reference"), S.session.demo && h("span", {}, "Demo mode: this computer only"));
}
const signIn = guard(async (key) => {
  S.key = key;
  try { S.me = await call("/me"); } catch (e) { S.key = S.me = null; frame(); login(); throw e; }
  sessionStorage.setItem("key", key); route();
});
function login() {
  const form = h("form.login.card", { onsubmit: (e) => { e.preventDefault(); signIn(form.key.value.trim()); } }, h("h1", {}, "Sign in"), h("p.soft", {}, "Use the API key your administrator gave you."),
    h("label.f", {}, "API key", h("input", { name: "key", type: "password", required: true, autocomplete: "current-password" })), h("button.go", {}, "Sign in"));
  show(form);
}
async function route() {
  frame();
  if (!S.me) return login();
  const [, at = "overview", id] = location.hash.split("/"), page = PAGES[at] || PAGES.overview;
  S.ticket++;
  document.title = `${page[1]} · ChunkTrail`;
  if (!can(page[2])) return show(h("div.page", {}, title("You don't have access to this page", `“${page[1]}” is open to people with the ${page[2]} role. You are signed in as ${S.me.role}.`)));
  if (!$("#app").children.length) show(h("div.page", {}, loading()));
  try { await page[3](id && decodeURIComponent(id)); }
  catch (e) {
    toast(e.message);
    const note = $("#app .loading");
    if (note) note.replaceChildren(`This could not be loaded: ${e.message} `, h("a", { href: "#/documents" }, "Back to all documents"));
  }
}
app.route = route;

// ---- start ----
$("#menu").append(glyph("menu"));
$("#menu").onclick = () => menu(!document.body.classList.contains("menu"));
$("#shade").onclick = () => menu(false);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") menu(false);
  if (e.key === "/" && !e.target.closest("input,textarea,select,dialog")) { e.preventDefault(); $("#quick input").focus(); }
});
$("#quick").append(glyph("search"), h("input", { type: "search", name: "q", placeholder: "Search all documents", "aria-label": "Search all documents" }), h("kbd", { "aria-hidden": "true" }, "/"));
$("#quick").onsubmit = (e) => {
  e.preventDefault(); const q = $("#quick").q.value.trim(); if (!q) return;
  S.query = { doc_type: "", tag: "", ...S.query, q }; $("#quick").q.value = "";
  if (location.hash === "#/search") route(); else location.hash = "#/search";
};
window.addEventListener("hashchange", route);
(async () => {
  S.session = await (await fetch("/api/v1/session")).json();
  const saved = sessionStorage.getItem("key"), key = saved || (S.session.demo ? S.session.users.at(-1)?.key : null);
  if (key) await signIn(key); else route();
})().catch(() => show(h("div.page", {}, title("The server cannot be reached", "Start ChunkTrail and load this page again."))));
