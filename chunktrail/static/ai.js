// Ask, the AI pipeline with its separate parts, and usage.
import { S, STATUS, h, glyph, tag, state, pct, num, when, can, words, crumbs, pages, title, card, figs, select, show, toast, call, guard, busy, download, code, openAt } from "./core.js";

const KEY = '-H "X-API-Key: YOUR_KEY" -H "Content-Type: application/json"';
const curl = (path, json) => `curl ${KEY} \\\n  -d '${JSON.stringify(json)}' \\\n  ${location.origin}/api/v1${path}`;
const approved = async () => (await call("/documents?limit=500&status=approved")).documents;
const place = (p) => [p.filename, p.version && `version ${p.version}`, p.page_start && pages(p), p.path?.length > 0 && p.path.join(" › ")].filter(Boolean).join(" · ");

// ---- ask ----
export async function showAsk() {
  const ticket = S.ticket, [status, types] = await Promise.all([call("/ai/status"), call("/doctypes")]);
  if (ticket !== S.ticket) return;
  const out = h("div.results", { "aria-live": "polite" }), was = S.ask || {}, writes = !!status.answer_model;
  const run = async (fresh = false) => {
    const question = form.q.value.trim(), doc_type = form.doc_type.value;
    if (question.length < 2) return;
    out.replaceChildren(h("div.card.pad.soft", {}, writes ? "Reading the best passages…" : "Searching…"));
    const body = { question, filters: doc_type ? { doc_types: [doc_type] } : {} };
    try {
      const wait = writes && call("/ai/answers", { json: { ...body, fresh } });
      let done = false;
      if (wait) wait.then(() => { done = true; }, () => { done = true; });
      // Show what was found at once; the answer takes longer.
      const found = await call("/ai/search", { json: body });
      if (writes && !done && found.passages.length) { draw({ ...found, pending: true }); }
      let r = found;
      // Without an answer the passages are still of use.
      if (writes) try { r = await wait; } catch (e) { if (!found.passages.length) throw e; r = { ...found, note: null, failed: e.message }; }
      S.ask = r.failed ? null : { question, doc_type, r }; if (out.isConnected) draw(r);
    } catch (e) { out.replaceChildren(h("div.note.fail", {}, e.message)); }
  };
  const draw = (r) => {
    const sources = r.sources || r.passages, used = sources.filter((s) => s.cited);
    out.replaceChildren(...[r.note && h("div.note", {}, r.note), writes && answer(r), sources.length === 0 ? h("p.soft", {}, "No approved document matches this question.") : [
      h("h2", {}, used.length ? "Sources" : "Best passages"), (used.length ? used : sources).map(source),
      used.length > 0 && used.length < sources.length && h("details", {}, h("summary", {}, `${words(sources.length - used.length, "more passage")} the model read but did not cite`), h("div.results", {}, sources.filter((s) => !s.cited).map(source)))]].flat(3).filter(Boolean));
  };
  const answer = (r) => {
    if (r.pending) return h("section.card.answer", {}, h("p.soft.working", {}, `Writing an answer from ${words(r.passages.length, "passage")}…`));
    if (r.failed) return h("div.note.fail", {}, `No answer was written. ${r.failed} These passages match best.`);
    if (!r.sources.length) return null;
    if (!r.found) return h("section.card.answer", {}, h("h2", {}, "Not in the documents"), h("p", {}, "The approved documents that match best do not contain an answer. Nothing was guessed."), h("p.small.soft", {}, "The closest passages are below."));
    const c = r.checks, text = r.answer.split(/(\[\d+(?:\s*[,;–-]\s*\d+)*\])/).map((t) => /^\[\d/.test(t) ? [...t.matchAll(/\d+/g)].map(([n]) => h("a.cite", { href: "#", "aria-label": `Source ${n}`, onclick: (e) => { e.preventDefault(); const s = document.querySelector(`[data-source="${n}"]`); if (s) { s.closest("details")?.setAttribute("open", ""); s.scrollIntoView({ block: "center" }); s.classList.add("flash"); setTimeout(() => s.classList.remove("flash"), 1500); } } }, n)) : t);
    return h("section.card.answer", {}, h("h2", {}, r.question), h("p.text", {}, text),
      c.passed ? h("div.check.pass", {}, state("Every statement has a source, and every number stands in it.", "pass")) : h("div.check", {},
        c.unsupported_numbers.length > 0 && h("div", {}, state(`Not found in the cited source: ${c.unsupported_numbers.join(", ")}`, "warn")), c.uncited.length > 0 && h("div", {}, state(`Without a source: “${c.uncited[0]}”${c.uncited.length > 1 ? ` and ${c.uncited.length - 1} more` : ""}`, "warn")), c.unknown_sources.length > 0 && h("div", {}, state(`Cites a source that does not exist: ${c.unknown_sources.join(", ")}`, "warn"))),
      h("div.row.small.soft", {}, h("span.grow", {}, r.reused ? `Reused the answer to “${r.reused_from.question}” from ${when(r.reused_from.at)}.` : `Written by ${r.model} from ${words(r.sources.length, "passage")}. Read the source before you rely on it.`), h("button.link", { onclick: () => run(true) }, r.reused ? "Ask the model again" : "Ask again")));
  };
  const source = (s) => h("article.card.hit", { "data-source": s.n }, h("div.row", {}, s.n && h("span.cite", {}, s.n), h("button.link.grow", { onclick: () => openAt(s, `${S.ask?.r?.answer || ""} ${form.q.value}`) }, s.title || s.filename), tag({ text: "Text", table: "Table", values: "Values" }[s.kind])), h("p.clamp", { onclick: (e) => e.currentTarget.classList.toggle("open") }, s.text), h("div.small.soft", {}, place(s)));
  const form = h("form.card.ask", {}, h("label.f", {}, "Your question", h("textarea.big", { name: "q", rows: 2, placeholder: "For example: What is the clean hold time of the mixing vessel?", onkeydown: (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } } }, was.question || "")),
    h("div.row", {}, select({ name: "doc_type", "aria-label": "Type" }, [["", "All approved documents"], ...types.types.map((t) => [t.name, t.label])], was.doc_type || ""), h("span.grow.small.soft", {}, `${words(status.index.documents, "document")}, ${words(status.index.passages, "passage")}`), h("button.go", {}, writes ? "Ask" : "Find passages")));
  form.onsubmit = busy(form, () => run());
  show(h("div.page.narrow", {}, title("Ask", "Answers come only from approved documents and show the page they stand on."), !writes && h("div.note.info", {}, "No answer model is connected, so this page shows the passages that match best. ", h("a", { href: "#/ai/answers" }, "How to connect one")), form, out));
  if (was.r) draw(was.r); else form.q.focus();
}

// ---- pipeline ----
const PARTS = [["", "Overview"], ["passages", "Passages"], ["embeddings", "Embeddings"], ["search", "Search"], ["answers", "Answers"]];
export async function showAi(part = "") {
  const ticket = S.ticket, status = await call("/ai/status");
  const view = { "": hub, passages, embeddings, search, answers }[part] || hub, body = await view(status);
  if (ticket !== S.ticket) return;
  show(h("div.page.mid", {}, title("AI pipeline", "Approved documents become passages, vectors, search results and checked answers. Use all of it or single parts."),
    h("nav.tabs", { "aria-label": "Parts" }, PARTS.map(([k, l]) => h("a", { href: k ? `#/ai/${k}` : "#/ai", "aria-current": k === part ? "page" : null }, l))), body));
}
const connect = "# Azure OpenAI, in the .env file next to the README\nCHUNKTRAIL_AI=azure\nAZURE_OPENAI_ENDPOINT=https://YOUR-NAME.openai.azure.com\nAZURE_OPENAI_API_KEY=...\nAZURE_OPENAI_MODEL=your-chat-deployment\nAZURE_OPENAI_EMBEDDING_MODEL=your-embedding-deployment\n\n# or OpenAI and services with the same interface\nCHUNKTRAIL_AI=openai\nOPENAI_API_KEY=...\nOPENAI_MODEL=...\nOPENAI_EMBEDDING_MODEL=...\n# OPENAI_BASE_URL=https://your-gateway.example/v1";
const setup = () => card("Connect an AI service", h("div.step", {}, h("div", {}, h("p.soft", {}, "The service is off until you switch it on. Then passages and questions are sent to it, so use one your company has approved for these documents."), h("p.soft", {}, "Set only the model you need: an embedding model for search by meaning, a chat model for answers. Restart the server afterwards.")), code(connect)));

function hub(s) {
  const i = s.index, share = i.passages ? i.embedded / i.passages : 0, off = s.service === "off";
  const step = (href, n, name, value, note, label, cls) => h("a.node", { href }, h("span.small.soft", {}, `Step ${n}`), h("strong", {}, name), h("b", {}, value), h("small", {}, note), state(label, cls));
  const busy = (model, working) => !model ? ["Not connected", ""] : s.paused ? ["Paused", "warn"] : working ? ["Working", "running"] : ["Ready", "pass"];
  const mark = (x) => h("td", {}, x ? h("span.here", {}, "ChunkTrail") : h("span.yours", {}, "Your system"));
  const ways = [["Everything here", "Ask questions, get answers with sources.", [1, 1, 1, 1], "POST /ai/answers"], ["Your own language model", "Take the best passages and write the answer yourself.", [1, 1, 1, 0], "POST /ai/search"], ["Your own search, our answers", "Send the passages you found and get a checked answer.", [0, 0, 0, 1], "POST /ai/answers with passages"],
    ["Your own vector store", "Load passages with their vectors.", [1, 1, 0, 0], "GET /documents/{id}/passages?vectors=true"], ["Your own embedding model", "Take the passages only. No AI service is needed.", [1, 0, 0, 0], "GET /documents/{id}/passages"], ["Your own everything", "Take the ZIP with XML and pictures.", [0, 0, 0, 0], "GET /documents/{id}/package"]];
  return [off && h("div.note.info", {}, "No AI service is connected, so nothing leaves this server. Passages and search by word work without one."), s.paused && h("div.note.fail", {}, "The AI service keeps failing, so calls are paused and tried again shortly. Search by word goes on working."), !s.paused && s.last_error && h("div.note", {}, `The last call to the AI service failed: ${s.last_error.message}.`),
    h("div.flow", {}, step("#/documents", 1, "Documents", num(i.approved), "approved", i.documents < i.approved ? `${i.approved - i.documents} to load` : "Up to date", i.documents < i.approved ? "running" : "pass"),
      step("#/ai/passages", 2, "Passages", num(i.passages), i.words ? `${i.words} words on average` : "none yet", "Ready", "pass"),
      step("#/ai/embeddings", 3, "Embeddings", s.embedding_model ? pct(share) : "–", s.embedding_model ? `${num(i.embedded)} of ${num(i.passages)} passages` : "no model connected", ...busy(s.embedding_model, share < 1)),
      step("#/ai/search", 4, "Search", i.embedded ? "Word + meaning" : "Word", i.embedded ? "both lists are merged" : "meaning needs embeddings", "Ready", "pass"),
      step("#/ai/answers", 5, "Answers", s.answer_model ? "On" : "–", s.answer_model || "no model connected", ...busy(s.answer_model))),
    card("Take the parts you need", h("div.wrap", {}, h("table.ways", {}, h("tr", {}, ["Your setup", "Passages", "Embeddings", "Search", "Answers"].map((x) => h("th", {}, x))), ways.map(([name, text, who, api]) => h("tr", {}, h("td", {}, h("b", {}, name), h("div.small.soft", {}, text), h("code", {}, api)), who.map(mark)))))),
    card("What is built in", h("div.facts-grid", {}, [["Always current", "A new version replaces the old one in one step. Withdrawn and reopened documents leave the index. Unapproved documents never enter it."], ["Pay once", "Equal text is embedded once. The same question on unchanged documents reuses its answer, also in other words."], ["Checked answers", "Rules test that each source exists, each statement is cited and each number stands in its source."], ["Keeps working", "Calls are retried, then paused when the service is down. Search falls back to words."], ["Under control", "Limits per person and per day. Every call, its tokens and its cost are logged for administrators."], ["Traceable", "Each passage knows its document, version, page and position."]].map(([a, b]) => h("div", {}, h("h3", {}, a), h("p.soft", {}, b))))),
    off && setup()];
}

async function passages(s) {
  const docs = await approved(), t = S.trial || { from: "doc", ...s.profile }, out = h("div.results", { "aria-live": "polite" });
  const size = (name, label, note) => h("label.f", {}, label, h("input", { name, type: "number", min: "0", value: String(t[name]) }), h("small.soft", {}, note));
  const text = h("textarea", { name: "text", rows: 7, placeholder: "Paste any text", "aria-label": "Text", hidden: t.from !== "text" }, t.text || "");
  const pick = select({ name: "document_id", "aria-label": "Document", hidden: t.from === "text" }, docs.map((d) => [d.id, `${d.title || d.filename} (${d.id})`]), t.document_id);
  const read = () => ({ ...Object.fromEntries(["max_words", "min_words", "overlap_words"].map((k) => [k, Number(form[k].value)])), context: form.context.checked, values: form.values.checked });
  const run = async () => {
    const from = form.from.value, where = from === "text" ? { text: text.value } : { document_id: pick.value };
    S.trial = { from, ...where, ...read() };
    const r = await call("/ai/passages", { json: { ...where, profile: read() } }), n = r.summary, max = S.trial.max_words;
    const bins = Array(10).fill(0); r.passages.forEach((p) => { bins[Math.min(9, Math.floor(p.words / max * 10))]++; });
    const top = Math.max(...bins, 1); let shown = 20; const list = h("div.results");
    const draw = () => list.replaceChildren(...r.passages.slice(0, shown).map((p) => h("article.card.hit", {}, h("div.row", {}, h("b.grow", {}, `${p.seq}. ${p.path.at(-1) || "Start"}`), tag({ text: "Text", table: "Table", values: "Values" }[p.kind]), h("span.small.soft", {}, [words(p.words, "word"), p.page_start && pages(p)].filter(Boolean).join(", "))), h("p.clamp", { onclick: (e) => e.currentTarget.classList.toggle("open") }, p.text))), r.passages.length > shown ? h("div", {}, h("button", { onclick: () => { shown += 40; draw(); } }, `Show more of ${num(r.passages.length)}`)) : "");
    draw();
    out.replaceChildren(h("div.card", {}, figs([num(n.passages), "passages"], [num(n.median_words), "words, median"], [num(n.largest_words), "words, largest"], [num(n.input_words), "words to embed"]),
      h("div.pad", {}, h("h3", {}, "Passages by size"), h("div.histo", { role: "img", "aria-label": `Passages by size, from 0 to ${max} words and more: ${bins.join(", ")}` }, bins.map((b, k) => h("div", { title: `${Math.round(k * max / 10)}${k === 9 ? " words and more" : `–${Math.round((k + 1) * max / 10)} words`}: ${words(b, "passage")}` }, h("i", { style: `height:${b ? Math.max(3, b / top * 100) : 0}%` })))), h("div.row.small.soft", {}, h("span.grow", {}, "0 words"), `${max} and more`))), list);
  };
  const form = h("form.card.pad", {}, h("div.row", { role: "radiogroup", "aria-label": "Try with" }, [["doc", "A stored document"], ["text", "My own text"]].map(([v, l]) => h("label.row", {}, h("input", { type: "radio", name: "from", value: v, checked: v === t.from, onchange: () => { pick.hidden = v === "text"; text.hidden = v !== "text"; } }), l))), pick, text,
    h("div.fields", {}, size("max_words", "Largest passage", "words"), size("min_words", "Join when shorter than", "words"), size("overlap_words", "Repeat at a cut", "words")),
    h("label.row", {}, h("input", { type: "checkbox", name: "context", checked: t.context }), "Put title and section in front of each passage"), h("label.row", {}, h("input", { type: "checkbox", name: "values", checked: t.values }), "Add a passage with the extracted fields"),
    h("div.row", {}, h("button.go", {}, "Preview"), can("admin") && h("button", { type: "button", onclick: guard(async () => { await call("/ai/profile", { method: "PUT", json: read() }); S.trial = { ...S.trial, ...read() }; toast("Saved. The index is being rebuilt."); }) }, "Save for all documents")));
  form.onsubmit = busy(form, run);
  if (docs.length || t.from === "text") setTimeout(() => form.isConnected && form.requestSubmit());
  return [h("p", {}, "A passage is what a search finds and a language model reads. Small neighbours are joined, long text is cut at sentences, and every part of a table repeats its caption and column names. This part uses no AI service."),
    h("div.try", {}, h("div.stack", {}, form, card("Call it", h("div.pad", {}, code(curl("/ai/passages", { document_id: docs[0]?.id || "DOC_00001", profile: { max_words: 300 } })), h("p.small.soft", {}, "All passages of a document, ready to load:"), code(`curl ${KEY.split(" -H")[0]} \\\n  "${location.origin}/api/v1/documents/${docs[0]?.id || "DOC_00001"}/passages?format=jsonl"`)))), out)];
}

async function embeddings(s) {
  const docs = await approved(), i = s.index;
  if (!s.embedding_model) return [h("p", {}, "An embedding turns a passage into a list of numbers, so that a search finds the same meaning in other words."), setup()];
  const out = h("p", { "aria-live": "polite" });
  const form = h("form.card.pad", {}, h("h3", {}, "Compare two texts"), h("label.f", {}, "First text", h("input", { name: "a", required: true, value: "How long can the clean vessel be stored?" })), h("label.f", {}, "Second text", h("input", { name: "b", required: true, value: "The clean hold time is 72 hours." })), h("div", {}, h("button.go", {}, "Compare")), out);
  form.onsubmit = busy(form, async () => { const [[a], [b]] = await Promise.all([[form.a, true], [form.b, false]].map(async ([x, query]) => (await call("/ai/embeddings", { json: { texts: [x.value], query } })).vectors)); out.replaceChildren("Similarity ", h("b", {}, a.reduce((sum, x, k) => sum + x * b[k], 0).toFixed(3)), h("span.soft", {}, ", where 1 means the same")); });
  const pick = select({ "aria-label": "Document" }, docs.map((d) => [d.id, `${d.title || d.filename} (${d.id})`]));
  return [h("p", {}, "An embedding turns a passage into a list of numbers, so that a search finds the same meaning in other words. New and changed passages are embedded in the background; equal text is embedded once."),
    h("div.card", {}, figs([s.embedding_model, "model"], [i.dimensions || "–", "numbers per passage"], [`${num(i.embedded)} of ${num(i.passages)}`, "passages with a vector"])),
    h("div.cols", {}, form, h("section.card.pad", {}, h("h3", {}, "Load them into your own vector store"), h("p.soft", {}, "One line of JSON per passage: text, vector, document, version, section, page and position."), pick, h("div", {}, h("button", { onclick: guard(() => download(`/documents/${pick.value}/passages?vectors=true&format=jsonl`)) }, "Download passages with vectors")))),
    card("Call it", h("div.pad", {}, code(curl("/ai/embeddings", { texts: ["The clean hold time is 72 hours."] })), code(`curl ${KEY.split(" -H")[0]} \\\n  "${location.origin}/api/v1/documents/${docs[0]?.id || "DOC_00001"}/passages?vectors=true&format=jsonl"`)))];
}

async function search(s) {
  const out = h("div.compare", { "aria-live": "polite" }), modes = s.embedding_model ? [["word", "By word"], ["meaning", "By meaning"], ["both", "Both merged"]] : [["word", "By word"]];
  const run = async () => {
    const question = form.q.value.trim(); if (question.length < 2) return; S.compare = question;
    const all = await Promise.all(modes.map(([mode]) => call("/ai/search", { json: { question, mode, limit: 5 } })));
    out.replaceChildren(...all.map((r, k) => card(modes[k][1], r.note && h("div.note", {}, r.note), r.passages.length ? h("ol.ranks", {}, r.passages.map((p) => h("li", {}, h("button.link", { onclick: () => openAt(p, form.q.value) }, p.title || p.filename), h("p.clamp", { onclick: (e) => e.currentTarget.classList.toggle("open") }, p.text), h("div.small.soft", {}, [p.page_start && pages(p), p.ranks.word && `word rank ${p.ranks.word}`, p.ranks.meaning && `meaning rank ${p.ranks.meaning}`, p.similarity && `similarity ${p.similarity.toFixed(2)}`].filter(Boolean).join(" · "))))) : h("p.pad.soft", {}, "Nothing found."))));
  };
  const form = h("form.card.ask", {}, h("div.row", {}, h("input.big.grow", { name: "q", value: S.compare || "", placeholder: "Type a question to compare the rankings", "aria-label": "Question" }), h("button.go", {}, "Search")));
  form.onsubmit = busy(form, run);
  if (S.compare) setTimeout(() => form.isConnected && form.requestSubmit());
  return [h("p", {}, "Word search is exact for names, codes and numbers. Search by meaning finds other wordings. Merged, every fourth place goes to the best passage found by meaning, so neither list pushes out the other. Only approved documents are searched, and you can limit a call to types, documents or your own IDs."), form, out,
    card("Call it", h("div.pad", {}, code(curl("/ai/search", { question: "How long is the clean hold time?", mode: "auto", limit: 8, filters: { doc_types: ["sop"] } }))))];
}

function answers(s) {
  return [h("p", {}, "The model reads the best passages and writes a short answer with a source after every statement. If the passages do not hold the answer, it says so. Rules then check the citations and the numbers."),
    s.answer_model ? h("div.card", {}, figs([s.answer_model, "model"], ["8", "passages read by default"], ["Yes", "answers reused when nothing changed"])) : setup(),
    s.answer_model && h("div", {}, h("a.btn.go", { href: "#/ask" }, "Ask a question")),
    card("Call it with the documents stored here", h("div.pad", {}, code(curl("/ai/answers", { question: "How long is the clean hold time?" })))),
    card("Or with passages from your own search", h("div.pad", {}, code(curl("/ai/answers", { question: "What is the dose?", passages: [{ id: "my-1", title: "Leaflet", text: "The dose is 5 mg once a day." }] })))),
    card("What comes back", h("div.pad", {}, code(JSON.stringify({ found: true, answer: "The clean hold time is 72 hours [1].", checks: { passed: true, unknown_sources: [], unsupported_numbers: [], uncited: [] }, sources: [{ n: 1, cited: true, document_id: "DOC_00001", version: 2, page_start: 3, boxes: [[3, 0.1, 0.42, 0.88, 0.47]], text: "…" }], reused: null, tokens: { in: 1480, out: 21 } }, null, 2))))];
}

// ---- usage ----
export async function showUsage() {
  const ticket = S.ticket, u = await call("/ai/usage?days=30"), t = u.total;
  if (ticket !== S.ticket) return;
  const money = (v) => v == null ? "–" : new Intl.NumberFormat([], { style: "currency", currency: u.currency, maximumFractionDigits: v < 1 ? 4 : 2 }).format(v);
  const tile = (label, value, note) => h("div.tile", {}, h("span", {}, label), h("b", {}, value), h("small", {}, note));
  const chart = (kind, name) => {
    const days = [...Array(30)].map((_, k) => new Date(Date.now() - (29 - k) * 864e5).toISOString().slice(0, 10)), by = Object.fromEntries(u.days.filter((d) => d.kind === kind).map((d) => [d.day, d.tokens_in + d.tokens_out])), top = Math.max(...days.map((d) => by[d] || 0));
    return card(name, top ? h("div.pad", {}, h("div.row.small.soft", {}, `${num(top)} at most`), h("div.histo.tall", { role: "img", "aria-label": `${name}: ${days.filter((d) => by[d]).map((d) => `${d} ${by[d]}`).join(", ")}` }, days.map((d) => h("div", { title: `${d}: ${num(by[d])} tokens` }, h("i", { style: `height:${by[d] ? Math.max(2, by[d] / top * 100) : 0}%` })))), h("div.row.small.soft", {}, h("span.grow", {}, days[0]), days.at(-1))) : h("p.pad.soft", {}, u.kinds.some((k) => k.kind === kind) ? "The service did not report any tokens for these calls." : "No calls in the last 30 days."));
  };
  show(h("div.page", {}, title("AI usage", "Calls to the AI service in the last 30 days."), h("div.tiles", {}, tile("Calls", num(t.calls), t.failed ? `${num(t.failed)} failed` : "none failed"), tile("Tokens", num(t.tokens_in + t.tokens_out), `${num(t.tokens_in)} in, ${num(t.tokens_out)} out`), tile("Cost", money(t.cost), t.cost == null ? "Set the prices to see it" : "from the prices you set"), tile("Answers reused", num(t.reused), "without a new call"), tile("Today", num(u.tokens_today), u.daily_limit ? `of ${num(u.daily_limit)} tokens` : "tokens, no daily limit")),
    h("div.cols", {}, chart("answer", "Tokens for answers, per day"), chart("embedding", "Tokens for embeddings, per day")),
    card("By person", u.people.length ? h("div.wrap", {}, h("table", {}, h("tr", {}, ["Name", "Calls", "Tokens in", "Tokens out", "Reused", "Failed", "Cost"].map((x, k) => h("th", { class: k ? "num" : "" }, x))), u.people.map((p) => h("tr", {}, h("td", {}, p.actor === "index" ? "Index (automatic)" : p.actor), [p.calls, p.tokens_in, p.tokens_out, p.reused, p.failed].map((x) => h("td.num", {}, num(x))), h("td.num", {}, money(p.cost)))))) : h("p.pad.soft", {}, "No calls yet.")),
    card("Latest calls", u.latest.length ? h("div.wrap", {}, h("table", {}, h("tr", {}, ["Time", "Who", "Kind", "Question", "Result", "Tokens", "Time taken"].map((x) => h("th", {}, x))), u.latest.map((e) => h("tr", {}, h("td.nowrap", {}, when(e.at)), h("td.nowrap", {}, e.actor), h("td", {}, e.kind === "answer" ? "Answer" : "Embedding"), h("td.any", {}, e.detail.question || ""), h("td.nowrap", {}, state({ ok: "OK", failed: e.detail.error || "Failed", reused: "Reused" }[e.status], { ok: "pass", failed: "fail" }[e.status])), h("td.num", {}, num(e.tokens_in + e.tokens_out)), h("td.num.nowrap", {}, e.ms ? `${(e.ms / 1000).toFixed(1)} s` : ""))))) : h("p.pad.soft", {}, "No calls yet."))));
}
