"""SQLite storage. Every change and its audit entry share one transaction.

The database is one file, data/chunktrail.db. Original files and figures are not in it;
they are in data/files (see Service.source and Service._save in service.py).

This module is the place to start for another database, such as PostgreSQL. docs/STORAGE.md
lists every change that needs, and docs/postgres_schema.sql has the tables.
"""

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(
  -- One row for each version. doc_key joins the versions of a document.
  n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, doc_key TEXT NOT NULL,
  external_id TEXT, version INTEGER NOT NULL, filename TEXT NOT NULL, kind TEXT NOT NULL,
  sha256 TEXT NOT NULL, size INTEGER NOT NULL, meta TEXT NOT NULL DEFAULT '{}',
  channel TEXT NOT NULL, status TEXT NOT NULL, doc_type TEXT, type_forced TEXT,
  type_conf REAL, type_scores TEXT NOT NULL DEFAULT '[]', title TEXT, pages INTEGER,
  page_sizes TEXT NOT NULL DEFAULT '[]', stages TEXT NOT NULL DEFAULT '[]',
  parse TEXT NOT NULL DEFAULT '{}', extra TEXT NOT NULL DEFAULT '[]',
  config_version TEXT, uploaded_by TEXT NOT NULL, created_at TEXT NOT NULL,
  decided_by TEXT, decided_at TEXT, comment TEXT, error TEXT,
  UNIQUE(doc_key, version));
CREATE TABLE IF NOT EXISTS chunks(
  id TEXT PRIMARY KEY, stable_id TEXT NOT NULL, doc_id TEXT NOT NULL, seq INTEGER NOT NULL,
  kind TEXT, path TEXT, text TEXT, rows TEXT, cell_conf TEXT, cell_boxes TEXT, caption TEXT, notes TEXT,
  asset TEXT, page_start INTEGER, page_end INTEGER, boxes TEXT, words INTEGER, conf REAL,
  hash TEXT, tags TEXT, change TEXT, dup_of TEXT, dup_score REAL);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id, seq);
CREATE INDEX IF NOT EXISTS chunks_hash ON chunks(hash);
-- Fingerprints for finding nearly equal text.
CREATE TABLE IF NOT EXISTS bands(band TEXT, chunk_id TEXT, doc_id TEXT);
CREATE INDEX IF NOT EXISTS bands_band ON bands(band);
CREATE INDEX IF NOT EXISTS bands_doc ON bands(doc_id);
CREATE TABLE IF NOT EXISTS fields(doc_id TEXT, pos INTEGER, name TEXT, data TEXT,
  PRIMARY KEY(doc_id, name));
CREATE TABLE IF NOT EXISTS checks(id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT, rule TEXT,
  label TEXT, status TEXT, severity TEXT, message TEXT, page INTEGER, chunk INTEGER, field TEXT,
  box TEXT, accepted_by TEXT, accepted_at TEXT, reason TEXT, UNIQUE(doc_id, rule));
CREATE TABLE IF NOT EXISTS doctypes(name TEXT PRIMARY KEY, spec TEXT, updated_by TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, type TEXT,
  doc_id TEXT, payload TEXT, attempts INTEGER DEFAULT 0, next_try REAL DEFAULT 0, delivered_at TEXT);
-- Each entry holds the hash of the one before. The hash covers the exact text of "detail".
CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY, at TEXT, actor TEXT, action TEXT,
  doc_id TEXT, detail TEXT, prev TEXT, hash TEXT);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'the audit trail cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'the audit trail cannot be changed'); END;
-- Word index of the chunks. FTS5 exists only in SQLite.
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
  chunk_id UNINDEXED, doc_id UNINDEXED, heading, body, tokenize='porter unicode61');

-- What the AI parts store: passages, their word index and vectors, answers, and the log of calls.
CREATE TABLE IF NOT EXISTS ai_docs(doc_id TEXT PRIMARY KEY, stamp TEXT NOT NULL, passages INTEGER, at TEXT);
CREATE TABLE IF NOT EXISTS passages(
  n INTEGER PRIMARY KEY, id TEXT UNIQUE, doc_id TEXT NOT NULL, seq INTEGER, kind TEXT, path TEXT,
  page_start INTEGER, page_end INTEGER, boxes TEXT, chunk_ids TEXT, caption TEXT, text TEXT, input TEXT,
  words INTEGER, hash TEXT);
CREATE INDEX IF NOT EXISTS passages_doc ON passages(doc_id, seq);
CREATE INDEX IF NOT EXISTS passages_hash ON passages(hash);
-- 4-byte floats, one after the other. Equal text has one vector for each model.
CREATE TABLE IF NOT EXISTS vectors(hash TEXT, model TEXT, vector BLOB, PRIMARY KEY(hash, model)) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS passage_words USING fts5(place, body, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS answers(key TEXT PRIMARY KEY, at TEXT, words TEXT, model TEXT, scope TEXT,
  revision INTEGER, vector BLOB, result TEXT);
CREATE TABLE IF NOT EXISTS ai_log(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, kind TEXT,
  model TEXT, status TEXT, tokens_in INTEGER, tokens_out INTEGER, ms INTEGER, cost REAL, detail TEXT);
CREATE INDEX IF NOT EXISTS ai_log_at ON ai_log(at);
CREATE TABLE IF NOT EXISTS ai_state(name TEXT PRIMARY KEY, spec TEXT);
"""
JSON_COLUMNS = {"meta", "type_scores", "page_sizes", "stages", "parse", "extra", "path",
                "rows", "cell_conf", "cell_boxes", "notes", "boxes", "tags", "payload", "detail", "data",
                "spec", "box", "chunk_ids", "result"}
GENESIS = "0" * 64                              # stands before the first audit entry


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _row(cursor, row):
    out = {}
    for col, value in zip(cursor.description, row):
        name = col[0]
        out[name] = json.loads(value) if name in JSON_COLUMNS and value is not None else value
    return out


def _entry_hash(prev, at, actor, action, doc_id, detail, seq):
    body = json.dumps([prev, seq, at, actor, action, doc_id, detail], ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.RLock()
        with self.tx() as db:
            db.executescript(SCHEMA)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = _row
        return db

    @contextmanager
    def tx(self):
        """A write transaction. Writers take turns; the audit chain and the order of events need that."""
        with self.lock:
            db = self._connect()
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("BEGIN IMMEDIATE")
                yield db
                if db.in_transaction:
                    db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            finally:
                db.close()

    def all(self, sql, *args):
        """Read rows as dictionaries. Readers do not wait for a writer (WAL)."""
        db = self._connect()
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def one(self, sql, *args):
        rows = self.all(sql, *args)
        return rows[0] if rows else None


def audit(db, actor, action, doc_id=None, **detail):
    last = db.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
    at, body = now(), dumps(detail)
    db.execute("INSERT INTO audit VALUES(?,?,?,?,?,?,?,?)", (
        seq, at, actor, action, doc_id, body, prev,
        _entry_hash(prev, at, actor, action, doc_id, body, seq)))


def verify_audit(store):
    db = sqlite3.connect(store.path)
    try:
        prev, count = GENESIS, 0
        for seq, at, actor, action, doc_id, detail, p, h in db.execute(
                "SELECT * FROM audit ORDER BY seq"):
            count += 1
            if (seq != count or p != prev
                    or h != _entry_hash(prev, at, actor, action, doc_id, detail, seq)):
                return {"ok": False, "entries": count, "broken_at": seq, "head": None}
            prev = h
        return {"ok": True, "entries": count, "broken_at": None, "head": prev}
    finally:
        db.close()


def event(db, kind, doc, **extra):
    db.execute("INSERT INTO events(at, type, doc_id, payload) VALUES(?,?,?,?)", (
        now(), kind, doc["id"], dumps({
            "document_key": doc["doc_key"], "external_id": doc["external_id"], "version": doc["version"],
            "filename": doc["filename"], "meta": doc["meta"], **extra})))
