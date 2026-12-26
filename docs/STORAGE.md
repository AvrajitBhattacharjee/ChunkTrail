# Where ChunkTrail stores its data, and how to move it to PostgreSQL

**Today:** one SQLite file for all data, and a folder for the files. No database server is needed.
**PostgreSQL is not built in.** There is no setting that switches to it. This page lists what has to change, and
[postgres_schema.sql](postgres_schema.sql) holds the tables, tested as described in [What was tested](#what-was-tested).

- [What is stored where](#what-is-stored-where)
- [The way of one document](#the-way-of-one-document)
- [Tables](#tables)
- [What is only in memory](#what-is-only-in-memory)
- [Backup, restore and removal](#backup-restore-and-removal)
- [When to move to PostgreSQL](#when-to-move-to-postgresql)
- [How to move, step by step](#how-to-move-step-by-step)
- [What was tested](#what-was-tested)

## What is stored where

Everything is under the `data` folder. `CHUNKTRAIL_DATA` sets another place.

```
data/
├── chunktrail.db               all tables below
├── chunktrail.db-wal, -shm     SQLite's own working files while the server runs; they belong to the database
└── files/
    └── DOC_00001/
        ├── source.pdf          the original file, unchanged (.pdf, .docx or .txt)
        └── assets/
            └── image_0077.png  figures found in the document, by chunk number
```

| What | Where | Written by |
|---|---|---|
| Original file | `files/<document>/source.<type>` | `Service._store` in `chunktrail/service.py` |
| Figures | `files/<document>/assets/image_<chunk>.<type>` | `Service._save` |
| Documents, fields, chunks, checks | database | `chunktrail/service.py` |
| Events and audit trail | database | `event` and `audit` in `chunktrail/store.py` |
| Passages and their word index, vectors | database | `chunktrail/ai/index.py` |
| Answers kept for reuse (the latest 2,000) | database | `chunktrail/ai/answer.py` |
| Log of AI calls, with the question text | database | `chunktrail/ai/provider.py` |
| Document types | `config/doctypes.yaml`; changes made in the UI are in the database and win | `Service.save_type` |
| Keys, passwords, AI settings | environment or `.env`, never in the database | `chunktrail/config.py` |
| ZIP packages, page pictures, pictures of tables | nowhere: made from the stored file for each request | `chunktrail/export.py`, `main.py` |
| Watched folder | `CHUNKTRAIL_INBOX`; read files move to its `done` or `rejected` folder | `chunktrail/background.py` |
| The access key in the browser | session storage, gone when the tab is closed | `static/app.js` |

Emails are not kept as such: each attachment becomes a document, and sender, subject and date go into its `meta`.

As an example, 56 real documents with 3,300 pages take 107 MB in the database, 120 MB for the originals and 103 MB for
772 figures.

## The way of one document

```
 STEP                              FILES FOLDER       DATABASE TABLES

 file arrives                 -->  source.pdf         documents, audit
     |
 waiting line (in memory)
     |
 read, extract, chunk,        -->  assets/image_*     chunks, fields, checks, bands, search,
 compare, check                                       events, audit
     |
 approved?  -- no -->  waits for a person, then the same question again
     |
    yes                       -->                     documents, events, audit
     |
 passages                     -->                     ai_docs, passages, passage_words
     |
 vectors (AI service on)      -->                     vectors, ai_log
     |
 search and answers           -->                     answers, ai_log
```

1. **Import.** The SHA-256 is compared with the last version. A new file gets a row in `documents` with status `queued`,
   and its original is written to `files`. Both happen before the caller gets an answer.
2. **Processing.** One worker takes documents in order. When it is done, one transaction replaces the chunks, fields,
   checks and search entries, and adds the audit entry and the event. A reader sees all of it or nothing.
3. **Decision.** Approval by rule or by a person changes the status, and an older approved version becomes `superseded`.
4. **Index.** A background loop compares approved documents with `ai_docs`. It writes the passages of a new version and
   removes those of the old one in one transaction, then embeds texts that have no vector yet.
5. **Events.** Each change adds a row to `events`. Callers read it by number; the webhook sender marks what it delivered.

After a crash, queued and half-processed documents are read again from the database at the next start.

## Tables

| Table | Holds | Notes |
|---|---|---|
| `documents` | one row per version: file name, checksum, type, status, stages, who decided | `doc_key` joins the versions; `id` is made from the number `n` |
| `chunks` | text, tables, figures, place on the page, hash, change since the last version | `stable_id` stays the same from version to version |
| `bands` | fingerprints for finding nearly equal text | the table with the most rows, some 16 per chunk |
| `fields` | extracted values, with original text, place and corrections | JSON in `data` |
| `checks` | result of each check, and who accepted a finding and why | |
| `doctypes` | document types changed in the UI | |
| `events` | what happened, for callers and the webhook | read by `seq` |
| `audit` | who did what | each entry holds the hash of the one before; triggers refuse changes |
| `search` | word index of the chunks | SQLite FTS5 |
| `ai_docs` | which document, in which state, has been turned into passages | |
| `passages` | texts for search and answers | `input` is what is embedded |
| `passage_words` | word index of the passages | SQLite FTS5 |
| `vectors` | one vector per text and model, as 4-byte floats | key is the hash of the text, so equal text is stored once |
| `answers` | answers that can be reused | valid for one state of the documents (`revision`) |
| `ai_log` | calls to the AI service: who, what, tokens, time, cost | |
| `ai_state` | passage sizes, and the counter that tells when the index changed | |

Times are text in UTC (`2026-12-26T09:03:15.560Z`), so they sort correctly. Lists and objects are JSON in text columns;
`JSON_COLUMNS` in `store.py` names them.

There are no foreign keys. The program removes dependent rows itself, always inside the same transaction.

## What is only in memory

| What | Where | After a restart |
|---|---|---|
| Waiting line of documents | `Service.jobs` | filled again from `documents` |
| Copy of all vectors for search by meaning | `Index.matrix` | read again from `vectors` at the first search |
| Requests per user and minute | `main.py` | starts at zero |
| Pause after failed AI calls | `Breaker` in `ai/provider.py` | starts closed |

This is why **one server process** is the rule today. With two processes, each would have its own waiting line and its own
limits.

## Backup, restore and removal

- **Backup:** stop the server and copy the whole `data` folder. The database and `files` belong together. Do not copy
  `chunktrail.db` alone while the server runs: the newest changes may still be in `chunktrail.db-wal`.
- **Restore:** put the folder back and start the server.
- **Check:** `GET /api/v1/audit` recalculates the whole audit chain.
- **Removal:** nothing is deleted by itself. A withdrawn document leaves search and answers, but its rows and files stay, as
  do vectors of old texts and the log of AI calls. Decide how long you may keep them.

## When to move to PostgreSQL

Stay with SQLite for one server and one team; it is simple and was fast enough in all our measurements. PostgreSQL makes
sense when you need one of these:

- several server processes, or failover to a second machine
- a managed database with point-in-time restore, for example Azure Database for PostgreSQL
- reporting tools that read the tables while the server runs
- far more than 100,000 passages, together with a vector index

## How to move, step by step

Almost all database access goes through the `Store` class, so the work is limited. These are the places to change.

### 1. Create the tables

```
psql "$DATABASE_URL" -f docs/postgres_schema.sql
```

### 2. Replace the connection in `chunktrail/store.py`

Use `psycopg` with a connection pool. Keep the interface: `tx()` for a write transaction, `all()` and `one()` for reading.

- Placeholders are `%s` instead of `?`. One place to convert them is enough, as no SQL text here contains a question mark
  or percent sign otherwise.
- Remove `PRAGMA journal_mode`, `BEGIN IMMEDIATE` and `executescript(SCHEMA)`.
- **Keep writers in line.** The audit chain and the order of `events` depend on it. SQLite allows one writer at a time;
  PostgreSQL does not. Start each `tx()` with `SELECT pg_advisory_xact_lock(1)`. Without it, two transactions can take the
  same audit number, and an event with a lower number can appear after a caller has already read past it.
- `Index._vectors` calls `store._connect()`, and `verify_audit` calls `sqlite3.connect()`. Both need the new connection.

### 3. Change the statements that only SQLite knows

| Today | Where | PostgreSQL |
|---|---|---|
| `INSERT OR REPLACE` | `service.py` (`doctypes`, `fields`), `ai/index.py` (`ai_state`, `vectors`), `ai/answer.py` (`answers`) | `INSERT … ON CONFLICT (key) DO UPDATE SET …` |
| `cursor.lastrowid` | `Service._store`, `Index.sync` | `INSERT … RETURNING n` |
| `INSERT INTO search VALUES(?,?,?,?)` | `Service._save` | name the columns: `(chunk_id, doc_id, heading, body)` |
| `rowid` of `passage_words` | `ai/index.py` | the column `n` |
| `… MATCH ?` for one word | `Index.by_word` | `words @@ plainto_tsquery('chunktrail', %s)` |
| `bm25(passage_words, 3, 1)` | `Index.by_word` | `rank_passages(%s)` with a list of words |
| `bm25(search, …)` with `MATCH` | `Service.search` | `rank_chunks(%s, true)`; `false` when any word is enough |
| `snippet(search, …)` | `Service.search` | `ts_headline('chunktrail', body, query, 'StartSel=…, StopSel=…')`, with the characters 2 and 3 as marks |

The other 92 of the 107 statements that the tests run are accepted by PostgreSQL as they are. Two things to watch: in
`ai/index.py` the driver may need `%s::text` in `d.decided_at || '|' || ?`, and `SUM` and `AVG` can return `Decimal` in
Python.

### 4. Do not change these

- **`audit.detail` stays text.** The checksum covers its exact characters. `JSONB` sorts the keys, and then
  the whole chain counts as broken. The same goes for `at`: do not turn it into a timestamp.
- **Do not use `ts_rank`.** PostgreSQL's own ranking found clearly fewer right passages (see below). That is why the
  schema brings its own ranking functions.
- **The text search settings.** They keep words such as "not", and cut "0.9" and "QA-SOP-0142" the way the program expects.

### 5. Copy existing data

Stop the server, then copy table by table. Read `search` and `passage_words` with their columns, and `rowid` as `n`.

- Copy by column name. A database from an earlier version may have a column that is no longer used (`removed`).
- Leave out `words` and `size` in the two search tables; PostgreSQL fills them.
- PostgreSQL text cannot hold the character with the number 0. Remove it if it occurs. In our data it did not, and it
  must not be removed from `audit`, because that breaks the chain there.
- Set the counters afterwards, otherwise the next document gets a number that is taken:

  ```sql
  SELECT setval(pg_get_serial_sequence('documents', 'n'), (SELECT max(n) FROM documents));
  -- the same for checks.id, events.seq, passages.n and ai_log.id
  ANALYZE;
  ```

- Compare the row counts, and call `GET /api/v1/audit` to see that the chain is intact.

### 6. Files

The files can stay in a folder. If several servers use them, that must be a shared folder, or object storage such as Azure
Blob Storage or S3. These are the places that touch files:

- `Service._store` writes the original, `Service.source` finds it
- `Service._save` replaces the figures
- `main.py` sends a figure (`/documents/{id}/assets/{name}`) and draws a page
- `export.py` reads the original and the figures for the ZIP

Do not put the files into the database: they are larger than all tables together and never change.

### 7. More than one server process

PostgreSQL alone does not make this possible. Also needed:

- the waiting line in the database: take the next row with `SELECT … FOR UPDATE SKIP LOCKED`, but never two versions of the
  same `doc_key` at a time
- one process only for the index loop, the webhook sender and the watched folder, for example with `pg_try_advisory_lock`
- request limits in a shared place, such as Redis or the API gateway

### 8. Vectors, later

`vectors` keeps the raw numbers as `BYTEA`, so the exact search in memory works on unchanged. For far more passages, the
`pgvector` extension can search in the database. An index needs a fixed size per model, and `vector` columns can be indexed
up to 2,000 numbers; larger ones need `halfvec`. An index is approximate, so compare its results with the exact
search first. This step was not tested here.

### 9. Test

`real_docs/retrieval.py` measures the search with questions whose answers are known. Run it before and after the move.
The numbers should be the same. The tests in `tests/` use SQLite today and need a PostgreSQL to run against.

## What was tested

The schema was loaded into PostgreSQL 16.15 with a copy of a real database: 56 documents, 9,768 chunks, 7,689 passages,
7,603 vectors.

| Check | Result |
|---|---|
| Number of rows in all 16 tables | the same |
| Audit chain, recalculated from PostgreSQL | intact, 747 entries |
| Changing, deleting or emptying `audit` | refused |
| Next document number after setting the counter | correct |
| SQL statements that the 138 tests run | 92 of 107 accepted unchanged; the other 15 are in steps 2 and 3 |
| Passages found for single words | the same for 472 of 479 words |
| Best 5 passages for 73 questions, `rank_passages` | the same and in the same order for 72 |
| Best 5 chunks for 80 searches, `rank_chunks` | the same for 79 |

Right passage among the best 5, for the same 73 questions:

| Ranking | Found | Time per question |
|---|---|---|
| SQLite, as today | 55 | 0.05 s |
| `rank_passages` | 55 | 0.23 s |
| `ts_rank` | 45 | 0.03 s |
| `ts_rank_cd` | 39 | 0.07 s |

`rank_passages` looks at every passage that holds one of the words, so its time grows with the number of passages. If
that becomes too slow, an extension with a BM25 index is the next step; none was tested here.

**Not tested:** ChunkTrail itself running on PostgreSQL, since the Python changes above are not made. Expect to find
small differences while doing so.
