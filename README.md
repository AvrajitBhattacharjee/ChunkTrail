# ChunkTrail

Turns PDF, Word and text documents into checked, traceable data. It recognises the document type, reads fields and
tables, splits the text into chunks that point back to their place on the page, compares versions, checks
results against limits, approves what passes every check, and sends only the exceptions to a person. Approved
documents can be searched and questioned here, or go to your own AI system as a ZIP, as passages or with vectors.

It was written from scratch from a list of publicly described features of commercial document processing
products. It contains no code, text or design from any of them and is not affiliated with their makers.

**Using ChunkTrail?** It is free under the [MIT licence](LICENSE); keep the copyright notice in your copy. Please also
let me know what you use it for by [opening an issue](https://github.com/AvrajitBhattacharjee/ChunkTrail/issues/new).
That is a request, not a condition, and it helps me decide what to improve.

Reading, extraction and checks are rules and use no language model. An AI service for embeddings and
answers is optional, and off until you switch it on. Scans need the optional OCR add-on, which runs small neural
networks on your own machine.

## See it work

All screens are from the real program, with the fictional sample documents that come with it. Waiting times are cut.

**Load documents, and look only at the exceptions**

![Sample documents are loaded, checked, and a wrong result in a certificate is shown on the page](docs/images/review.gif)

**From the page to fields, chunks and changes between versions**

![Extracted fields and chunks are highlighted on the page, and version 2 is compared with version 1](docs/images/compare.gif)

**Ask a question and open the source** (needs an AI service)

![A question is answered with a source, and the source opens at its place on the page](docs/images/ask.gif)

**Take only the parts your application needs**

![The AI pipeline page, the passage tester and the integration page](docs/images/parts.gif)

## Start

You need Python 3.11 or newer; it was tested with 3.13 on Windows.

```powershell
git clone https://github.com/AvrajitBhattacharjee/ChunkTrail.git
cd ChunkTrail
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pip install -r requirements-ocr.txt   # optional, for scans
.venv\Scripts\python -m chunktrail
```

Open http://127.0.0.1:8095 and choose **Load sample documents**. The API reference is at `/docs`. The OCR add-on
downloads its models the first time it reads a scan; after that it works offline.

Without `CHUNKTRAIL_KEYS` the server runs in demo mode: three sample users, this computer only.

## Pipeline

| Stage | What happens |
|---|---|
| Import | API, UI, email file (`.eml`) or a watched folder. PDF, `.docx` and `.txt`, any number of pages. The file is stored with its SHA-256. |
| Read | Text, headings, lists, tables and images with positions. Tables are joined across pages. |
| Classify | Scores each document type by its known phrases. A person can override it. |
| Extract | Fills the configured fields. Other "Label: value" pairs that look like real labels are returned as additional fields. |
| Chunk | One topic per chunk. Tables stay whole, with caption and footnotes. |
| Compare | Finds changes since the last version, and repeated text in other documents. |
| Validate | Required values, dates, limits, signatures, sections. Unclear cases go to a person. |
| Review | Approved by rule when every check passes. Otherwise a person corrects or accepts each finding. |
| Export | JSON, JSONL, CSV, XML, DITA or a ZIP package. |

Every word in the file is counted and compared with the output. Lost text shows up as a failed check.

### When a person is needed

By default a document that passes every check is approved at once, recorded in the audit trail as "automatic rule".
It waits for a person when text is missing or hard to read, a required value is absent or contradictory, the type is
unclear, or a check of the document type fails. An approved document can be reopened, corrected and approved again.

Passing the checks does not prove that every value was read correctly. Where a person must always decide, such as
for batch records, add `review: always` to the document type, or set `CHUNKTRAIL_REVIEW=always` for all types.

## Using it from another application

`examples/caller.py` is a complete client. All calls send an `X-API-Key` header.

1. **Submit.** `POST /api/v1/documents` with `file`, your own `external_id`, and optional `metadata` (JSON).
   The answer is `202` with a document ID. Sending the same `external_id` again adds a version. Sending an
   unchanged file returns the existing document with `already_known: true`.
2. **Wait.** Read `GET /api/v1/events?after=<last seq>`, or receive the same events by webhook. Types:
   `document.processed`, `.approved`, `.rejected`, `.reopened`, `.superseded`, `.withdrawn`,
   `.failed`. The Integration page in the UI shows these steps with commands to copy.
3. **Fetch.** `GET /api/v1/documents/{id}/result` for everything as JSON, or `/package` for the ZIP.
4. **Update your index.** `GET /api/v1/documents/{id}/changes` lists the chunks to write and to delete. A chunk
   keeps its `stable_id` from version to version, so unchanged chunks need no work. If you index approved
   documents only, pass `?since=<replaces>` from the `document.approved` event. If an event has `rerun: true`,
   write all chunks again and delete entries that are not in `current_ids`.

Webhook requests carry `X-ChunkTrail-Signature: sha256=<HMAC of the body>`. Failed deliveries are retried with
growing delays; the event feed always has the full history. Events can arrive more than once, so use `seq`.

### Search

`GET /api/v1/search?q=…` searches the newest processed version of each document. Add `approved_only=true` to
search approved versions only. A newer version replaces the old one in results, and withdrawn documents disappear.
This search is by word. For search by meaning, see the next section.

### AI: passages, embeddings, search and answers

Each part is a call of its own, so an application can use one of them, some or all. The AI pipeline page in the UI
shows their state, lets you try each one and has the commands to copy.

| Your setup | Call | AI service needed |
|---|---|---|
| Answers with sources from ChunkTrail | `POST /api/v1/ai/answers` | embedding (optional) and chat model |
| Your own language model on our search | `POST /api/v1/ai/search` | embedding model for search by meaning |
| Your own search, answers from ChunkTrail | `POST /api/v1/ai/answers` with `passages` | chat model |
| Your own vector store | `GET /api/v1/documents/{id}/passages?vectors=true&format=jsonl` | embedding model |
| Your own embedding model | `GET /api/v1/documents/{id}/passages` | none |
| Your own text divided into passages | `POST /api/v1/ai/passages` with `text` | none |
| Vectors for any text | `POST /api/v1/ai/embeddings` | embedding model |
| Your own everything | the ZIP package | none |

How it works:

- **Passages** are made from the chunks. Short neighbours are joined, long text is cut at sentences with an overlap,
  and every part of a table repeats its caption and column names. An administrator can change the sizes, and the
  Passages tab shows the effect on a document first. `passage_id` stays the same from version to version, and `hash`
  changes when the text does.
- **The index** holds the approved version of each document. It compares itself with the documents every few seconds,
  so it also recovers after a restart. A new version replaces the old one in one step; withdrawn and reopened documents
  leave it. Equal text is embedded once.
- **Search** ranks by word and by meaning. After three passages found by word comes one found by meaning
  (`CHUNKTRAIL_AI_WORD_PLACES`). `mode` can also be `word` or `meaning`, and `filters` limits a call to types,
  documents or your own IDs. Without an AI service, or when it is down, search goes on by word and says so in `note`.
- **Answers** use the best passages only, with a source after each statement, or say that the documents do not hold
  the answer. Rules then check that each cited source exists, that no statement is without one and that each number
  stands in the source it cites. The result is in `checks`. It cannot tell whether a sentence is understood correctly,
  so show the source next to the answer.
- **Answers are reused** when the question and the passages are the same, or when the question has the same key words
  in another order or phrasing. "Adults" and "children", other numbers or a "not" always lead to a new answer.
- **The gateway** to the AI service repeats failed calls, at most 3 attempts, and pauses after 5 failures in a row.
  Limits per person and day apply. Every call is logged with person, question, tokens, time and cost for administrators
  (`GET /api/v1/ai/usage`).

To connect a service, put the settings in the environment, or copy `.env.example` to `.env` and fill it in:

```
CHUNKTRAIL_AI=azure
AZURE_OPENAI_ENDPOINT=https://YOUR-NAME.openai.azure.com
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_MODEL=your-chat-deployment
AZURE_OPENAI_EMBEDDING_MODEL=your-embedding-deployment
```

For OpenAI, or a gateway with the same interface, use `CHUNKTRAIL_AI=openai` with `OPENAI_API_KEY`, `OPENAI_MODEL`,
`OPENAI_EMBEDDING_MODEL` and optionally `OPENAI_BASE_URL`. Passages of all approved documents and the questions are then
sent to that service, so use one that is allowed for them.

### ZIP package

```
chunktrail_export_20261225_batch01.zip
├── metadata.xml                    batch summary, checksums, audit trail
└── DOC_00001/
    ├── DOC_00001_extracted.xml     fields, tables, checks; points to the files below
    ├── sections/section_0002.xml
    └── assets/table_p2_01.png, figure_p1_0009.png
```

Pictures of tables have 32 colours, and photos are sent as JPEG; the exact figures stay on the server
(`/documents/{id}/assets/{name}`). The original file is left out to keep the ZIP small; add `?include_source=true` to get it. With
`?include_images=false` the ZIP holds XML only, and the XML then has no picture links.

`POST /api/v1/packages` puts several documents in one ZIP. The XML follows `schema/document-export-1.0.xsd`.
`bbox` is `x0,top,x1,bottom` in points from the top left of the page. Word files have no pages, so no positions.

Tables have exactly one heading row, with stacked headings joined ("Study 1 Placebo"). It is empty when the table
prints no headings, as in a form; the XML then names the columns Label and Value.

### Who does what

| Step | Done by |
|---|---|
| Read, extract, check, chunk | ChunkTrail. Each chunk has its heading path, page, position and a `stableId` |
| Passages of the right size for search and prompts | ChunkTrail (`/passages`), or the caller from the ZIP |
| Embeddings and vector storage | ChunkTrail when an embedding model is connected, or the caller |
| Find out what changed in a new version | ChunkTrail (`/changes`, or the same `stableId`) |
| Search and answers | ChunkTrail (`/ai/search`, `/ai/answers`), or the caller |

### Where the data is

Everything is on disk in the `data` folder (`CHUNKTRAIL_DATA`): `chunktrail.db` (SQLite) holds documents, fields,
chunks, checks, events, the audit trail, the search index, passages, vectors, stored answers and the AI log; `files` holds the original files and figures. ZIP packages
are built when they are asked for and not stored. Only the waiting line, the request counters and a copy of the vectors are in
memory; after a restart they are read back from the database. Back up the whole folder while the server is stopped.

### Build your own from the ZIP

`examples/rag.py` is a small, complete search and question application on top of the package, for callers that want to
keep every AI step on their side. It uses only the standard library.

```powershell
python examples/rag.py ingest result.zip        # load a package
python examples/rag.py sync                     # or follow the server: new, reopened and withdrawn documents
python examples/rag.py ask "How warm must the rinse water be?"
```

It reads the XML, follows its links to the sections and pictures, and stores each section, table and set of extracted
values with file, version, page and position. Long tables are split between rows, and each row carries its column
names. When a new version arrives, only passages whose `stableId` or text changed are embedded again. If an
embedding model is set up later, or replaced, the next run embeds what is missing.

Without further settings it searches by word and prints the passages. With `AZURE_OPENAI_ENDPOINT`,
`AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_EMBEDDING_MODEL` and `AZURE_OPENAI_MODEL` it also searches by
meaning and writes an answer that cites its sources; the passages are then sent to that service. To use another
database or model, replace `find`, `embed` and `ask`. The AI path of this
example has only been tested with a stand-in for the service.

`confidence` is a rule-based score: how sure the text recognition was, times how clearly the label matched. It is
not a measured probability.

### Storage and PostgreSQL

Data is in one SQLite file, and files are in a folder. [docs/STORAGE.md](docs/STORAGE.md) explains every table and file,
the way of a document from import to search, backup, and what to change to use PostgreSQL. PostgreSQL is not built in;
[docs/postgres_schema.sql](docs/postgres_schema.sql) has the tables and ranking functions, tested with real data.

## Other kinds of documents

Types are defined in YAML, in `config/doctypes.yaml` or on the **Document types** page (administrators). No code or
training is needed:

```yaml
label: Stability report
match: {stability report: 6, study: 1}
fields:
  StudyNumber: {labels: [Study No, Study Number], required: true}
  StartDate: {labels: [Study Start], type: date}
checks:
  - {type: limits, limit: [specification], result: [result]}
```

For values that only stand in a sentence, add `phrases` with the value in brackets, for example
`phrases: ["The applicant (.+?) submitted"]`. For values that stand under a heading, add `headings`, for example
`headings: [Name of the medicinal product]`. Ready-made types: SOP, certificate of analysis, batch record, US and EU
product information, assessment report, clinical protocol, statistical analysis plan, informed consent, inspection
report, guideline, safety data sheet and reference material certificate. Anything else is still read, chunked and
searchable as a general document.

Field types: `text`, `date`, `number`, `signature`. Checks: `limits`, `filled`, `different`, `sections`,
`date_order`, `not_past`.

## Accuracy

### Real documents

50 public documents from regulators and trial registers (FDA, EMA, WHO, ICH, NIST, ClinicalTrials.gov), up to 613 pages,
went through a running server. The answers were written down from the pages, and compared with what a caller gets: the
fields and table cells in the XML, and the passages `examples/rag.py` finds by word search.

| Answer set | Fields | Table cells | Question answered by the best 5 passages | By the first passage |
|---|---|---|---|---|
| First, used while the rules were written | 77 of 79 (97%) | 45 of 46 (98%) | 28 of 30 (93%) | 20 of 30 |
| Second, looked at during the work | - | 28 of 30 (93%) | 11 of 12 (92%) | 9 of 12 |
| **Third, random pages, scored once** | - | **23 of 24 (96%)** | **8 of 10 (80%)** | 3 of 10 |

The third line is the one to expect for new documents, but it is a small sample from the same 50 files, so take it as a
rough figure. The fields have no such independent test. A cell counts as right when its value stands in the right row
and its column name holds the expected words; the column name itself can still be untidy.

46 of the 50 were approved without a person. The other four had scanned text that was hard to read or an unclear type.
Approval means that the checks passed, not that every value is right: some approved documents hold a wrong cell.

### Search by word and by meaning

The same questions on the 7,689 passages made here, with a small embedding model (768 numbers per passage). A question counts
when one of the best 5 passages is the right one. The reworded questions use everyday words that the documents do not.

| Questions | By word | By meaning | Both merged (default) |
|---|---|---|---|
| First set | 28 of 30 | 25 of 30 | 28 of 30 |
| Second set | 10 of 12 | 6 of 12 | 11 of 12 |
| Third set | 8 of 10 | 6 of 10 | 9 of 10 |
| Reworded | 9 of 21 | 13 of 21 | 10 of 21 |

Merging was as good as words or better in every set, but only a little better on reworded
questions; there `mode: meaning` found more. The way of merging was changed after a first look at the third set, so that
line is no longer independent. A larger embedding model will change these numbers, so measure yours with
`real_docs/retrieval.py` (`--heldout`, `--final`, `--reworded`, `--answers`).

### Answers

A small run with a small chat model: 10 questions from the third set and 8 whose answer is not in the documents, all
read by hand. 9 of the 10 answers were right. The other gave the number of patients who stopped treatment because of
nausea instead of all patients with nausea: the right table was not among the passages, and **the rule checks passed
it**, because the numbers did stand in the cited source. For 7 of the 8 other questions it said that the documents do
not hold the answer; for the eighth it rightly quoted that no dose is established. This is too small a test to promise
a rate. Measure your own model and questions before people rely on the answers.

To repeat it: start the server, then

```powershell
.venv\Scripts\python real_docs/load.py
.venv\Scripts\python real_docs/accuracy.py --score          # also --heldout and --final
```

### Generated certificates

`python benchmark/run.py 30` builds certificates of analysis with varied labels, layouts, dates, values and scan
quality, and compares the output with the known answers.

| Group | Documents | Fields | Table cells | Limit verdicts | Failures shown as pass |
|---|---|---|---|---|---|
| PDF, tables with lines | 30 | 100% | 100% | 100% | 0 |
| PDF, tables without lines | 30 | 100% | 100% | 100% | 0 |
| Word | 30 | 100% | 100% | 100% | 0 |
| Scan, tables with lines | 18 | 100% | 98.8% | 100% | 0 |
| Scan, tables without lines | 18 | 100% | 99.7% | 100% | 0 |

These are clean, of one type and made by this project, so they show that nothing broke, not how real files do.

No comparison with any commercial product has been made. Measure on your own documents before relying on it.

## Limits

- Everyone with a key can search and question every approved document. There are no access rights per document.
- The search by meaning compares a question with every vector in memory. That is fast up to some 100,000 passages on one
  server; for more, load the passages into a vector database.
- Answers are for one question at a time, without a conversation, and arrive complete, not word by word.
- Not a validated GxP system. The audit trail, roles and review steps help, but 21 CFR Part 11 or Annex 11 compliance
  depends on your own validation, procedures, identity management and electronic signatures.
- The audit chain shows edits to past entries. It cannot show that the newest entries were cut off, so store the
  latest hash (it is in every package) somewhere else.
- Tables with missing lines between rows, and headings that wrap over several rows, can come out with joined cells or
  untidy column names. This does not always stop automatic approval.
- Building the ZIP takes a few seconds for a long document, and up to a minute for one with hundreds of tables.
- Handwriting and text inside pictures are not read. Scans must be upright. Tables without any lines are found only
  when they have three or more aligned columns. Tables inside tables and packaging artwork may be read in the wrong order.
- Automatic heading and list numbers in Word files are not in the output.
- Old `.doc` files must be saved as `.docx` first. Excel and PowerPoint are not supported.
- FHIR export, FTP import and trained extraction models are not included. An FTP server can write to the watched folder.
- Documents are processed one at a time on one server; long PDFs use several processors. A scanned page takes a few
  seconds.
- Files and database are not encrypted. Use disk encryption, and HTTPS through a reverse proxy.

## Settings

| Variable | Meaning | Default |
|---|---|---|
| `CHUNKTRAIL_KEYS` | `name:role:key` entries, comma separated. Roles: viewer, reviewer, admin | demo mode |
| `CHUNKTRAIL_DATA` | Folder for files and database | `data` |
| `CHUNKTRAIL_INBOX` | Folder to watch for new files | off |
| `CHUNKTRAIL_WEBHOOK_URL`, `CHUNKTRAIL_WEBHOOK_SECRET` | Where to send events, and the signing key | off |
| `CHUNKTRAIL_WEBHOOK_ATTEMPTS` | Delivery attempts per event | 5 |
| `CHUNKTRAIL_MAX_UPLOAD_MB`, `CHUNKTRAIL_MAX_PAGES` | Upload limits; 0 pages means no limit | 200, 0 |
| `CHUNKTRAIL_REVIEW` | `exceptions`, or `always` to have a person decide on every document | exceptions |
| `CHUNKTRAIL_WORKERS` | Processes that read one long PDF | half the processors, at most 4 |
| `CHUNKTRAIL_RPM`, `CHUNKTRAIL_UPLOADS_PM` | Requests and uploads per user per minute | 900, 60 |
| `CHUNKTRAIL_AI` | `azure`, `openai` or `off` | off |
| `CHUNKTRAIL_AI_RPM`, `CHUNKTRAIL_AI_DAILY_TOKENS` | AI requests per user per minute; tokens per day for all, 0 for no limit | 30, 0 |
| `CHUNKTRAIL_AI_PRICE_IN`, `_PRICE_OUT`, `_PRICE_EMBED`, `_CURRENCY` | Prices per million tokens, to show the cost | not set, USD |
| `CHUNKTRAIL_AI_TIMEOUT`, `_ATTEMPTS`, `_PARALLEL` | Seconds per call, attempts per call, calls at a time | 60, 3, 4 |
| `CHUNKTRAIL_AI_BREAKER_FAILURES`, `_BREAKER_SECONDS` | Failures in a row before a pause, and its length | 5, 30 |
| `CHUNKTRAIL_AI_WORD_PLACES` | Passages found by word for each one found by meaning | 3 |
| `CHUNKTRAIL_AI_TEMPERATURE` | Sent to the chat model when set | not sent |
| `CHUNKTRAIL_AI_QUERY_PREFIX`, `_PASSAGE_PREFIX` | Text some embedding models want in front of questions and passages | none |
| `CHUNKTRAIL_ENV_FILE` | Another file with these settings | `.env` |
| `CHUNKTRAIL_OCR` | `off` disables OCR | on if installed |
| `CHUNKTRAIL_OCR_THREADS` | Processor threads for OCR | a third, at most 4 |

## Tests

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```
