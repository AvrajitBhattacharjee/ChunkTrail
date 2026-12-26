"""The pipeline and the document life cycle."""

import email
import email.policy
import hashlib
import logging
import queue
import re
import threading
import time
from pathlib import Path

from PIL import ImageDraw

from . import parsing
from .config import ConfigError, check_type, load_doctypes
from .parsing.model import ParseError
from .parsing.pdf import render_page
from .parsing.text import decode
from .pipeline.chunk import build_chunks, coverage
from .pipeline.classify import classify
from .pipeline.dedupe import THRESHOLD, bands, match_versions, similarity
from .pipeline.extract import extract, make_field
from .pipeline.validate import validate
from .store import Store, audit, dumps, event, now

log = logging.getLogger("chunktrail")
BY_RULE = "automatic rule"
COMMON = set("a an and are as at be by can do does for from has have how in is it its of on or should "
             "that the there this to was were what when where which who why will with".split())
STAGES = [("import", "Import"), ("parse", "Read"), ("classify", "Classify"),
          ("extract", "Extract"), ("chunk", "Chunk"), ("dedupe", "Compare"),
          ("validate", "Validate"), ("review", "Review"), ("export", "Export")]
BLOCKING = "severity='error' AND status!='pass' AND accepted_by IS NULL"
CURRENT = ("d.n = (SELECT MAX(x.n) FROM documents x WHERE x.doc_key=d.doc_key "
           "AND x.status IN ('needs_review','approved','withdrawn')) AND d.status!='withdrawn'")
APPROVED = "d.status='approved'"


class ServiceError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def _rounded(rows):
    return [[c and [c[0], *(round(v, 4) for v in c[1:])] for c in r] for r in rows]


def sniff(data, filename):
    ext = Path(filename).suffix.lower()
    if data[:1024].lstrip().startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04") and b"word/" in data and ext in (".docx", ".docm", ""):
        return "docx"
    if ext == ".eml":
        return "eml"
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise ServiceError(415, "This is an old .doc file or a password-protected file. "
                                "Save it as .docx or PDF first.")
    if ext == ".txt" and decode(data) is not None:
        return "txt"
    raise ServiceError(415, "Only PDF, Word (.docx), text (.txt) and email (.eml) files are accepted.")


def _n(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def clean_name(name):
    name = re.split(r"[\\/]", name or "")[-1]
    return re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name).strip(". ")[:180] or "document"


class Service:
    def __init__(self, settings):
        self.settings = settings
        self.files = Path(settings.data_dir) / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self.store = Store(Path(settings.data_dir) / "chunktrail.db")
        self.config = self._load_config()
        # One worker keeps versions in order and comparisons repeatable.
        self.jobs = queue.Queue()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._work, daemon=True)

    def start(self):
        for d in self.store.all("SELECT id FROM documents WHERE status IN "
                                "('queued','processing') ORDER BY n"):
            self.jobs.put(d["id"])
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.jobs.put(None)
        if self.thread.is_alive():
            self.thread.join(timeout=30)

    def _work(self):
        while not self.stopping.is_set():
            doc_id = self.jobs.get()
            if doc_id is not None:
                self.process(doc_id)

    # ---- document types ----

    def _load_config(self):
        return load_doctypes({r["name"]: r["spec"] for r in self.store.all(
            "SELECT name, spec FROM doctypes")})

    def save_type(self, name, spec, actor):
        try:
            check_type(name, spec)
        except ConfigError as exc:
            raise ServiceError(422, str(exc)) from exc
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO doctypes VALUES(?,?,?,?)",
                       (name, dumps(spec), actor, now()))
            audit(db, actor, "document type saved", None, name=name, spec=spec)
        self.config = self._load_config()

    # ---- import ----

    def submit(self, filename, data, actor, external_id=None, meta=None, doc_type=None,
               channel="api"):
        """Accept a file. Returns (documents, skipped)."""
        filename = clean_name(filename)
        if not data:
            raise ServiceError(422, "The file is empty.")
        if len(data) > self.settings.max_upload_mb * 1024 * 1024:
            raise ServiceError(413, f"The limit is {self.settings.max_upload_mb} MB.")
        if doc_type and doc_type != "general" and doc_type not in self.config["types"]:
            raise ServiceError(422, f"Unknown document type '{doc_type}'.")
        kind = sniff(data, filename)
        if kind != "eml":
            return [self._store(filename, kind, data, actor, external_id, meta or {},
                                doc_type, channel)], []
        message = email.message_from_bytes(data, policy=email.policy.default)
        info = {**(meta or {}), "email_from": str(message.get("from", "")),
                "email_subject": str(message.get("subject", "")),
                "email_date": str(message.get("date", ""))}
        docs, skipped = [], []
        for part in message.iter_attachments():
            name = clean_name(part.get_filename() or "attachment")
            try:
                blob = part.get_payload(decode=True) or b""
                k = sniff(blob, name)
                if k == "eml":
                    raise ServiceError(415, "Emails inside emails are not opened.")
                ext = f"{external_id}/{name}" if external_id else None
                docs.append(self._store(name, k, blob, actor, ext, info, doc_type, "email"))
            except ServiceError as exc:
                skipped.append({"filename": name, "reason": exc.message})
        if not docs:
            raise ServiceError(422, "The email has no PDF, Word or text attachment.")
        return docs, skipped

    def _store(self, filename, kind, data, actor, external_id, meta, doc_type, channel):
        sha = hashlib.sha256(data).hexdigest()
        key = f"id:{external_id}" if external_id else f"name:{filename.lower()}"
        with self.store.tx() as db:
            last = db.execute("SELECT * FROM documents WHERE doc_key=? ORDER BY version DESC "
                              "LIMIT 1", (key,)).fetchone()
            if last and last["sha256"] == sha and last["status"] not in ("failed", "withdrawn"):
                return {**last, "already_known": True}
            version = last["version"] + 1 if last else 1
            stages = [{"key": k, "label": v, "status": "waiting", "ms": None, "summary": ""}
                      for k, v in STAGES]
            stages[0].update(status="done", summary=f"{len(data) / 1024:,.0f} KB, version {version}")
            cur = db.execute(
                "INSERT INTO documents(doc_key, external_id, version, filename, kind, sha256, size,"
                " meta, channel, status, type_forced, stages, uploaded_by, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, external_id, version, filename, kind, sha, len(data), dumps(meta), channel,
                 "queued", doc_type, dumps(stages), actor, now()))
            doc_id = f"DOC_{cur.lastrowid:05d}"
            db.execute("UPDATE documents SET id=? WHERE n=?", (doc_id, cur.lastrowid))
            folder = self.files / doc_id
            (folder / "assets").mkdir(parents=True, exist_ok=True)
            (folder / f"source.{kind}").write_bytes(data)
            audit(db, actor, "imported", doc_id, filename=filename, version=version, sha256=sha,
                  channel=channel)
            doc = db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        self.jobs.put(doc_id)
        return {**doc, "already_known": False}

    def source(self, doc):
        """The original file. It is never changed; processing checks it against its SHA-256."""
        return self.files / doc["id"] / f"source.{doc['kind']}"

    # ---- pipeline ----

    def process(self, doc_id):
        doc = self.get(doc_id)
        if doc["status"] in ("approved", "superseded", "withdrawn"):
            return
        stages = {s["key"]: s for s in doc["stages"]}
        config = self.config

        def save(status="processing"):
            with self.store.tx() as db:
                db.execute("UPDATE documents SET stages=?, status=? WHERE id=?",
                           (dumps(list(stages.values())), status, doc_id))

        current = "parse"

        def stage(name, fn, summary):
            nonlocal current
            current = name
            stages[name].update(status="running", summary="", ms=None)
            save()
            t = time.perf_counter()
            result = fn()
            stages[name].update(status="done", summary=summary(result),
                                ms=round((time.perf_counter() - t) * 1000))
            return result

        try:
            for s in list(stages.values())[1:]:
                s.update(status="waiting", summary="", ms=None)
            data = self.source(doc).read_bytes()
            if hashlib.sha256(data).hexdigest() != doc["sha256"]:
                raise ParseError("The stored file no longer matches its checksum.")
            parsed = stage("parse", lambda: parsing.parse(data, doc["kind"], self.settings.max_pages),
                           lambda p: _n(p.page_count, "page") if p.page_count
                           else f"{len(p.elements)} blocks")
            if not parsed.elements and not parsed.unread_pages:
                raise ParseError("No text, tables or images were found in this file.")
            title = next((e.text for e in parsed.elements if e.kind == "title"), "")

            def do_classify():
                name, conf, scores = classify(parsed, title, config)
                return (doc["type_forced"], 1.0, scores) if doc["type_forced"] else (name, conf, scores)

            doc_type, type_conf, scores = stage(
                "classify", do_classify,
                lambda r: config["types"].get(r[0], {}).get("label", "General document"))
            fields, extra = stage(
                "extract", lambda: extract(parsed, doc_type, config, self._ink(doc, data)),
                lambda r: f"{sum(f['value'] is not None for f in r[0])} of {len(r[0])} fields"
                if r[0] else f"{len(r[1])} values")
            title, chunks = stage("chunk", lambda: build_chunks(parsed, config),
                                  lambda r: _n(len(r[1]), "chunk"))
            share, missing = coverage(parsed, title, chunks)
            info = {"type_conf": type_conf, "coverage": share, "missing": missing, "warnings": parsed.warnings,
                    "ocr_pages": parsed.ocr_pages, "unread_pages": parsed.unread_pages,
                    "words": sum(parsed.source_words.values()),
                    "running_text": list(dict.fromkeys(f.text for f in parsed.furniture))[:20],
                    "tables": sum(e.kind == "table" for e in parsed.elements),
                    "images": sum(e.kind == "image" for e in parsed.elements),
                    "headings": sum(e.kind == "heading" for e in parsed.elements)}

            def describe(removed):
                same = sum(bool(c["dup_of"]) for c in chunks)
                changed = sum(c["change"] in ("new", "changed") for c in chunks) + len(removed)
                return ((_n(changed, "change") + ", " if doc["version"] > 1 else "")
                        + _n(same, "repeat"))

            stage("dedupe", lambda: self._compare(doc, chunks), describe)
            checks = stage("validate", lambda: validate(doc_type, config, fields, chunks, info),
                           lambda r: _n(sum(c["status"] != "pass" for c in r), "finding")
                           if any(c["status"] != "pass" for c in r) else f"{len(r)} check{'s' * (len(r) != 1)} passed")
            stages["review"].update(status="running", summary="Waiting for a person")
            stages["export"].update(status="waiting", summary="")
            self._save(doc, title, parsed, info, doc_type, type_conf, scores, fields, extra,
                       chunks, checks, stages, config["version"])
            current = "review"
            self._approve_by_rule(doc_id, doc_type, checks, config)
        except Exception as exc:
            known = isinstance(exc, ParseError)
            if not known:
                log.exception("processing %s failed", doc_id)
            message = str(exc) if known else "Processing failed. See the server log."
            stages[current].update(status="failed", summary="Failed")
            with self.store.tx() as db:
                db.execute("UPDATE documents SET status='failed', error=?, stages=? WHERE id=?",
                           (message, dumps(list(stages.values())), doc_id))
                audit(db, "system", "failed", doc_id, stage=current, error=message)
                event(db, "document.failed", doc, error=message)

    def _approve_by_rule(self, doc_id, doc_type, checks, config):
        """Approve a document that passed every check, so people see exceptions only."""
        mode = (config["types"].get(doc_type) or {}).get("review") or self.settings.review
        if mode == "always" or any(
                c["severity"] == "error" and c["status"] != "pass" for c in checks):
            return
        try:
            self.decide(doc_id, True, "Every check passed.", BY_RULE)
        except ServiceError as exc:     # for example, a newer version is already approved
            log.info("%s waits for a person: %s", doc_id, exc.message)

    def _ink(self, doc, data):
        """Return a function that looks for handwriting next to a label."""
        if doc["kind"] != "pdf":
            return None

        def ink(page, box, printed):
            image = render_page(data, page, 1.5).convert("L")
            w, h = image.size
            pen = ImageDraw.Draw(image)
            for b in printed:                   # printed text is not a signature
                pen.rectangle((b[0] * w - 2, b[1] * h - 3, b[2] * w + 2, b[3] * h + 3), fill=255)
            left = min(box[2] + 0.01, 0.95)
            if box[2] > 0.6:                    # nothing to the right: look above
                left = box[0]
            area = image.crop((int(left * w), int(max(box[1] - 0.025, 0) * h),
                               int(min(left + 0.35, 1) * w),
                               int((box[3] if box[2] <= 0.6 else box[1]) * h) + 1))
            aw, ah = area.size
            if not aw or not ah:
                return False
            px = area.tobytes()
            rows = [sum(v < 140 for v in px[y * aw:(y + 1) * aw]) for y in range(ah)]
            # Skip the printed signature line and its blurred or tilted edges.
            line = {y + d for y, n in enumerate(rows) if n > 0.25 * aw for d in range(-3, 4)}
            return sum(n for y, n in enumerate(rows) if y not in line) > 0.004 * aw * ah
        return ink

    def _compare(self, doc, chunks):
        previous = self.store.one(
            "SELECT id FROM documents WHERE doc_key=? AND version<? AND status IN "
            "('needs_review','approved','superseded','rejected') ORDER BY version DESC LIMIT 1",
            doc["doc_key"], doc["version"])
        old = self.chunks(previous["id"]) if previous else []
        carried, removed = match_versions(old, chunks)
        seen = {}
        for c in chunks:
            c["id"] = f"{doc['id']}_{c['seq']:04d}"
            c["stable_id"], c["change"] = carried.get(c["seq"], (c["id"], "new"))
            c["dup_of"], c["dup_score"], c["bands"] = None, None, []
            if c["kind"] == "heading" or (c["kind"] != "image" and c["words"] < 4):
                continue
            if c["hash"] in seen:
                c["dup_of"], c["dup_score"] = seen[c["hash"]], 1.0
                continue
            seen[c["hash"]] = c["id"]
            # Compare with earlier documents, but not with older versions of this one.
            exact = self.store.one(
                "SELECT c.id FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE c.hash=? "
                "AND d.n<? AND d.doc_key!=? AND d.status!='withdrawn' ORDER BY d.n, c.seq LIMIT 1",
                c["hash"], doc["n"], doc["doc_key"])
            if exact:
                c["dup_of"], c["dup_score"] = exact["id"], 1.0
            if c["kind"] == "image":
                continue
            c["bands"] = bands(c["text"])
            if exact or not c["bands"]:
                continue
            marks = ",".join("?" * len(c["bands"]))
            best = (0, None)
            for o in self.store.all(
                    "SELECT DISTINCT c.id, c.text, d.n, c.seq FROM bands b JOIN chunks c ON c.id=b.chunk_id "
                    f"JOIN documents d ON d.id=c.doc_id WHERE b.band IN ({marks}) AND d.n<? "
                    "AND d.doc_key!=? AND d.status!='withdrawn' ORDER BY d.n, c.seq LIMIT 200",
                    *c["bands"], doc["n"], doc["doc_key"]):
                s = similarity(o["text"], c["text"])
                if s >= THRESHOLD and s > best[0]:
                    best = (s, o["id"])
            if best[1]:
                c["dup_of"], c["dup_score"] = best[1], round(best[0], 3)
        return removed

    def _save(self, doc, title, parsed, info, doc_type, type_conf, scores, fields, extra,
              chunks, checks, stages, config_version):
        doc_id = doc["id"]
        assets = self.files / doc_id / "assets"
        for old in assets.iterdir():
            old.unlink()
        for c in chunks:
            c["asset"] = None
            if c["image"]:
                c["asset"] = f"image_{c['seq']:04d}.{c['image_ext']}"
                (assets / c["asset"]).write_bytes(c["image"])
        with self.store.tx() as db:
            again = db.execute("SELECT 1 AS ok FROM chunks WHERE doc_id=? LIMIT 1", (doc_id,)).fetchone()
            for table in ("chunks", "bands", "fields", "checks", "search"):
                db.execute(f"DELETE FROM {table} WHERE doc_id=?", (doc_id,))
            for c in chunks:
                db.execute(
                    "INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (c["id"], c["stable_id"], doc_id, c["seq"], c["kind"], dumps(c["path"]),
                     c["text"], c["rows"] and dumps(c["rows"]), c["cell_conf"] and dumps(c["cell_conf"]),
                     c["cell_boxes"] and dumps(_rounded(c["cell_boxes"])),
                     c["caption"], dumps(c["notes"]), c["asset"], c["page_start"], c["page_end"],
                     dumps(c["boxes"]), c["words"], c["conf"], c["hash"], dumps(c["tags"]),
                     c["change"], c["dup_of"], c["dup_score"]))
                db.executemany("INSERT INTO bands VALUES(?,?,?)",
                               [(b, c["id"], doc_id) for b in c["bands"]])
                if c["kind"] != "image":
                    db.execute("INSERT INTO search VALUES(?,?,?,?)",
                               (c["id"], doc_id, " ".join([title, *c["path"]]), c["text"]))
            self._save_fields(db, doc_id, fields)
            self._save_checks(db, doc_id, checks, {})
            db.execute(
                "UPDATE documents SET status='needs_review', error=NULL, doc_type=?, type_conf=?,"
                " type_scores=?, title=?, pages=?, page_sizes=?, stages=?, parse=?, extra=?,"
                " config_version=?, decided_by=NULL, decided_at=NULL, comment=NULL WHERE id=?",
                (doc_type, type_conf, dumps(scores), title or doc["filename"], parsed.page_count,
                 dumps(parsed.page_sizes), dumps(list(stages.values())), dumps(info), dumps(extra),
                 config_version, doc_id))
            open_checks = sum(c["status"] != "pass" and c["severity"] == "error" for c in checks)
            audit(db, "system", "processed", doc_id, doc_type=doc_type, chunks=len(chunks),
                  coverage=info["coverage"], open_checks=open_checks, config=config_version)
            event(db, "document.processed", doc, status="needs_review", doc_type=doc_type,
                  open_checks=open_checks, rerun=bool(again))

    @staticmethod
    def _save_fields(db, doc_id, fields):
        db.executemany("INSERT OR REPLACE INTO fields VALUES(?,?,?,?)",
                       [(doc_id, i, f["name"], dumps(f)) for i, f in enumerate(fields)])

    @staticmethod
    def _save_checks(db, doc_id, checks, accepted):
        for c in checks:
            # An acceptance only carries over when the finding is the same.
            a = accepted.get((c["rule"], c["message"])) or {}
            db.execute(
                "INSERT INTO checks(doc_id,rule,label,status,severity,message,page,chunk,field,box,"
                "accepted_by,accepted_at,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (doc_id, c["rule"], c["label"], c["status"], c["severity"], c["message"], c["page"],
                 c["chunk"], c["field"], c["box"] and dumps(c["box"]), a.get("accepted_by"),
                 a.get("accepted_at"), a.get("reason")))

    # ---- reading ----

    def get(self, doc_id):
        doc = self.store.one("SELECT * FROM documents WHERE id=?", doc_id)
        if not doc:
            raise ServiceError(404, "Document not found.")
        return doc

    def chunks(self, doc_id):
        return self.store.all("SELECT * FROM chunks WHERE doc_id=? ORDER BY seq", doc_id)

    def fields(self, doc_id):
        return [r["data"] for r in self.store.all(
            "SELECT data FROM fields WHERE doc_id=? ORDER BY pos", doc_id)]

    def checks(self, doc_id):
        return self.store.all("SELECT * FROM checks WHERE doc_id=? ORDER BY id", doc_id)

    # ---- review ----

    def _open(self, db, doc_id):
        doc = db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not doc:
            raise ServiceError(404, "Document not found.")
        if doc["status"] != "needs_review":
            raise ServiceError(409, f"This document is {doc['status'].replace('_', ' ')} "
                                    "and cannot be edited.")
        return doc

    def correct_field(self, doc_id, name, value, reason, actor):
        with self.store.tx() as db:
            doc = self._open(db, doc_id)
            row = db.execute("SELECT data FROM fields WHERE doc_id=? AND name=?",
                             (doc_id, name)).fetchone()
            if not row:
                raise ServiceError(404, "Field not found.")
            old = row["data"]
            spec = ((self.config["types"].get(doc["doc_type"]) or {}).get("fields") or {}).get(
                name) or {"type": old["type"], "required": old["required"], "labels": []}
            new = make_field(name, spec, value.strip(), 1.0, old["page"], old["box"], old["where"])
            if new["problem"]:
                raise ServiceError(422, f"'{value}' {new['problem']}.")
            new.update(corrected_by=actor, reason=reason, original=old.get("original", old["raw"]))
            db.execute("UPDATE fields SET data=? WHERE doc_id=? AND name=?",
                       (dumps(new), doc_id, name))
            accepted = {(c["rule"], c["message"]): c for c in db.execute(
                "SELECT * FROM checks WHERE doc_id=? AND accepted_by IS NOT NULL", (doc_id,))}
            fields = [r["data"] for r in db.execute(
                "SELECT data FROM fields WHERE doc_id=? ORDER BY pos", (doc_id,))]
            chunks = db.execute("SELECT * FROM chunks WHERE doc_id=? ORDER BY seq", (doc_id,)).fetchall()
            checks = validate(doc["doc_type"], self.config, fields, chunks, doc["parse"])
            db.execute("DELETE FROM checks WHERE doc_id=?", (doc_id,))
            self._save_checks(db, doc_id, checks, accepted)
            audit(db, actor, "field corrected", doc_id, field=name, old=old["value"],
                  new=new["value"], reason=reason)

    def accept_check(self, doc_id, check_id, reason, actor):
        with self.store.tx() as db:
            self._open(db, doc_id)
            c = db.execute("SELECT * FROM checks WHERE id=? AND doc_id=?",
                           (check_id, doc_id)).fetchone()
            if not c:
                raise ServiceError(404, "Check not found. It may have been re-run.")
            if c["status"] == "pass":
                raise ServiceError(409, "This check already passed.")
            db.execute("UPDATE checks SET accepted_by=?, accepted_at=?, reason=? WHERE id=?",
                       (actor, now(), reason, check_id))
            audit(db, actor, "finding accepted", doc_id, check=c["label"], finding=c["message"],
                  reason=reason)

    def decide(self, doc_id, approve, comment, actor):
        with self.store.tx() as db:
            doc = self._open(db, doc_id)
            if approve:
                n = db.execute(f"SELECT COUNT(*) AS n FROM checks WHERE doc_id=? AND {BLOCKING}",
                               (doc_id,)).fetchone()["n"]
                if n:
                    raise ServiceError(409, f"{n} finding(s) must be corrected or accepted first.")
                newer = db.execute("SELECT version FROM documents WHERE doc_key=? AND version>? AND "
                                   "status='approved'", (doc["doc_key"], doc["version"])).fetchone()
                if newer:
                    raise ServiceError(409, f"Version {newer['version']} is already approved.")
            stages = {s["key"]: s for s in doc["stages"]}
            stages["review"].update(status="done" if approve else "failed",
                                    summary=("Approved" if approve else "Rejected") + f" by {actor}")
            if approve:
                stages["export"].update(status="done", summary="Ready")
            status = "approved" if approve else "rejected"
            db.execute("UPDATE documents SET status=?, decided_by=?, decided_at=?, comment=?, stages=?"
                       " WHERE id=?", (status, actor, now(), comment, dumps(list(stages.values())), doc_id))
            audit(db, actor, status, doc_id, comment=comment, sha256=doc["sha256"])
            replaced = []
            if approve:
                for old in db.execute("SELECT * FROM documents WHERE doc_key=? AND version<? AND "
                                      "status='approved'", (doc["doc_key"], doc["version"])).fetchall():
                    db.execute("UPDATE documents SET status='superseded' WHERE id=?", (old["id"],))
                    audit(db, actor, "superseded", old["id"], by=doc_id)
                    event(db, "document.superseded", old, by=doc_id)
                    replaced.append(old["id"])
            event(db, f"document.{status}", doc, status=status,
                  replaces=replaced[-1] if replaced else None)

    def reopen(self, doc_id, reason, actor):
        """Put an approved document back into review, so that it can be corrected."""
        with self.store.tx() as db:
            doc = db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
            if not doc:
                raise ServiceError(404, "Document not found.")
            if doc["status"] != "approved":
                raise ServiceError(409, "Only an approved document can be reopened.")
            stages = {s["key"]: s for s in doc["stages"]}
            stages["review"].update(status="running", summary="Waiting for a person")
            stages["export"].update(status="waiting", summary="")
            db.execute("UPDATE documents SET status='needs_review', decided_by=NULL, decided_at=NULL, "
                       "comment=NULL, stages=? WHERE id=?", (dumps(list(stages.values())), doc_id))
            audit(db, actor, "reopened", doc_id, reason=reason, approved_by=doc["decided_by"])
            event(db, "document.reopened", doc, reason=reason)

    def withdraw(self, doc_id, reason, actor):
        """Take every version out of search. Nothing is deleted."""
        with self.store.tx() as db:
            doc = db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
            if not doc:
                raise ServiceError(404, "Document not found.")
            for d in db.execute("SELECT * FROM documents WHERE doc_key=? AND status!='withdrawn'",
                                (doc["doc_key"],)).fetchall():
                if d["status"] in ("queued", "processing"):
                    raise ServiceError(409, "A version is still being processed. Try again shortly.")
                db.execute("UPDATE documents SET status='withdrawn' WHERE id=?", (d["id"],))
                audit(db, actor, "withdrawn", d["id"], reason=reason)
                event(db, "document.withdrawn", d, reason=reason)

    def reprocess(self, doc_id, doc_type, actor):
        if doc_type and doc_type != "general" and doc_type not in self.config["types"]:
            raise ServiceError(422, f"Unknown document type '{doc_type}'.")
        with self.store.tx() as db:
            doc = db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
            if not doc:
                raise ServiceError(404, "Document not found.")
            if doc["status"] not in ("needs_review", "failed", "rejected"):
                raise ServiceError(409, f"A document that is {doc['status']} cannot be run again.")
            db.execute("UPDATE documents SET status='queued', type_forced=? WHERE id=?",
                       (doc_type or doc["type_forced"], doc_id))
            audit(db, actor, "run again", doc_id, doc_type=doc_type)
        self.jobs.put(doc_id)

    # ---- updates and search ----

    def changes(self, doc_id, since=None):
        """What a caller must do to bring its own index up to date.

        Compares with the previous version, or with any older version in 'since'.
        """
        doc = self.get(doc_id)
        if since:
            prev = self.get(since)
            if prev["doc_key"] != doc["doc_key"] or prev["version"] >= doc["version"]:
                raise ServiceError(422, "'since' must be an older version of the same document.")
        else:
            prev = self.store.one(
                "SELECT id FROM documents WHERE doc_key=? AND version<? AND EXISTS "
                "(SELECT 1 FROM chunks c WHERE c.doc_id=documents.id) ORDER BY version DESC LIMIT 1",
                doc["doc_key"], doc["version"])
        old = {c["stable_id"]: c for c in self.chunks(prev["id"])} if prev else {}
        chunks, upsert = self.chunks(doc_id), []
        for c in chunks:
            o = old.get(c["stable_id"])
            if o and (o["hash"], o["path"], o["text"]) == (c["hash"], c["path"], c["text"]):
                continue
            upsert.append({"stable_id": c["stable_id"], "change": "changed" if o else "new",
                           "chunk_id": c["id"], "kind": c["kind"], "path": c["path"],
                           "text": c["text"], "previous_text": o and o["text"]})
        current = [c["stable_id"] for c in chunks]
        return {"document_id": doc_id, "document_key": doc["doc_key"], "version": doc["version"],
                "previous_document_id": prev and prev["id"],
                "unchanged": len(chunks) - len(upsert), "upsert": upsert,
                "delete": [{"stable_id": k, "path": o["path"], "text": o["text"]}
                           for k, o in old.items() if k not in set(current)],
                "current_ids": current}

    def search(self, query, approved_only=False, doc_type=None, tag=None, limit=20):
        terms = re.findall(r"\w+", query)[:30]
        terms = [t for t in terms if t.lower() not in COMMON] or terms     # questions work too
        if not terms:
            raise ServiceError(422, "Enter at least one word.")
        where, args = [APPROVED if approved_only else CURRENT], []
        if doc_type:
            where.append("d.doc_type=?")
            args.append(doc_type)
        sql = ("SELECT c.id AS chunk_id, c.stable_id, c.path, c.kind, c.page_start, c.page_end, c.hash,"
               " c.tags, d.id AS document_id, d.external_id, d.filename, d.title, d.version, d.status,"
               " d.doc_type, snippet(search, 3, char(2), char(3), ' … ', 40) AS snippet,"
               " bm25(search, 0, 0, 3.0, 1.0) AS rank FROM search JOIN chunks c ON c.id=search.chunk_id"
               " JOIN documents d ON d.id=c.doc_id WHERE search MATCH ? AND " + " AND ".join(where)
               + " ORDER BY rank LIMIT 200")
        hits = []
        for joiner in (" ", " OR "):
            # All words first; any word only when that finds nothing.
            hits = self.store.all(sql, joiner.join(f'"{t}"' for t in terms), *args)
            if hits:
                break
        out, seen = [], {}
        for h in hits:
            if tag and tag not in h["tags"]:
                continue
            ref = {k: h[k] for k in ("document_id", "filename", "version", "page_start")}
            if h["hash"] in seen:
                seen[h["hash"]]["also_in"].append(ref)
                continue
            h["also_in"] = []
            h["score"] = round(-h.pop("rank"), 3)
            seen[h.pop("hash")] = h
            out.append(h)
        return out[:limit]


__all__ = ["Service", "ServiceError"]
