// Overview, search, integration, document types and the audit trail.
import { S, STATUS, h, glyph, state, pct, num, when, can, words, crumbs, title, card, select, loading, more, show, toast, call, guard, busy, download, code, openAt } from "./core.js";

const EVENT = { "document.processed": "was read", "document.approved": "was approved", "document.rejected": "was rejected", "document.failed": "could not be read", "document.superseded": "was replaced by a newer version", "document.withdrawn": "was withdrawn", "document.reopened": "was reopened" };

// ---- overview ----
export async function showOverview() {
  const ticket = S.ticket, [o, ai] = await Promise.all([call("/overview"), call("/ai/status")]);
  if (ticket !== S.ticket) return;
  const n = (...k) => k.reduce((sum, x) => sum + (o.status[x] || 0), 0), i = ai.index;
  const live = n("approved", "needs_review", "queued", "processing", "failed", "rejected"), top = Math.max(...o.types.map((t) => t.n), 1);
  const tile = (label, value, note, href) => h("a.tile", { href }, h("span", {}, label), h("b", {}, value), h("small", {}, note));
  show(h("div.page", {}, title("Overview", "What came in, what needs a person, and what is ready for use.", can("reviewer") && h("a.btn.go", { href: "#/documents" }, glyph("upload"), "Add documents")),
    h("div.tiles", {},
      tile("Documents", num(live), `${num(o.pages)} pages read`, "#/documents"),
      tile("Need a person", num(n("needs_review", "failed")), n("needs_review", "failed") ? "Findings to look at" : "Nothing is waiting", "#/documents"),
      tile("Approved by rule", n("approved") ? pct(o.approved_by_rule / n("approved")) : "–", `${num(o.approved_by_rule)} of ${num(n("approved"))} approved documents`, "#/documents"),
      tile("Passages for AI", num(i.passages), i.passages < 1 ? "Made from approved documents" : ai.embedding_model ? `${pct(i.embedded / i.passages)} with a vector` : "Searchable by word", "#/ai")),
    h("div.cols", {},
      card("Needs attention", o.waiting.length ? h("div.list", {}, o.waiting.map((d) => h("a", { href: `#/documents/${d.id}` }, h("div.grow", {}, h("b", {}, d.title || d.filename), h("span.soft.small.clip", {}, d.first_finding || "Waiting for a decision")), state(STATUS[d.status], d.status)))) : h("p.pad.soft", {}, "Every document has passed its checks or was decided.")),
      card("Documents by type", o.types.length ? h("div.bars", {}, o.types.slice(0, 9).map((t) => h("div", { title: `${t.label}: ${t.n}` }, h("span", {}, t.label), h("i", {}, h("i", { style: `width:${pct(t.n / top, 1)}` })), h("b", {}, t.n)))) : h("p.pad.soft", {}, "No documents yet."))),
    card("Latest activity", o.events.length ? h("div.list.events", {}, o.events.map((e) => h("a", { href: `#/documents/${e.document_id}` }, h("span.grow", {}, h("b", {}, e.filename), ` ${EVENT[e.type] || e.type}`, e.version > 1 && `, version ${e.version}`), h("span.soft.small.nowrap", {}, when(e.at))))) : h("p.pad.soft", {}, "Nothing has happened yet."))));
}

// ---- search ----
export async function showSearch() {
  const ticket = S.ticket, types = await call("/doctypes"), q = S.query || { q: "", approved_only: false, doc_type: "", tag: "" };
  if (ticket !== S.ticket) return;
  const out = h("div.results", { "aria-live": "polite" });
  const run = guard(async () => {
    const f = new FormData(form); S.query = { q: f.get("q").trim(), approved_only: !!f.get("approved_only"), doc_type: f.get("doc_type"), tag: f.get("tag") };
    if (!S.query.q) return;
    const p = new URLSearchParams(Object.entries(S.query).filter(([, v]) => v)), r = (await call(`/search?${p}`)).results;
    out.replaceChildren(h("p.soft.small", {}, r.length ? words(r.length, "place") + (r.length === 20 ? ", the best ones first" : "") : "Nothing matches. Try fewer words or clear the filters."), ...r.map((x) => h("article.card.hit", {},
      h("div.row", {}, h("button.link.grow", { onclick: () => openAt(x) }, x.title), state(STATUS[x.status], x.status)),
      h("p", {}, x.snippet.split(/(\x02[^\x03]*\x03)/).map((t) => t[0] === "\x02" ? h("mark", {}, t.slice(1, -1)) : t)),
      h("div.small.soft", {}, [x.filename, `version ${x.version}`, x.page_start && `page ${x.page_start}`, x.path.join(" › ")].filter(Boolean).join(" · ")),
      x.also_in.length > 0 && h("div.small.soft", {}, `Same text in ${x.also_in.map((a) => a.filename).join(", ")}`))));
  });
  const form = h("form.card.ask", { onsubmit: (e) => { e.preventDefault(); run(); } }, h("div.row", {}, h("input.big.grow", { name: "q", type: "search", value: q.q, placeholder: "For example: rinse temperature", "aria-label": "Search text" }), h("button.go", {}, "Search")),
    h("div.row", { onchange: run }, select({ name: "doc_type", "aria-label": "Type" }, [["", "All types"], ...types.types.map((t) => [t.name, t.label])], q.doc_type), select({ name: "tag", "aria-label": "Tag" }, [["", "All tags"], ...types.tags.map((t) => [t, t])], q.tag),
      h("label.row", {}, h("input", { type: "checkbox", name: "approved_only", checked: q.approved_only }), "Approved only")));
  show(h("div.page.narrow", {}, title("Search", "Finds words in the current version of every document, also before approval. To search by meaning, use Ask."), form, out));
  if (q.q) run(); else form.q.focus();
}

// ---- integration ----
export async function showConnect() {
  const base = `${location.origin}/api/v1`, events = [], ticket = S.ticket;
  const doc = (await call("/documents?limit=50")).documents.find((d) => d.status === "approved"), id = doc?.id || "DOC_00001";
  events.push(...(await call("/overview")).events);
  if (ticket !== S.ticket) return;
  const key = '-H "X-API-Key: YOUR_KEY"', step = (head, text, cmd, extra) => h("div.step", {}, h("div", {}, h("h3", {}, head), h("p.soft", {}, text), extra), code(cmd));
  show(h("div.page.mid", {}, title("Integration", "How another application sends documents, gets results and stays up to date. The curl commands are written for bash.", h("a.btn", { href: "/docs", target: "_blank", rel: "noopener" }, "API reference")),
    card("Setup", step("1. Give each application its own key", "Set this on the server and start it again. An application that sends files needs the reviewer role; one that only reads needs viewer. The webhook lines are optional.", '$env:CHUNKTRAIL_KEYS = "erp:reviewer:KEY_1,portal:viewer:KEY_2,qa:admin:KEY_3"\n$env:CHUNKTRAIL_WEBHOOK_URL = "https://your-app.example/hooks/documents"\n$env:CHUNKTRAIL_WEBHOOK_SECRET = "SHARED_SECRET"\npython -m chunktrail')),
    card("For every document",
      step("2. Send the file", "Use your own ID for the document. Sending the same ID again adds a new version. The answer comes at once and holds the document ID; the result follows later.", `curl ${key} -F external_id=SOP-142 -F file=@sop.pdf ${base}/documents`),
      step("3. Wait for the event", "Receive document.approved at your webhook, or ask for new events and remember the last number. Documents that pass every check are approved at once; people see exceptions only.", `curl ${key} "${base}/events?after=0"`),
      step("4. Fetch the result", "The ZIP holds metadata.xml and one folder per document: the extracted XML, the sections, and pictures of tables and figures. Add ?include_source=true for the original file, or ?include_images=false for XML only. The same content is available as JSON.", `curl ${key} -o result.zip ${base}/documents/${id}/package\ncurl ${key} ${base}/documents/${id}/result`, doc && h("div", {}, h("button", { onclick: guard(() => download(`/documents/${id}/package`)) }, `Download the ZIP of ${id}`))),
      step("5. Follow new versions", "Write what is under “upsert” and delete what is under “delete”. Unchanged parts keep their ID, so a new version touches only what changed.", `curl ${key} ${base}/documents/${id}/changes`)),
    card("For search and AI", step("6. Use the AI parts you need", "Passages, vectors, search and answers are separate calls. The AI pipeline page shows each one, its state and the usual ways to combine them with your own systems.", `curl ${key} -H "Content-Type: application/json" -d '{"question":"How long is the hold time?"}' ${base}/ai/search`, h("div", {}, h("a.btn", { href: "#/ai" }, "Open the AI pipeline"))),
      step("Or build your own from the ZIP", "examples/rag.py is a complete small application: it loads packages, keeps them up to date from the events, adds vectors with your own model and answers with sources.", "python examples/rag.py ingest result.zip\npython examples/rag.py sync\npython examples/rag.py ask \"How warm must the rinse water be?\"")),
    card("Latest events", events.length ? h("div.wrap", {}, h("table", {}, h("tr", {}, ["No.", "Time", "Event", "Document", "Version", "Your ID"].map((x) => h("th", {}, x))), events.map((e) => h("tr", {}, h("td", {}, e.seq), h("td.nowrap", {}, when(e.at)), h("td", {}, h("code", {}, e.type)), h("td", {}, h("a", { href: `#/documents/${e.document_id}` }, e.document_id)), h("td", {}, e.version), h("td", {}, e.external_id || ""))))) : h("p.pad.soft", {}, "No events yet."))));
}

// ---- document types ----
export async function showTypes(name) {
  const { types } = await call("/doctypes"), admin = can("admin");
  const cur = types.find((t) => t.name === name) || (name === "new" ? null : types[0]);
  const id = h("input", { name: "id", value: cur?.name || "", disabled: !!cur, placeholder: "for example stability_report", required: true });
  const text = h("textarea.code", { spellcheck: "false", readOnly: !admin, "aria-label": "Definition" }, cur?.yaml || "label: Stability report\nmatch:\n  stability report: 6\nfields:\n  StudyNumber: {labels: [Study No, Study Number], required: true}\n  StartDate: {labels: [Study Start], type: date}\nchecks:\n  - {type: limits, limit: [specification], result: [result]}\n");
  const form = h("form.card.pad", {}, h("label.f", {}, "Name", id), h("label.f", {}, "Definition", text), admin ? h("div", {}, h("button.go", {}, "Save")) : h("p.soft", {}, "Only administrators can change document types."));
  form.onsubmit = busy(form, async () => { await call(`/doctypes/${encodeURIComponent(id.value.trim())}`, { method: "PUT", json: { yaml: text.value } }); toast("Saved"); if (location.hash === `#/types/${id.value.trim()}`) return; location.hash = `#/types/${id.value.trim()}`; });
  show(h("div.page.mid", {}, title("Document types", "How to recognise a document, which values to read and which checks to run. New imports use a change at once; run older documents again to apply it.", admin && h("a.btn", { href: "#/types/new" }, "Add a type")),
    h("div.master", {}, h("nav.card.menu", { "aria-label": "Document types" }, types.map((t) => h("a", { href: `#/types/${t.name}`, "aria-current": t === cur ? "page" : null }, h("b", {}, t.label), h("small", {}, `${words(t.fields, "field")}, ${words(t.checks, "check")}`)))), form)));
}

// ---- audit ----
export async function showAudit() {
  const { entries, verification: v } = await call("/audit"), body = h("tbody"), rest = h("div");
  const draw = () => {
    body.replaceChildren(...entries.slice(0, S.limit).map((e) => h("tr", {}, h("td", {}, e.seq), h("td.nowrap", {}, when(e.at)), h("td.nowrap", {}, e.actor), h("td.nowrap", {}, e.action), h("td", {}, e.doc_id ? h("a", { href: `#/documents/${e.doc_id}` }, e.doc_id) : ""),
      h("td.small.soft.any", {}, Object.entries(e.detail).filter(([k]) => !["sha256", "spec"].includes(k)).map(([k, x]) => `${k.replaceAll("_", " ")}: ${typeof x === "object" ? JSON.stringify(x) : x}`).join(", ")))));
    rest.replaceChildren(more(entries.length, draw));
  };
  S.limit = 60; draw();
  show(h("div.page", {}, title("Audit trail", "Who did what, in order. Entries cannot be changed or deleted."), h("div.note", { class: v.ok ? "pass" : "fail" }, v.ok ? `All ${num(v.entries)} entries are intact. Each entry is chained to the one before it.` : `Entry ${v.broken_at} was changed or removed after it was written.`),
    h("div.card", {}, h("div.wrap", {}, h("table", {}, h("thead", {}, h("tr", {}, ["No.", "Time", "Who", "What", "Document", "Details"].map((x) => h("th", {}, x)))), body)), rest)));
}
