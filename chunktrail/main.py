"""HTTP API. Start with: python -m chunktrail"""

import hashlib
import hmac
import io
import json
import logging
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

import yaml
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response
from fastapi import UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai.api import add_routes
from .background import Inbox, Webhook, public_event
from .config import ROOT, Settings, load_env
from .export import Exporter
from .parsing import ocr
from .parsing.pdf import render_page
from .service import BLOCKING, BY_RULE, Service, ServiceError
from .store import audit, verify_audit

STATIC = Path(__file__).parent / "static"
ROLES = {"viewer": 1, "reviewer": 2, "admin": 3}
DEMO = "Vera Viewer:viewer:demo-viewer,Ravi Reviewer:reviewer:demo-reviewer,Asha Admin:admin:demo-admin"
LOCAL = {"127.0.0.1", "::1", "testclient"}
CSP = ("default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
FORMATS = {"json": "application/json", "jsonl": "application/x-ndjson",
           "csv": "text/csv; charset=utf-8", "xml": "application/xml", "dita": "application/xml"}


class User(BaseModel):
    name: str
    role: str


class Reason(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class Correction(Reason):
    value: str = Field(min_length=1, max_length=500)


class Decision(BaseModel):
    approve: bool
    comment: str = Field(min_length=3, max_length=1000)


class Rerun(BaseModel):
    doc_type: str | None = None


class Batch(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=50)
    include_source: bool = False
    include_images: bool = True


class TypeText(BaseModel):
    yaml: str = Field(max_length=50_000)


def parse_keys(text):
    users = {}
    for item in filter(None, (x.strip() for x in text.split(","))):
        parts = item.split(":", 2)
        if len(parts) != 3 or parts[1] not in ROLES or not parts[2]:
            raise ValueError("CHUNKTRAIL_KEYS entries look like name:role:key")
        users[parts[2]] = User(name=parts[0], role=parts[1])
    return users


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        load_env()
    cfg = settings or Settings()
    demo = not cfg.keys
    users = parse_keys(cfg.keys or DEMO)
    svc = Service(cfg)
    exporter = Exporter(svc)
    hits, hits_lock = defaultdict(deque), threading.Lock()

    @asynccontextmanager
    async def lifespan(_):
        loops = [indexer]
        if cfg.inbox:
            loops.append(Inbox(svc, cfg.inbox))
        if cfg.webhook_url:
            loops.append(Webhook(svc, cfg))
        svc.start()
        for x in loops:
            x.start()
        if demo:
            logging.getLogger("uvicorn.error").warning(
                "Demo mode: sample users, this computer only. Set CHUNKTRAIL_KEYS for real use.")
        yield
        for x in loops:
            x.stop()
        svc.stop()

    app = FastAPI(title="ChunkTrail", version="0.1.0", lifespan=lifespan,
                  description="Turns PDF and Word documents into checked, traceable data.")
    app.state.service = svc

    @app.exception_handler(ServiceError)
    async def service_error(_, exc):
        return JSONResponse({"detail": exc.message}, exc.status)

    def limit(user, bucket, per_minute):
        t = time.monotonic()
        with hits_lock:
            q = hits[user.name, bucket]
            while q and q[0] < t - 60:
                q.popleft()
            if len(q) >= per_minute:
                raise HTTPException(429, "Too many requests. Try again in a minute.",
                                    {"Retry-After": "60"})
            q.append(t)

    def signed_in(request: Request, x_api_key: Annotated[str | None, Header()] = None) -> User:
        if demo and (request.client is None or request.client.host not in LOCAL):
            raise HTTPException(403, "Demo mode only accepts requests from this computer.")
        user = None
        for key, u in users.items():
            if hmac.compare_digest(key.encode(), (x_api_key or "").encode()):
                user = u
        if user is None:
            raise HTTPException(401, "A valid X-API-Key header is needed.")
        limit(user, "all", cfg.requests_per_minute)
        return user

    def need(role):
        def check(user: Annotated[User, Depends(signed_in)]) -> User:
            if ROLES[user.role] < ROLES[role]:
                raise HTTPException(403, f"This needs the {role} role.")
            return user
        return check

    Viewer = Annotated[User, Depends(need("viewer"))]
    Reviewer = Annotated[User, Depends(need("reviewer"))]
    Admin = Annotated[User, Depends(need("admin"))]

    indexer = add_routes(app, svc, (Viewer, Reviewer, Admin), limit)
    app.state.index = indexer.index

    def label(name):
        return svc.config["types"].get(name, {}).get("label", "General document" if name else None)

    def brief(d):
        return {
            "id": d["id"], "external_id": d["external_id"], "filename": d["filename"],
            "title": d["title"], "version": d["version"], "status": d["status"], "kind": d["kind"],
            "doc_type": d["doc_type"], "type_label": label(d["doc_type"]), "pages": d["pages"],
            "uploaded_by": d["uploaded_by"], "error": d["error"], "created_at": d["created_at"],
            "already_known": d.get("already_known", False), "open_checks": d.get("open_checks"),
            "links": {"self": f"/api/v1/documents/{d['id']}",
                      "result": f"/api/v1/documents/{d['id']}/result",
                      "changes": f"/api/v1/documents/{d['id']}/changes",
                      "package": f"/api/v1/documents/{d['id']}/package"}}

    def finished(doc_id):
        d = svc.get(doc_id)
        if d["status"] in ("queued", "processing", "failed"):
            raise ServiceError(409, f"This document is {d['status']}; there is no result yet.")
        return d

    # ---- session ----

    @app.get("/health", tags=["service"])
    def health():
        svc.store.one("SELECT 1 AS ok")
        return {"status": "ok", "waiting": svc.jobs.qsize(), "ocr": ocr.available()}

    @app.get("/api/v1/session", tags=["service"])
    def session(request: Request):
        local = request.client is not None and request.client.host in LOCAL
        return {"demo": demo, "ocr": ocr.available(), "review": cfg.review,
                "users": [{"name": u.name, "role": u.role, "key": k} for k, u in users.items()]
                if demo and local else []}

    @app.get("/api/v1/me", tags=["service"])
    def me(user: Viewer):
        return user

    # ---- documents ----

    @app.post("/api/v1/documents", status_code=202, tags=["documents"])
    def submit(user: Reviewer, file: Annotated[UploadFile, File()],
               external_id: Annotated[str | None, Form(max_length=200)] = None,
               doc_type: Annotated[str | None, Form()] = None,
               metadata: Annotated[str | None, Form(max_length=10_000)] = None):
        """Submit a PDF, .docx, .txt or .eml file. Processing runs in the background.

        Send the same external_id again to add a new version of a document.
        """
        limit(user, "upload", cfg.uploads_per_minute)
        try:
            meta = json.loads(metadata) if metadata else {}
        except ValueError:
            raise HTTPException(422, "metadata must be a JSON object.") from None
        if not isinstance(meta, dict):
            raise HTTPException(422, "metadata must be a JSON object.")
        data = file.file.read(cfg.max_upload_mb * 1024 * 1024 + 1)
        docs, skipped = svc.submit(file.filename, data, user.name, external_id or None, meta,
                                   doc_type or None)
        return {"documents": [brief(d) for d in docs], "skipped": skipped}

    @app.get("/api/v1/documents", tags=["documents"])
    def documents(_: Viewer, external_id: str | None = None, status: str | None = None,
                  limit: Annotated[int, Query(ge=1, le=500)] = 200):
        where, args = ["1=1"], []
        for col, value in (("external_id", external_id), ("status", status)):
            if value:
                where.append(f"d.{col}=?")
                args.append(value)
        rows = svc.store.all(
            f"SELECT d.*, (SELECT COUNT(*) FROM checks c WHERE c.doc_id=d.id AND {BLOCKING.replace('status', 'c.status')})"
            f" AS open_checks FROM documents d WHERE {' AND '.join(where)} ORDER BY d.n DESC LIMIT ?",
            *args, limit)
        return {"documents": [brief(d) for d in rows]}

    @app.get("/api/v1/documents/{doc_id}", tags=["documents"])
    def document(doc_id: str, _: Viewer):
        d = svc.get(doc_id)
        versions = svc.store.all("SELECT id, version, status, created_at FROM documents WHERE "
                                 "doc_key=? ORDER BY version DESC", d["doc_key"])
        d.pop("n"), d.pop("doc_key")
        return {**d, "type_label": label(d["doc_type"]),
                "versions": versions, "fields": svc.fields(doc_id), "checks": svc.checks(doc_id),
                "links": brief(d)["links"]}

    @app.get("/api/v1/documents/{doc_id}/result", tags=["results"])
    def result(doc_id: str, _: Viewer):
        """Everything extracted from the document, as one JSON object."""
        return exporter.result(finished(doc_id))

    @app.get("/api/v1/documents/{doc_id}/chunks", tags=["results"])
    def chunks(doc_id: str, _: Viewer):
        svc.get(doc_id)
        out = svc.chunks(doc_id)
        ids = [c["dup_of"] for c in out if c["dup_of"]]
        others = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            others.update({o["id"]: o for o in svc.store.all(
                "SELECT c.id, c.text, c.page_start, d.filename, d.id AS document_id FROM chunks c "
                f"JOIN documents d ON d.id=c.doc_id WHERE c.id IN ({','.join('?' * len(part))})", *part)})
        from .pipeline.dedupe import word_diff
        for c in out:
            o = others.get(c["dup_of"])
            c["duplicate"] = o and {
                "chunk_id": o["id"], "document_id": o["document_id"], "filename": o["filename"],
                "page": o["page_start"], "score": c["dup_score"],
                "diff": word_diff(o["text"], c["text"]) if c["dup_score"] < 1 else []}
        return {"chunks": out}

    @app.get("/api/v1/documents/{doc_id}/changes", tags=["results"])
    def changes(doc_id: str, _: Viewer, since: str | None = None):
        """What changed, as chunks to write and to delete.

        Compares with the previous version, or with the older document ID in 'since'.
        """
        from .pipeline.dedupe import word_diff
        finished(doc_id)
        out = svc.changes(doc_id, since)
        for c in out["upsert"]:
            old = c.pop("previous_text")
            c["diff"] = word_diff(old, c["text"]) if old and old != c["text"] else []
        return out

    @app.get("/api/v1/documents/{doc_id}/source", tags=["documents"])
    def source(doc_id: str, _: Viewer):
        d = svc.get(doc_id)
        return FileResponse(svc.source(d), filename=d["filename"], media_type="application/octet-stream")

    @app.get("/api/v1/documents/{doc_id}/pages/{page}.png", tags=["documents"])
    def page_image(doc_id: str, page: int, _: Viewer):
        d = svc.get(doc_id)
        if d["kind"] != "pdf":
            raise HTTPException(404, "Word files have no fixed pages.")
        try:
            image = render_page(svc.source(d).read_bytes(), page, 1.6)
        except IndexError:
            raise HTTPException(404, "No such page.") from None
        buf = io.BytesIO()
        image.save(buf, "PNG")
        return Response(buf.getvalue(), media_type="image/png",
                        headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/v1/documents/{doc_id}/assets/{name}", tags=["documents"])
    def asset(doc_id: str, name: str, _: Viewer):
        if not svc.store.one("SELECT 1 AS ok FROM chunks WHERE doc_id=? AND asset=?", doc_id, name):
            raise HTTPException(404, "No such image.")
        return FileResponse(svc.files / doc_id / "assets" / name, headers={
            "Content-Security-Policy": "default-src 'none'"})

    # ---- review ----

    @app.put("/api/v1/documents/{doc_id}/fields/{name}", tags=["review"])
    def correct(doc_id: str, name: str, body: Correction, user: Reviewer):
        svc.correct_field(doc_id, name, body.value, body.reason, user.name)
        return document(doc_id, user)

    @app.post("/api/v1/documents/{doc_id}/checks/{check_id}/accept", tags=["review"])
    def accept(doc_id: str, check_id: int, body: Reason, user: Reviewer):
        svc.accept_check(doc_id, check_id, body.reason, user.name)
        return document(doc_id, user)

    @app.post("/api/v1/documents/{doc_id}/decision", tags=["review"])
    def decision(doc_id: str, body: Decision, user: Reviewer):
        svc.decide(doc_id, body.approve, body.comment, user.name)
        return document(doc_id, user)

    @app.post("/api/v1/documents/{doc_id}/rerun", status_code=202, tags=["review"])
    def rerun(doc_id: str, body: Rerun, user: Reviewer):
        svc.reprocess(doc_id, body.doc_type, user.name)
        return document(doc_id, user)

    @app.post("/api/v1/documents/{doc_id}/reopen", tags=["review"])
    def reopen(doc_id: str, body: Reason, user: Reviewer):
        """Put an approved document back into review to correct it."""
        svc.reopen(doc_id, body.reason, user.name)
        return document(doc_id, user)

    @app.post("/api/v1/documents/{doc_id}/withdraw", tags=["review"])
    def withdraw(doc_id: str, body: Reason, user: Admin):
        """Remove all versions from search. Files and history are kept."""
        svc.withdraw(doc_id, body.reason, user.name)
        return document(doc_id, user)

    # ---- export ----

    def exported(user, docs, fmt, name):
        with svc.store.tx() as db:
            for d in docs:
                audit(db, user.name, "exported", d["id"], format=fmt, file=name, status=d["status"])

    def package_response(user, docs, include_source, include_images):
        day = datetime.now(timezone.utc)
        with svc.store.tx() as db:
            n = db.execute("SELECT COUNT(*) AS n FROM audit WHERE action='package built' AND at>=?",
                           (day.strftime("%Y-%m-%d"),)).fetchone()["n"] + 1
            name = f"chunktrail_export_{day:%Y%m%d}_batch{n:02d}"
            audit(db, user.name, "package built", None, name=name, documents=[d["id"] for d in docs])
        exported(user, docs, "zip", f"{name}.zip")
        return Response(exporter.package(docs, name, include_source, include_images), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})

    @app.get("/api/v1/documents/{doc_id}/export", tags=["results"])
    def export(doc_id: str, user: Viewer, format: Annotated[str, Query()] = "json"):
        """Formats: json, jsonl (search index), csv, xml, dita."""
        if format not in FORMATS:
            raise HTTPException(422, f"format must be one of {', '.join(FORMATS)}.")
        d = finished(doc_id)
        data = getattr(exporter, format)(d)
        name = f"{d['id']}_v{d['version']}.{format}"
        exported(user, [d], format, name)
        return Response(data, media_type=FORMATS[format],
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/v1/documents/{doc_id}/package", tags=["results"])
    def package(doc_id: str, user: Viewer, include_source: bool = False, include_images: bool = True):
        """ZIP with metadata.xml, the extracted XML, section files and images.

        The original file is left out unless include_source=true; the caller usually has it.
        include_images=false leaves only XML, for callers that need text and values.
        """
        return package_response(user, [finished(doc_id)], include_source, include_images)

    @app.post("/api/v1/packages", tags=["results"])
    def packages(body: Batch, user: Viewer):
        """One ZIP for several documents."""
        return package_response(user, [finished(i) for i in dict.fromkeys(body.document_ids)],
                                body.include_source, body.include_images)

    @app.get("/api/v1/overview", tags=["service"])
    def overview(_: Viewer):
        """Numbers for a start page."""
        q = svc.store.all
        latest = "d.n=(SELECT MAX(x.n) FROM documents x WHERE x.doc_key=d.doc_key)"
        rules = svc.store.one(f"SELECT COUNT(*) AS n FROM documents d WHERE status='approved' AND decided_by=? AND {latest}",
                              BY_RULE)["n"]
        waiting = q("SELECT d.*, (SELECT COUNT(*) FROM checks c WHERE c.doc_id=d.id AND "
                    f"{BLOCKING.replace('status', 'c.status')}) AS open_checks, (SELECT message FROM checks c WHERE "
                    f"c.doc_id=d.id AND {BLOCKING.replace('status', 'c.status')} LIMIT 1) AS first_finding "
                    f"FROM documents d WHERE status IN ('needs_review','failed') AND {latest} ORDER BY d.n DESC LIMIT 8")
        return {
            "status": {r["status"]: r["n"] for r in q(
                f"SELECT status, COUNT(*) AS n FROM documents d WHERE {latest} GROUP BY status")},
            "pages": svc.store.one(f"SELECT COALESCE(SUM(pages),0) AS n FROM documents d WHERE {latest}")["n"],
            "approved_by_rule": rules,
            "types": [{**r, "label": label(r["doc_type"])} for r in q(
                f"SELECT doc_type, COUNT(*) AS n FROM documents d WHERE status IN ('approved','needs_review') AND {latest} "
                "GROUP BY doc_type ORDER BY n DESC")],
            "waiting": [{**brief(d), "first_finding": d["error"] or d["first_finding"]} for d in waiting],
            "events": [public_event(e) for e in q("SELECT * FROM events ORDER BY seq DESC LIMIT 10")]}

    # ---- search, events, audit, types ----

    @app.get("/api/v1/search", tags=["search"])
    def search(_: Viewer, q: Annotated[str, Query(min_length=1, max_length=300)],
               approved_only: bool = False, doc_type: str | None = None, tag: str | None = None,
               limit: Annotated[int, Query(ge=1, le=100)] = 20):
        """Search the current version of every document, or only approved versions."""
        return {"results": svc.search(q, approved_only, doc_type, tag, limit)}

    @app.get("/api/v1/events", tags=["events"])
    def events(_: Viewer, after: Annotated[int, Query(ge=0)] = 0,
               limit: Annotated[int, Query(ge=1, le=500)] = 100):
        """Changes in order. Keep the last seq and pass it as 'after' next time."""
        rows = svc.store.all("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?", after, limit)
        return {"events": [public_event(e) for e in rows], "next": rows[-1]["seq"] if rows else after}

    @app.get("/api/v1/audit", tags=["audit"])
    def audit_log(_: Admin, doc_id: str | None = None,
                  limit: Annotated[int, Query(ge=1, le=1000)] = 200):
        sql, args = "SELECT * FROM audit", []
        if doc_id:
            sql, args = sql + " WHERE doc_id=?", [doc_id]
        return {"entries": svc.store.all(sql + " ORDER BY seq DESC LIMIT ?", *args, limit),
                "verification": verify_audit(svc.store)}

    @app.get("/api/v1/doctypes", tags=["document types"])
    def doctypes(_: Viewer):
        return {"types": [{"name": n, "label": s.get("label", n),
                           "fields": len(s.get("fields") or {}), "checks": len(s.get("checks") or []),
                           "yaml": yaml.safe_dump(s, sort_keys=False, allow_unicode=True)}
                          for n, s in svc.config["types"].items()],
                "tags": sorted(svc.config.get("tags") or {})}

    @app.put("/api/v1/doctypes/{name}", tags=["document types"])
    def save_type(name: str, body: TypeText, user: Admin):
        """Add or change a document type. New imports use it at once."""
        try:
            spec = yaml.safe_load(body.yaml)
        except yaml.YAMLError as exc:
            raise HTTPException(422, f"Invalid YAML: {str(exc)[:200]}") from exc
        svc.save_type(name, spec, user.name)
        return doctypes(user)

    @app.post("/api/v1/samples", status_code=202, tags=["service"])
    def samples(user: Reviewer):
        if not demo:
            raise HTTPException(404, "Samples are only available in demo mode.")
        docs = []
        for path in sorted((ROOT / "samples").iterdir()):
            if path.suffix in (".pdf", ".docx"):
                # "1_SOP_x.v2.pdf" is version 2 of "SOP_x.pdf".
                name = path.name.split("_", 1)[1].replace(".v2.", ".")
                data = path.read_bytes()
                if svc.store.one("SELECT 1 AS ok FROM documents WHERE sha256=?",
                                 hashlib.sha256(data).hexdigest()):
                    continue            # already loaded
                docs += svc.submit(name, data, user.name)[0]
        return {"documents": [brief(d) for d in docs], "skipped": []}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html", headers={
            "Content-Security-Policy": CSP, "Cache-Control": "no-cache"})

    return app
