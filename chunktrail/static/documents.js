// The list of documents, and one document with its pipeline.
import { $, S, STATUS, PAGE, app, h, icon, glyph, tag, state, pct, when, can, words, crumbs, pages, title, figs, more, toast, call, guard, download, picture, ask, grid } from "./core.js";

// ---- documents ----
const BUSY = ["queued", "processing"];
const GROUPS = [["all", "All", () => true], ["open", "Needs review", (d) => d.status === "needs_review"], ["approved", "Approved", (d) => d.status === "approved"], ["busy", "In progress", (d) => BUSY.includes(d.status)], ["stopped", "Failed or rejected", (d) => ["failed", "rejected"].includes(d.status)]];
export async function showDocuments(id) {
  if (id) {
    $("#app").replaceChildren(h("section.doc", { id: "view" }, h("p.pad.soft.loading", {}, "Loading…")));
    return load(id);
  }
  S.doc = null;
  const ticket = S.ticket;
  S.docs = (await call("/documents?limit=500")).documents;
  if (ticket !== S.ticket) return;
  const page = h("div.page", {}, title("Documents", "Every file with its versions, checks and status.", can("reviewer") && uploader()), h("div.card", {}, h("div.tabs", { id: "groups", role: "group", "aria-label": "Status" }),
    h("div.filters", {}, h("input", { type: "search", value: S.list.text, placeholder: "Filter by title, file name or ID", "aria-label": "Filter documents", oninput: (e) => { S.list.text = e.target.value; S.limit = PAGE; register(); } }),
      h("select", { id: "types", "aria-label": "Document type", onchange: (e) => { S.list.type = e.target.value; register(); } }),
      h("label.row", {}, h("input", { type: "checkbox", checked: S.list.old, onchange: (e) => { S.list.old = e.target.checked; register(); } }), "Show earlier versions")),
    h("div.wrap", { id: "rows" })));
  if (can("reviewer")) {
    page.ondragover = (e) => { e.preventDefault(); page.classList.add("over"); };
    page.ondragleave = (e) => { if (!page.contains(e.relatedTarget)) page.classList.remove("over"); };
    page.ondrop = (e) => { e.preventDefault(); page.classList.remove("over"); send(e.dataTransfer.files); };
  }
  $("#app").replaceChildren(page);
  register(); watch(ticket);
}
// Keep the list up to date while files are being processed.
function watch(ticket) {
  if (S.docs.some((d) => BUSY.includes(d.status))) setTimeout(async () => {
    if (ticket !== S.ticket) return;
    try { S.docs = (await call("/documents?limit=500")).documents; if (ticket === S.ticket) { register(); watch(ticket); } } catch (e) { toast(e.message); }
  }, 1500);
}
function register() {
  const L = S.list, seen = new Set(), text = L.text.trim().toLowerCase();
  let docs = S.docs.filter((d) => { const k = d.external_id || d.filename.toLowerCase(), first = !seen.has(k); seen.add(k); return first || L.old; });
  const types = new Map(docs.filter((d) => d.doc_type).map((d) => [d.doc_type, d.type_label]));
  $("#types").replaceChildren(...[["", "All document types"], ...[...types].sort((a, b) => a[1].localeCompare(b[1]))].map(([v, l]) => h("option", { value: v, selected: v === L.type }, l)));
  docs = docs.filter((d) => (!L.type || d.doc_type === L.type) && (!text || `${d.id} ${d.title} ${d.filename} ${d.external_id || ""}`.toLowerCase().includes(text)));
  $("#groups").replaceChildren(...GROUPS.map(([k, label, test]) => h("button", { "aria-pressed": String(k === L.group), onclick: () => { L.group = k; S.limit = PAGE; register(); } }, `${label} (${docs.filter(test).length})`)));
  const shown = docs.filter(GROUPS.find((g) => g[0] === L.group)[2]), go = (d) => { location.hash = `#/documents/${d.id}`; };
  $("#rows").replaceChildren(shown.length ? h("table.register", {}, h("tr", {}, ["ID", "Title", "Type", "Pages", "Version", "Status", "Findings", "Added"].map((x) => h("th", { class: ["Pages", "Version", "Findings"].includes(x) ? "num" : "" }, x))),
    shown.slice(0, S.limit).map((d) => h("tr.pickable", { onclick: () => go(d) }, h("td.nowrap.first", {}, h("a", { href: `#/documents/${d.id}`, onclick: (e) => e.stopPropagation() }, d.id)), h("td.first.title", {}, h("b", {}, d.title || d.filename), d.title && h("div.small.soft", {}, d.filename)),
      h("td.wide", {}, d.type_label || ""), h("td.wide.num", {}, d.pages || ""), h("td.wide.num", {}, d.version), h("td", {}, state(STATUS[d.status], d.status)), h("td.num", {}, d.status === "needs_review" && d.open_checks ? `${d.open_checks} open` : ""), h("td.wide.nowrap", {}, when(d.created_at), h("div.small.soft", {}, d.uploaded_by)))))
    : h("div.pad", {}, S.docs.length ? h("p.soft", {}, "No document matches these filters.") : [h("p", {}, "No documents yet. Add PDF, Word, text or email files, or drop them on this page."), S.session.demo && can("reviewer") && h("div", {}, h("button", { onclick: loadSamples }, "Load sample documents"))]), more(shown.length, register));
}
const loadSamples = guard(async () => { await call("/samples", { method: "POST" }); app.route(); });
function uploader() {
  const input = h("input", { type: "file", accept: ".pdf,.docx,.txt,.eml", multiple: true, "aria-label": "Add documents", onchange: () => send(input.files) });
  return h("label.btn.go", {}, glyph("upload"), "Add documents", input);
}
async function send(files) {
  const list = [...files]; let last;
  for (const [i, f] of list.entries()) {
    toast(`Uploading ${f.name}${list.length > 1 ? ` (${i + 1} of ${list.length})` : ""}`);
    const form = new FormData(); form.append("file", f);
    try {
      const r = await call("/documents", { method: "POST", form });
      last = r.documents.at(-1)?.id || last;
      if (r.documents[0]?.already_known) toast(`${f.name} is already here`);
      if (r.skipped.length) toast(r.skipped.map((s) => `${s.filename}: ${s.reason}`).join(" "));
    } catch (e) { toast(`${f.name}: ${e.message}`); }
  }
  if (last && list.length === 1) { S.stage = "import"; location.hash = `#/documents/${last}`; } else app.route();
}
async function load(id) {
  const ticket = S.ticket, fresh = S.doc?.id !== id;
  const doc = await call(`/documents/${id}`);
  if (ticket !== S.ticket) return;
  const busy = BUSY.includes(doc.status);
  if (fresh) {
    Object.assign(S, { page: 1, pick: null, chunks: [], changes: null, limit: PAGE, find: { text: "", kind: "" } });
    if (busy) S.stage = "import"; else S.stage = doc.status === "needs_review" && doc.checks.some((c) => c.status !== "pass" && !c.accepted_by) ? "validate" : doc.fields.length ? "extract" : "chunk";
  }
  S.doc = doc;
  if (!busy && doc.status !== "failed") {
    [S.chunks, S.changes] = await Promise.all([call(`/documents/${id}/chunks`).then((r) => r.chunks), doc.version > 1 ? call(`/documents/${id}/changes`) : null]);
    if (ticket !== S.ticket) return;
  }
  const j = S.jump;
  if (j && j.document_id === id && S.chunks.length) {
    S.jump = null; S.stage = j.stage; draw();
    const looked = [...new Set(j.hint.toLowerCase().match(/[\p{L}\p{N}]{2,}/gu) || [])];
    const has = (c) => { const own = new Set(`${c.path.join(" ")} ${c.text}`.toLowerCase().match(/[\p{L}\p{N}]+/gu)); return looked.filter((w) => own.has(w)).length; };
    const best = S.chunks.filter((c) => j.chunk_ids.includes(c.id)).map((c) => [has(c), c.id]).sort((a, b) => b[0] - a[0])[0];
    if (best) chooseFromPage(`c:${best[1]}`);
  } else draw();
  if (busy) setTimeout(() => { if (ticket === S.ticket) load(id).catch((e) => toast(e.message)); }, 800);
}
function draw() {
  const d = S.doc, view = $("#view");
  if (!view) return;
  const keep = view.querySelector(".panel")?.scrollTop || 0, stage = view.dataset.stage, side = view.querySelector(".line")?.scrollLeft || 0;
  const fact = (k, v) => !!v && h("span", {}, h("span", {}, k), v);
  const band = h("div.band", {}, h("div.crumb", {}, h("a", { href: "#/documents" }, "Documents"), ` / ${d.id}`),
    h("div.row.head", {}, h("h1.grow", {}, d.title || d.filename), state(STATUS[d.status], d.status),
      d.versions.length > 1 && h("select", { "aria-label": "Version", onchange: (e) => { location.hash = `#/documents/${e.target.value}`; } }, d.versions.map((v) => h("option", { value: v.id, selected: v.id === d.id }, `Version ${v.version} (${STATUS[v.status].toLowerCase()})`)))),
    h("div.facts", {}, fact("Type", d.type_label), fact("File", d.filename), fact("Pages", d.pages), fact("Version", d.version), fact("Added", `${when(d.created_at)} by ${d.uploaded_by}`)),
    h("div.line", { role: "group", "aria-label": "Pipeline stages" }, d.stages.map((s) => h("button.stop", { class: s.key === "review" && s.status === "running" ? "person" : s.status, "aria-pressed": String(s.key === S.stage), onclick: () => { S.stage = s.key; S.pick = null; S.limit = PAGE; draw(); } },
      h("strong", {}, icon(s.status), s.label), h("span", {}, s.summary || { running: "Working", waiting: "Waiting", failed: "Failed" }[s.status] || "")))));
  const panel = h("div.panel", { id: "panel" }, d.error && h("div.note.fail", {}, d.error), PANEL[S.stage]());
  view.replaceChildren(band, h("div.split", {}, h("div.viewer", { id: "viewer" }), panel));
  view.dataset.stage = S.stage; view.querySelector(".line").scrollLeft = side;
  if (stage === S.stage) panel.scrollTop = keep;
  drawSource();
}
// Boxes to show on the page for the current stage.
function marks() {
  const d = S.doc, one = (id, page, box, tone, name) => page && box ? [{ id, page, box, tone, name }] : [];
  if (S.stage === "extract") return [...d.fields.flatMap((f) => one(`f:${f.name}`, f.page, f.box, f.problem || f.conflict ? "fail" : "", f.name)), ...d.extra.flatMap((f, i) => one(`x:${i}`, f.page, f.box, "", f.label))];
  if (S.stage === "validate" || S.stage === "review") return d.checks.filter((c) => c.status !== "pass" || S.pick === `v:${c.id}`).flatMap((c) => {
    if (c.box) return one(`v:${c.id}`, c.page, c.box, c.status, c.label);
    const k = S.chunks.find((x) => x.seq === c.chunk);
    return k ? k.boxes.flatMap(([p, ...b]) => one(`v:${c.id}`, p, b, c.status, c.label)) : [];
  });
  const from = S.stage === "dedupe" ? S.chunks.filter((c) => c.duplicate || (d.version > 1 && c.change !== "unchanged")) : S.chunks;
  return from.flatMap((c) => c.boxes.flatMap(([p, ...b]) => one(`c:${c.id}`, p, b, "", `Chunk ${c.seq}`)));
}
function choose(id) {
  S.pick = id;
  const all = marks().filter((m) => m.id === id);
  if (all.length && !all.some((m) => m.page === S.page)) S.page = all[0].page;
  document.querySelectorAll("[data-id]").forEach((e) => e.classList.toggle("on", e.dataset.id === id));
  drawSource();
}
function chooseFromPage(id) {
  const at = S.chunks.findIndex((c) => `c:${c.id}` === id);
  if (at >= 0 && !document.querySelector(`#panel [data-id="${CSS.escape(id)}"]`)) { S.find = { text: "", kind: "" }; S.limit = Math.max(S.limit, at + 20); S.pick = id; draw(); }
  choose(id); document.querySelector(`#panel [data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "center" });
}
const pickable = (id) => ({ "data-id": id, class: S.pick === id ? "on" : "", tabIndex: 0, onclick: (e) => { if (!e.target.closest("button")) choose(id); }, onkeydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) choose(id); } });
async function drawSource() {
  const d = S.doc, box = $("#viewer");
  if (!box) return;
  if (d.kind !== "pdf") {
    const check = d.checks.find((c) => `v:${c.id}` === S.pick);
    const on = (c) => S.pick === `c:${c.id}` || (check && check.chunk === c.seq);
    let last = "";
    const old = box.querySelector(".source")?.scrollTop || 0;
    const text = h("div.source", {}, h("div.reading", {}, h("h2", {}, d.title), S.chunks.map((c) => {
      const head = crumbs(c), show = head !== last && c.path.length > 0; last = head;
      return [show && h("h3", {}, c.path.at(-1)), h("div", { class: on(c) ? "on" : "", onclick: () => chooseFromPage(`c:${c.id}`) }, c.rows ? grid(c.rows) : c.kind === "image" ? asset(c) : c.text)];
    })));
    box.replaceChildren(h("div.tools", {}, h("span.small.soft", {}, `${d.kind === "txt" ? "Text" : "Word"} files have no fixed pages. This is the text in reading order.`)), text);
    text.scrollTop = old;
    box.querySelector(".on")?.scrollIntoView({ block: "nearest" });
    return;
  }
  const count = d.pages || 1, go = (n) => { S.page = Math.min(count, Math.max(1, n || 1)); S.pick = null; drawSource(); }, zoom = (z) => { S.zoom = z; drawSource(); };
  const sheet = h("div.sheet", { style: `width:${S.zoom}%` }), size = d.page_sizes[S.page - 1], source = h("div.source", {}, sheet);
  if (size) sheet.style.aspectRatio = `${size[0]}/${size[1]}`;
  box.replaceChildren(h("div.tools", {}, h("button", { disabled: S.page <= 1, onclick: () => go(S.page - 1), "aria-label": "Previous page" }, "‹"), h("input", { type: "number", min: "1", max: String(count), value: String(S.page), "aria-label": "Page", onchange: (e) => go(Number(e.target.value)) }), h("span", {}, `of ${count}`), h("button", { disabled: S.page >= count, onclick: () => go(S.page + 1), "aria-label": "Next page" }, "›"),
    h("span.grow"), h("button", { disabled: S.zoom <= 60, onclick: () => zoom(S.zoom - 20), "aria-label": "Zoom out" }, "−"), h("span.small", {}, `${S.zoom}%`), h("button", { disabled: S.zoom >= 240, onclick: () => zoom(S.zoom + 20), "aria-label": "Zoom in" }, "+")), source);
  const page = S.page;
  try {
    const src = await picture(`/documents/${d.id}/pages/${page}.png`);
    if (!sheet.isConnected) return;
    sheet.replaceChildren(h("img", { src, alt: `Page ${page} of ${d.filename}` }), ...marks().filter((m) => m.page === page).map((m) => h("button.mark", { class: `${m.tone} ${m.id === S.pick ? "on" : ""}`, title: m.name, "aria-label": m.name, onclick: () => chooseFromPage(m.id),
      style: `left:calc(${pct(m.box[0], 2)} - 3px);top:calc(${pct(m.box[1], 2)} - 2px);width:calc(${pct(m.box[2] - m.box[0], 2)} + 6px);height:calc(${pct(m.box[3] - m.box[1], 2)} + 4px)` })));
    const on = sheet.querySelector(".mark.on");
    if (on) source.scrollTop = Math.max(0, on.offsetTop - 80);
  } catch { sheet.replaceChildren(h("p", { style: "padding:20px;color:#333" }, "This page cannot be shown.")); }
}
// Pictures load when they come into view; long documents have hundreds.
const lazy = new IntersectionObserver((seen) => seen.filter((e) => e.isIntersecting).forEach(({ target }) => {
  lazy.unobserve(target); picture(target.dataset.path).then((u) => { target.src = u; }, () => target.replaceWith("Image cannot be shown"));
}), { rootMargin: "300px" });
function asset(c) { const img = h("img", { alt: `Image from ${pages(c)}`, "data-path": `/documents/${S.doc.id}/assets/${c.asset}` }); lazy.observe(img); return img; }
const diff = (parts) => h("p.diff", {}, parts.flatMap(([op, t]) => [op === "same" ? short(t) : h(op === "added" ? "ins" : "del", {}, t), " "]));
const short = (t) => { const w = t.split(" "); return w.length > 34 ? [...w.slice(0, 14), "…", ...w.slice(-14)].join(" ") : t; };
const ready = () => !["queued", "processing", "failed"].includes(S.doc.status);
const waiting = () => h("p.soft", {}, S.doc.status === "failed" ? "Processing stopped before this stage." : "This stage has not finished yet.");

async function act(path, json, method = "POST") {
  S.doc = await call(`/documents/${S.doc.id}${path}`, { method, json });
  if (BUSY.includes(S.doc.status)) await load(S.doc.id); else draw();
}
const chunkItem = (c) => h("div.item", pickable(`c:${c.id}`), h("div.row.crumbs", {}, h("span.grow", {}, crumbs(c)), h("span.nowrap", {}, pages(c))), c.caption && h("b", {}, c.caption), c.rows ? grid(S.pick === `c:${c.id}` ? c.rows : c.rows.slice(0, 6)) : c.kind === "image" ? asset(c) : h("div.body", {}, c.text), c.rows?.length > 6 && h("span.small.soft", {}, `${c.rows.length - 1} rows`), c.notes.map((n) => h("span.small", {}, n)), h("div.row", {}, tag({ text: "Text", table: "Table", image: "Image", heading: "Heading" }[c.kind]), c.tags.map((t) => tag(t)), c.conf < 1 && state(`Read at ${pct(c.conf)}`, c.conf < .8 ? "warn" : "pass")));
const PANEL = {
  import() {
    const d = S.doc;
    return [h("h2", {}, "Import"), h("dl", {}, [["File", d.filename], ["Channel", { api: "API or upload", folder: "Folder", email: "Email" }[d.channel]], ["Size", `${Math.ceil(d.size / 1024).toLocaleString()} KB`], ["Checksum", d.sha256], ["Version", d.version], ["Caller's ID", d.external_id], ...Object.entries(d.meta)].filter((x) => x[1]).map(([k, v]) => [h("dt", {}, k), h("dd", {}, String(typeof v === "object" ? JSON.stringify(v) : v))])),
      h("div.row", {}, h("button", { onclick: guard(() => download(`/documents/${d.id}/source`)) }, "Download original"),
        can("reviewer") && ["needs_review", "failed", "rejected"].includes(d.status) && h("button", { onclick: guard(() => act("/rerun", {})) }, "Run again"),
        can("admin") && !["withdrawn", "queued", "processing"].includes(d.status) && h("button.bad", { onclick: guard(async () => { const r = await ask("Withdraw all versions from search?", [{ name: "reason", label: "Reason" }], "Withdraw", true); if (r) await act("/withdraw", r); }) }, "Withdraw"))];
  },
  parse() {
    const p = S.doc.parse; if (!ready()) return waiting();
    return [h("h2", {}, p.coverage >= .995 ? "All text was captured" : "Some text was not captured"),
      figs([pct(p.coverage, p.coverage < 1 && p.coverage > .99 ? 2 : 0), "of words kept"], [p.words.toLocaleString(), "words"], [p.headings, "headings"], [p.tables, "tables"], [p.images, "images"]),
      h("p.soft", {}, "Every word in the file is counted and compared with the output, so nothing is lost without notice."),
      p.missing.length > 0 && h("div.note.fail", {}, `Missing: ${p.missing.join(", ")}`), p.warnings.map((w) => h("div.note", {}, w)),
      p.running_text.length > 0 && [h("h3", {}, "Headers and footers set aside"), h("div", {}, p.running_text.map((t) => h("p.small.soft", {}, t)))]];
  },
  classify() {
    const d = S.doc; if (!ready()) return waiting();
    const top = Math.max(...d.type_scores.map((s) => s.score), 1);
    const pick = h("select", { "aria-label": "Document type", style: "width:auto" }, [...d.type_scores.map((s) => [s.type, s.label]), ["general", "General document"]].map(([v, l]) => h("option", { value: v, selected: v === d.doc_type }, l)));
    return [h("h2", {}, d.type_label), h("p.soft", {}, d.type_forced ? "Chosen by a person." : d.type_conf ? "Chosen by the phrases found at the start and in the headings." : "No defined type matches. The document is still read, split into chunks and searchable, and its labelled values are collected."),
      h("div.wrap.card", {}, h("table.scores", {}, h("tr", {}, ["Type", "Score", "", "Phrases found"].map((x) => h("th", {}, x))), d.type_scores.filter((x) => x.score > 0).map((x) => h("tr", {}, h("td", {}, x.label), h("td.num", {}, x.score), h("td", {}, h("div.bar", {}, h("i", { style: `width:${pct(x.score / top)}` }))), h("td.small", {}, x.matched.join(", ")))))),
      can("reviewer") && ["needs_review", "rejected"].includes(d.status) && h("div.row", {}, pick, h("button", { onclick: guard(() => act("/rerun", { doc_type: pick.value })) }, "Use this type and run again"))];
  },
  extract() {
    const d = S.doc; if (!ready()) return waiting();
    const edit = guard(async (f) => { const r = await ask(`Correct ${f.name}`, [{ name: "value", label: "Correct value", value: f.value || f.raw, min: 1 }, { name: "reason", label: "Reason" }], "Save"); if (r) await act(`/fields/${f.name}`, r, "PUT"); });
    return [h("h2", {}, d.fields.length ? "Extracted fields" : "Values found"),
      d.fields.length > 0 && h("div.wrap.card", {}, h("table", {}, h("tr", {}, ["Field", "Value", "Confidence", ""].map((x) => h("th", {}, x))), d.fields.map((f) => h("tr.pickable", pickable(`f:${f.name}`), h("td", {}, h("b", {}, f.name), f.required && h("div.small.soft", {}, "Required")),
        h("td", {}, f.value ?? h("span.soft", {}, f.raw || "Not found"), f.raw && f.value && f.raw !== f.value && f.type !== "signature" && h("div.small.soft", {}, `Printed as ${f.original || f.raw}`), (f.problem && f.raw) && h("div.small", { style: "color:var(--bad)" }, `This value ${f.problem}`), f.conflict && h("div.small", { style: "color:var(--bad)" }, `Also found: ${f.conflict.join("; ")}`), f.corrected_by && h("div.small.soft", {}, `Corrected by ${f.corrected_by}: ${f.reason}`)),
        h("td", {}, f.raw == null ? "" : state(pct(f.conf), f.conf < .8 ? "unclear" : "pass")), h("td", {}, can("reviewer") && d.status === "needs_review" && h("button.link", { onclick: () => edit(f) }, "Correct")))))),
      d.extra.length > 0 && [h("h3", {}, "Other labelled values"), h("p.small.soft", {}, "No field is defined for these labels. They are still part of the result."), h("div.wrap.card", {}, h("table", {}, d.extra.map((f, i) => h("tr.pickable", pickable(`x:${i}`), h("td", {}, h("b", {}, f.label)), h("td", {}, f.value)))))]];
  },
  chunk() {
    if (!ready()) return waiting();
    const out = h("div", {});
    const fill = () => {
      const t = S.find.text.trim().toLowerCase(), list = S.chunks.filter((c) => (!S.find.kind || c.kind === S.find.kind) && (!t || `${c.path.join(" ")} ${c.caption} ${c.text}`.toLowerCase().includes(t)));
      out.replaceChildren(h("div.items", {}, list.slice(0, S.limit).map(chunkItem)), list.length ? "" : h("p.soft", {}, "No chunk matches."), more(list.length, fill));
    };
    fill();
    return [h("h2", {}, words(S.chunks.length, "chunk")), h("p.soft", {}, "Each chunk stands on its own and points back to its place in the document."),
      h("div.row", {}, h("input", { type: "search", value: S.find.text, placeholder: "Find in this document", "aria-label": "Find in this document", style: "flex:1 1 200px;width:auto", oninput: (e) => { S.find.text = e.target.value; S.limit = PAGE; fill(); } }),
        h("select", { "aria-label": "Kind", style: "width:auto", onchange: (e) => { S.find.kind = e.target.value; S.limit = PAGE; fill(); } }, [["", "All kinds"], ["text", "Text"], ["table", "Tables"], ["image", "Images"], ["heading", "Headings"]].map(([v, l]) => h("option", { value: v, selected: v === S.find.kind }, l)))), out];
  },
  dedupe() {
    if (!ready()) return waiting();
    const dup = S.chunks.filter((c) => c.duplicate), ch = S.changes, find = (sid) => S.chunks.find((c) => c.stable_id === sid);
    return [ch && [h("h2", {}, `Changes since version ${S.doc.version - 1}`), figs([ch.unchanged, "unchanged"], [ch.upsert.filter((c) => c.change === "changed").length, "changed"], [ch.upsert.filter((c) => c.change === "new").length, "new"], [ch.delete.length, "removed"]),
      h("div.items", {}, ch.upsert.map((c) => h("div.item", pickable(`c:${find(c.stable_id)?.id}`), h("div.row", {}, h("b.grow", {}, crumbs(c)), state(c.change === "new" ? "New" : "Changed", c.change === "new" ? "pass" : "warn")), c.diff.length ? diff(c.diff) : h("div.body", {}, c.change === "changed" ? "Moved to another section; the text is the same." : c.text))), ch.delete.map((c) => h("div.item", {}, h("div.row", {}, h("b.grow", {}, crumbs(c)), state("Removed", "fail")), h("div.body", {}, c.text))))],
      h("h2", {}, dup.length ? "Repeated in other places" : "No repeated content"), dup.length > 0 && h("p.soft", {}, "Near matches show exactly which words differ."),
      h("div.items", {}, dup.slice(0, S.limit).map((c) => h("div.item", pickable(`c:${c.id}`), h("div.row", {}, h("b.grow", {}, crumbs(c)), state(c.duplicate.score === 1 ? "Same text" : `${pct(c.duplicate.score)} alike`, c.duplicate.score === 1 ? "" : "warn")), c.duplicate.diff.length ? diff(c.duplicate.diff) : h("div.body", {}, c.text), h("div.small.soft", {}, "First seen in ", h("a", { href: `#/documents/${c.duplicate.document_id}` }, c.duplicate.filename), c.duplicate.page ? `, page ${c.duplicate.page}` : "")))), more(dup.length, draw)];
  },
  validate() {
    const d = S.doc; if (!ready()) return waiting();
    const open = d.checks.filter((c) => c.status !== "pass"), ok = d.checks.filter((c) => c.status === "pass");
    const accept = guard(async (c) => { const r = await ask(`Accept “${c.label}”?`, [{ name: "reason", label: "Reason, for example a deviation number" }], "Accept finding"); if (r) await act(`/checks/${c.id}/accept`, r); });
    const line = (c) => h("div.item", pickable(`v:${c.id}`), h("div.row", {}, h("b.grow", {}, c.label), state({ pass: "Passed", fail: "Failed", unclear: "Check by eye" }[c.status], c.status), c.severity === "warning" && tag("Warning")), h("div", {}, c.message), c.accepted_by ? h("div.small.soft", {}, `Accepted by ${c.accepted_by}: ${c.reason}`) : c.status !== "pass" && can("reviewer") && d.status === "needs_review" && h("div", {}, h("button", { onclick: () => accept(c) }, "Accept with a reason")));
    return [h("h2", {}, open.length ? `${words(open.length, "finding")} to look at` : "All checks passed"), h("div.items", {}, open.map(line)), ok.length > 0 && h("details", {}, h("summary", {}, words(ok.length, "check") + " passed"), h("div.items", {}, ok.map(line)))];
  },
  review() {
    const d = S.doc; if (!ready()) return waiting();
    const open = d.checks.filter((c) => c.status !== "pass" && c.severity === "error" && !c.accepted_by);
    const decide = (approve) => guard(async () => { const r = await ask(approve ? "Approve this document?" : "Reject this document?", [{ name: "comment", label: "Comment" }], approve ? "Approve" : "Reject", !approve); if (r) await act("/decision", { approve, comment: r.comment }); });
    if (d.status !== "needs_review") return [h("h2", {}, STATUS[d.status]), d.decided_by && h("p", {}, `${d.decided_by}, ${when(d.decided_at)}: ${d.comment}`), d.status === "superseded" && h("p.soft", {}, "A newer version has been approved."),
      d.decided_by === "automatic rule" && h("p.soft", {}, "Documents that pass every check are approved without a person. A document type can ask for a person every time with “review: always”."),
      can("reviewer") && d.status === "approved" && h("div.row", {}, h("button", { onclick: guard(async () => { const r = await ask("Reopen this document?", [{ name: "reason", label: "Reason" }], "Reopen"); if (r) await act("/reopen", r); }) }, "Reopen to correct it"))];
    return [h("h2", {}, open.length ? "Not ready to approve" : "Ready to approve"), open.length ? h("div.note", {}, `${words(open.length, "finding")} must be corrected or accepted first.`) : h("div.note.pass", {}, "Every finding is resolved."),
      open.length > 0 && h("div.items", {}, open.map((c) => h("div.item", pickable(`v:${c.id}`), h("b", {}, c.label), h("div", {}, c.message)))),
      can("reviewer") ? h("div.row", {}, open.length > 0 && h("button.go", { onclick: () => { S.stage = "validate"; draw(); } }, "Go to findings"), h("button.go", { disabled: open.length > 0, onclick: decide(true) }, "Approve"), h("button.bad", { onclick: decide(false) }, "Reject")) : h("p.soft", {}, "A reviewer decides on this document.")];
  },
  export() {
    const d = S.doc; if (!ready()) return waiting();
    const tables = S.chunks.filter((c) => c.kind === "table" && c.boxes.length), text = S.chunks.filter((c) => c.kind === "text" || c.kind === "heading"), img = S.chunks.filter((c) => c.kind === "image");
    const src = h("input", { type: "checkbox", id: "src" });
    const tree = [`chunktrail_export_<date>_batch01.zip`, `├── metadata.xml                  batch summary, checksums, audit trail`, `└── ${d.id}/`, `    ├── ${d.id}_extracted.xml   fields, tables, positions, links to files`, `    ├── sections/                 ${words(text.length, "file")}, one per text chunk`, `    └── assets/                   ${words(tables.length, "table picture")}, ${words(img.length, "figure")}`].join("\n");
    const preview = h("pre", { tabIndex: 0 }, "Loading…");
    call(`/documents/${d.id}/result`).then((r) => { preview.textContent = JSON.stringify({ ...r, chunks: r.chunks.slice(0, 2), checks: r.checks.slice(0, 2) }, null, 2); }, (e) => { preview.textContent = e.message; });
    return [h("h2", {}, "Export"), d.status !== "approved" && h("div.note", {}, `This document is not approved. Its status, “${STATUS[d.status].toLowerCase()}”, is written into every export.`),
      h("pre", {}, tree), h("div.row", {}, h("button.go", { onclick: guard(() => download(`/documents/${d.id}/package?include_source=${src.checked}`)) }, "Download ZIP package"), src, h("label", { for: "src" }, "Include the original file")),
      h("div.row", {}, [["json", "JSON"], ["jsonl", "Search index (JSONL)"], ["csv", "CSV"], ["xml", "XML"], ["dita", "DITA"]].map(([f, l]) => h("button", { onclick: guard(() => download(`/documents/${d.id}/export?format=${f}`)) }, l)),
        h("button", { onclick: guard(() => download(`/documents/${d.id}/passages?format=jsonl`)) }, "Passages for AI (JSONL)")),
      h("h3", {}, "What a calling app receives"), h("p.small.soft", {}, `GET /api/v1/documents/${d.id}/result, shortened here to two chunks and two checks.`), preview];
  },
};
