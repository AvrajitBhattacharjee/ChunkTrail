"""Keep passages and vectors in step with the approved documents, and search them."""

import logging
import math
import re
import threading

import numpy as np

from ..background import Loop
from ..service import APPROVED, COMMON, ServiceError
from ..store import audit, dumps, now
from .passages import ProfileError, build, check_profile
from .provider import BATCH, AIError, Provider

log = logging.getLogger("chunktrail")
MODES = ("auto", "word", "meaning", "both")
DEPTH = 60                                      # places counted from each ranking


def merge(words, meaning, share):
    """Give every ranking its own places: after 'share' passages found by word comes one
    found by meaning.

    Adding up the ranks instead lets passages that are fair in both lists push out the
    best one of a single list. In our measurements that lost exact terms and numbers.
    """
    out, words, meaning = [], list(words), list(meaning)
    taken = set()
    while words or meaning:
        for source, count in ((words, share), (meaning, 1)):
            while source and count:
                n = source.pop(0)
                if n not in taken:
                    taken.add(n)
                    out.append(n)
                    count -= 1
    return out


class Index:
    """Tables: ai_docs, passages, passage_words (word index), vectors, ai_state. See docs/STORAGE.md."""

    def __init__(self, svc):
        self.svc, self.store = svc, svc.store
        self.provider = Provider(svc.settings, svc.store)
        self.lock = threading.Lock()
        self.matrix = None                      # ((revision, model), passage numbers, vectors)
        self.owners = (None, {})                # (revision, {passage number: document})

    # ---- settings and state ----

    def profile(self):
        row = self.store.one("SELECT spec FROM ai_state WHERE name='profile'")
        return check_profile(row and row["spec"])

    def save_profile(self, profile, actor):
        try:
            spec = check_profile(profile)
        except ProfileError as exc:
            raise ServiceError(422, str(exc)) from exc
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO ai_state VALUES('profile',?)", (dumps(spec),))
            audit(db, actor, "passage settings saved", None, **spec)
        return spec

    def revision(self):
        row = self.store.one("SELECT spec FROM ai_state WHERE name='revision'")
        return row["spec"] if row else 0

    @staticmethod
    def _touch(db):
        db.execute("INSERT INTO ai_state VALUES('revision','1') "
                   "ON CONFLICT(name) DO UPDATE SET spec=CAST(CAST(ai_state.spec AS INTEGER)+1 AS TEXT)")

    def counts(self):
        key = self.provider.vector_key
        out = self.store.one(
            "SELECT (SELECT COUNT(*) FROM passages) AS passages, (SELECT COUNT(*) FROM ai_docs) AS documents, "
            f"(SELECT COUNT(*) FROM documents d WHERE {APPROVED}) AS approved, "
            "(SELECT COALESCE(AVG(words), 0) FROM passages) AS words, "
            "(SELECT COUNT(*) FROM passages p WHERE EXISTS (SELECT 1 FROM vectors v WHERE v.hash=p.hash AND v.model=?))"
            " AS embedded", key)
        row = key and self.store.one("SELECT length(vector) AS n FROM vectors WHERE model=? LIMIT 1", key)
        return {**out, "words": round(out["words"]), "dimensions": row["n"] // 4 if row else None}

    # ---- building ----

    def passages_of(self, doc, profile=None):
        """Passages of any document that has been read, whether or not it is indexed."""
        values = [(f["name"], f["value"]) for f in self.svc.fields(doc["id"]) if f["value"] is not None]
        values += [(e["label"], e["value"]) for e in doc["extra"]]
        return build(self.svc.chunks(doc["id"]), profile or self.profile(), doc["title"] or doc["filename"],
                     values, doc["doc_key"])

    def sync(self):
        """One step towards the wanted state. Returns whether anything was done.

        It compares what is stored with what should be, so it also repairs itself
        after a restart, a changed setting or a missed event.
        """
        profile = self.profile()
        stamp = "d.decided_at || '|' || ?"
        # A replaced version stays until the new one takes its place in one step below.
        gone = self.store.all("SELECT a.doc_id FROM ai_docs a JOIN documents o ON o.id=a.doc_id WHERE NOT EXISTS "
                              f"(SELECT 1 FROM documents d WHERE d.doc_key=o.doc_key AND {APPROVED})")
        if gone:
            with self.store.tx() as db:
                for g in gone:
                    self._remove(db, g["doc_id"])
                self._touch(db)
        todo = self.store.one(
            f"SELECT d.*, {stamp} AS stamp FROM documents d LEFT JOIN ai_docs a ON a.doc_id=d.id WHERE {APPROVED} "
            f"AND (a.stamp IS NULL OR a.stamp!={stamp}) ORDER BY d.n LIMIT 1", dumps(profile), dumps(profile))
        if not todo:
            return bool(gone)
        found = self.passages_of(todo, profile)
        with self.store.tx() as db:
            still = db.execute(f"SELECT {stamp} AS stamp FROM documents d WHERE d.id=? AND {APPROVED}",
                               (dumps(profile), todo["id"])).fetchone()
            if not still or still["stamp"] != todo["stamp"]:
                return True                     # it changed meanwhile; the next step takes care of it
            for old in db.execute("SELECT a.doc_id FROM ai_docs a JOIN documents o ON o.id=a.doc_id WHERE o.doc_key=?",
                                  (todo["doc_key"],)).fetchall():
                self._remove(db, old["doc_id"])
            for p in found:
                n = db.execute(
                    "INSERT INTO passages(id, doc_id, seq, kind, path, page_start, page_end, boxes, chunk_ids, caption,"
                    " text, input, words, hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p["id"], todo["id"], p["seq"], p["kind"], dumps(p["path"]), p["page_start"],
                     p["page_end"], dumps(p["boxes"]), dumps(p["chunk_ids"]), p["caption"], p["text"], p["input"],
                     p["words"], p["hash"])).lastrowid
                place = [todo["filename"], (todo["doc_type"] or "").replace("_", " "), todo["title"] or "",
                         *p["path"], p["caption"]]
                body = p["text"][len(p["caption"]):] if p["caption"] else p["text"]
                db.execute("INSERT INTO passage_words(rowid, place, body) VALUES(?,?,?)", (n, " ".join(place), body))
            db.execute("INSERT INTO ai_docs VALUES(?,?,?,?)", (todo["id"], todo["stamp"], len(found), now()))
            self._touch(db)
        return True

    @staticmethod
    def _remove(db, doc_id):
        db.execute("DELETE FROM passage_words WHERE rowid IN (SELECT n FROM passages WHERE doc_id=?)", (doc_id,))
        db.execute("DELETE FROM passages WHERE doc_id=?", (doc_id,))
        db.execute("DELETE FROM ai_docs WHERE doc_id=?", (doc_id,))

    def embed_missing(self):
        """Embed one batch. Equal text is embedded once, however often it occurs."""
        key = self.provider.vector_key
        if not key:
            return False
        rows = self.store.all(
            "SELECT p.hash, MIN(p.input) AS input FROM passages p WHERE NOT EXISTS "
            "(SELECT 1 FROM vectors v WHERE v.hash=p.hash AND v.model=?) GROUP BY p.hash ORDER BY MIN(p.n) LIMIT ?",
            key, BATCH)
        if rows:
            self.vectors_for([(r["hash"], r["input"]) for r in rows], "index")
        return bool(rows)

    def vectors_for(self, items, who):
        """Vectors for (hash, text) pairs, taken from the store where possible."""
        key, out = self.provider.vector_key, {}
        if not key:
            raise AIError("No embedding model is set up on this server.", 409)
        hashes = list(dict.fromkeys(h for h, _ in items))
        for i in range(0, len(hashes), 500):
            part = hashes[i:i + 500]
            for r in self.store.all(f"SELECT hash, vector FROM vectors WHERE model=? AND hash IN ({','.join('?' * len(part))})",
                                    key, *part):
                out[r["hash"]] = np.frombuffer(r["vector"], np.float32)
        missing = list({h: t for h, t in items if h not in out}.items())
        for i in range(0, len(missing), BATCH):         # saved in steps, so a broken run can go on
            batch = missing[i:i + BATCH]
            made = self.provider.embed([t for _, t in batch], who)
            with self.store.tx() as db:
                db.executemany("INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
                               [(h, key, v.tobytes()) for (h, _), v in zip(batch, made)])
                self._touch(db)
            out.update((h, v) for (h, _), v in zip(batch, made))
        return out

    def _vectors(self):
        """All vectors in memory, read from the table when it has changed. Exact search over 100,000 passages takes some 50 ms."""
        with self.lock:
            now_at = (self.revision(), self.provider.vector_key)
            if self.matrix is None or self.matrix[0] != now_at:
                db = self.store._connect()
                try:
                    db.row_factory = None
                    rows = db.execute("SELECT p.n, v.vector FROM passages p JOIN vectors v ON v.hash=p.hash AND v.model=? "
                                      "ORDER BY p.n", (now_at[1],)).fetchall()
                finally:
                    db.close()
                self.matrix = (now_at, np.array([r[0] for r in rows], np.int64),
                               np.frombuffer(b"".join(r[1] for r in rows), np.float32).reshape(len(rows), -1)
                               if rows else np.zeros((0, 1), np.float32))
            return self.matrix[1:]

    # ---- searching ----

    def _scope(self, filters):
        """The documents a search may look at, or None for all."""
        where, args = [], []
        for name in ("doc_type", "id", "external_id"):
            wanted = filters.get({"doc_type": "doc_types", "id": "document_ids", "external_id": "external_ids"}[name])
            if wanted:
                where.append(f"d.{name} IN ({','.join('?' * len(wanted))})")
                args += wanted
        if not where:
            return None
        return {r["id"] for r in self.store.all(
            f"SELECT d.id FROM documents d JOIN ai_docs a ON a.doc_id=d.id WHERE {' AND '.join(where)}", *args)}

    def by_word(self, question, owner):
        """Rank by words, and prefer documents that know the rare words of the question,
        such as a product name, anywhere in their text."""
        terms = [t for t in dict.fromkeys(re.findall(r"\w+", question.lower())) if t not in COMMON][:30]
        if not terms or not owner:
            return []
        documents, known = len(set(owner.values())), {}
        for t in terms:
            having = {owner[r["n"]] for r in self.store.all(
                "SELECT rowid AS n FROM passage_words WHERE passage_words MATCH ?", f'"{t}"') if r["n"] in owner}
            for doc in having:
                known[doc] = known.get(doc, 0) + math.log(1 + documents / len(having))
        if not known:
            return []
        top = max(known.values())
        hits = self.store.all("SELECT rowid AS n, bm25(passage_words, 3, 1) AS score FROM passage_words WHERE "
                              "passage_words MATCH ? ORDER BY score LIMIT 2000", " OR ".join(f'"{t}"' for t in terms))
        hits = [(h["score"] * (known[owner[h["n"]]] / top) ** 2, h["n"]) for h in hits if h["n"] in owner]
        return [n for _, n in sorted(hits)][:DEPTH]

    def by_meaning(self, vector, owner):
        numbers, matrix = self._vectors()
        if not len(numbers):
            return []
        if matrix.shape[1] != len(vector):
            raise AIError("The embedding model returns vectors of another size than before.", 502)
        score = matrix @ vector
        out = []
        for i in np.argsort(-score):
            if int(numbers[i]) in owner:
                out.append((int(numbers[i]), float(score[i])))
                if len(out) == DEPTH:
                    break
        return out

    def retrieve(self, question, who, mode="auto", limit=8, filters=None):
        """The best passages. Falls back to words when the AI service is down."""
        scope, note, vector = self._scope(filters or {}), None, None
        revision = self.revision()
        if self.owners[0] != revision:
            self.owners = (revision, {r["n"]: r["doc_id"] for r in self.store.all("SELECT n, doc_id FROM passages")})
        owner = self.owners[1]
        if scope is not None:
            owner = {n: d for n, d in owner.items() if d in scope}
        wanted = mode if mode != "auto" else "both" if self.provider.vector_key else "word"
        near = []
        if wanted != "word":
            try:
                vector = self.provider.embed([question], who, query=True)[0]
                near = self.by_meaning(vector, owner)
                if not near and owner:
                    note = "The passages have no vectors yet, so only words were searched."
            except AIError as exc:
                if mode == "meaning":
                    raise
                note = f"{exc.message} Only words were searched."
        words = self.by_word(question, owner) if wanted != "meaning" else []
        lists = {"word": words, "meaning": [n for n, _ in near]}
        places = {}
        for name, ranking in lists.items():
            for rank, n in enumerate(ranking, 1):
                places.setdefault(n, {})[name] = rank
        alike, out, seen = dict(near), [], {}
        order = merge(lists["word"], lists["meaning"], self.svc.settings.ai_word_places)
        for i in range(0, len(order), 50):
            part = order[i:i + 50]
            rows = {r["n"]: r for r in self.store.all(
                "SELECT p.*, d.id AS document_id, d.external_id, d.filename, d.title, d.version, d.doc_type FROM passages p "
                f"JOIN documents d ON d.id=p.doc_id WHERE p.n IN ({','.join('?' * len(part))})", *part)}
            for n in part:
                r = rows.get(n)
                if not r:                       # removed while we were searching
                    continue
                if r["hash"] in seen:           # the same text elsewhere adds nothing to an answer
                    seen[r["hash"]]["also_in"].append({k: r[k] for k in ("document_id", "filename", "page_start")})
                    continue
                if len(out) == limit:
                    continue
                r = {"passage_id": r["id"], **{k: r[k] for k in (
                    "document_id", "external_id", "filename", "title", "version", "doc_type", "kind", "path", "page_start",
                    "page_end", "boxes", "chunk_ids", "caption", "text", "input", "words", "hash")},
                    "ranks": places[n], "also_in": [],
                    "similarity": round(alike[n], 4) if n in alike else None}
                seen[r["hash"]] = r
                out.append(r)
        used = "both" if near and wanted == "both" else "meaning" if near and wanted == "meaning" else "word"
        return {"mode": used, "note": note, "passages": out, "vector": vector}


class Indexer(Loop):
    def __init__(self, index, seconds=1.5):
        super().__init__(seconds)
        self.index, self.wait = index, 0

    def tick(self):
        while not self.stopping.is_set() and self.index.sync():
            pass
        if self.wait:
            self.wait -= 1
            return
        try:
            while not self.stopping.is_set() and self.index.embed_missing():
                while not self.stopping.is_set() and self.index.sync():
                    pass
        except AIError as exc:                  # the passages stay searchable by word
            log.warning("embedding is paused: %s", exc.message)
            self.wait = 20
