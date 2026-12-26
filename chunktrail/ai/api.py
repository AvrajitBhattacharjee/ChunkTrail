"""HTTP API of the AI parts. Each one can be used without the others."""

import json
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..service import ServiceError
from .answer import Answers
from .index import Index, Indexer
from .passages import PROFILE, ProfileError, count, from_text
from .provider import AIError

Mode = Literal["auto", "word", "meaning", "both"]
Question = Annotated[str, Field(min_length=2, max_length=2000)]


class Profile(BaseModel):
    """Sizes in words. Leave a value out to use the server's setting."""
    max_words: int | None = None
    min_words: int | None = None
    overlap_words: int | None = None
    context: bool | None = Field(None, description="Put title and section in front of the text to embed.")
    values: bool | None = Field(None, description="Add a passage with the extracted fields.")

    def merged(self, base):
        return {**base, **self.model_dump(exclude_none=True)}


class Divide(BaseModel):
    document_id: str | None = None
    text: str | None = Field(None, max_length=2_000_000)
    title: str = Field("", max_length=500)
    profile: Profile = Profile()


class Texts(BaseModel):
    texts: list[Annotated[str, Field(min_length=1, max_length=20_000)]] = Field(min_length=1, max_length=256)
    query: bool = Field(False, description="True for questions, false for passages.")


class Filters(BaseModel):
    doc_types: list[str] = Field([], max_length=100)
    document_ids: list[str] = Field([], max_length=500)
    external_ids: list[str] = Field([], max_length=500)


class Find(BaseModel):
    question: Question
    mode: Mode = "auto"
    limit: int = Field(8, ge=1, le=50)
    filters: Filters = Filters()


class OwnPassage(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    title: str = Field("", max_length=500)
    id: str | None = Field(None, max_length=300)


class Ask(Find):
    limit: int = Field(8, ge=1, le=20)
    passages: list[OwnPassage] | None = Field(None, max_length=20, description=(
        "Passages from your own search. Leave it out to search the documents stored here."))
    fresh: bool = Field(False, description="Ask the model again instead of reusing an earlier answer.")


def add_routes(app, svc, users, limit):
    Viewer, Reviewer, Admin = users
    cfg = svc.settings
    index = Index(svc)
    answers = Answers(index)
    provider = index.provider

    def named(found):
        """The same name for the ID everywhere in the API."""
        return [{"passage_id": p.pop("id"), **p} for p in found]

    def paid(user):
        limit(user, "ai", cfg.ai_requests_per_minute)

    @app.exception_handler(AIError)
    async def ai_error(_, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": exc.message}, exc.status)

    @app.exception_handler(ProfileError)
    async def profile_error(_, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": str(exc)}, 422)

    @app.get("/api/v1/ai/status", tags=["ai"])
    def status(user: Viewer):
        """Which parts are ready, and how far the index is."""
        return {"service": cfg.ai, "embedding_model": provider.embed_model or None,
                "answer_model": provider.chat_model or None, "paused": provider.breaker.open,
                "last_error": provider.last_error, "index": index.counts(), "profile": index.profile(),
                "defaults": PROFILE}

    @app.put("/api/v1/ai/profile", tags=["ai"])
    def save_profile(body: Profile, user: Admin):
        """Change how documents are divided. The index is rebuilt in the background."""
        return index.save_profile(body.merged(index.profile()), user.name)

    @app.post("/api/v1/ai/passages", tags=["ai"])
    def divide(body: Divide, _: Viewer):
        """Divide a stored document, or any text you send, into passages. Uses no AI service."""
        if (body.document_id is None) == (body.text is None):
            raise HTTPException(422, "Send either document_id or text.")
        profile = body.profile.merged(index.profile())
        if body.text is not None:
            found = named(from_text(body.text, profile, body.title))
        else:
            d = svc.get(body.document_id)
            if d["status"] in ("queued", "processing", "failed"):
                raise ServiceError(409, f"This document is {d['status']}; there is no result yet.")
            found = named(index.passages_of(d, profile))
        sizes = sorted(p["words"] for p in found) or [0]
        return {"passages": found, "summary": {
            "passages": len(found), "words": sum(sizes), "median_words": sizes[len(sizes) // 2],
            "largest_words": sizes[-1], "input_words": sum(count(p["input"]) for p in found)}}

    @app.get("/api/v1/documents/{doc_id}/passages", tags=["ai"])
    def document_passages(doc_id: str, user: Viewer, vectors: bool = False,
                          format: Annotated[Literal["json", "jsonl"], Query()] = "json"):
        """Passages of a document for your own vector store; with vectors=true also embedded."""
        d = svc.get(doc_id)
        if d["status"] in ("queued", "processing", "failed"):
            raise ServiceError(409, f"This document is {d['status']}; there is no result yet.")
        found = named(index.passages_of(d))
        if vectors:
            paid(user)
            made = index.vectors_for([(p["hash"], p["input"]) for p in found], user.name)
            for p in found:
                p["vector"] = [round(float(x), 6) for x in made[p["hash"]]]
        head = {"document_id": d["id"], "external_id": d["external_id"], "document_key": d["doc_key"],
                "version": d["version"], "status": d["status"], "doc_type": d["doc_type"], "title": d["title"],
                "filename": d["filename"], "embedding_model": provider.embed_model if vectors else None}
        if format == "jsonl":
            lines = "".join(json.dumps({**head, **p}, ensure_ascii=False) + "\n" for p in found)
            return Response(lines, media_type="application/x-ndjson", headers={
                "Content-Disposition": f'attachment; filename="{d["id"]}_v{d["version"]}_passages.jsonl"'})
        return {**head, "passages": found}

    @app.post("/api/v1/ai/embeddings", tags=["ai"])
    def embeddings(body: Texts, user: Viewer):
        """Vectors of length 1 for any texts, with this server's limits and retries."""
        paid(user)
        made = provider.embed(body.texts, user.name, body.query)
        return {"model": provider.embed_model, "dimensions": int(made.shape[1]),
                "vectors": [[round(float(x), 6) for x in v] for v in made]}

    @app.post("/api/v1/ai/search", tags=["ai"])
    def search(body: Find, user: Viewer):
        """The best passages of the approved documents, by word, by meaning or both."""
        if body.mode != "word" and provider.embed_model:
            paid(user)
        out = index.retrieve(body.question, user.name, body.mode, body.limit, body.filters.model_dump())
        out.pop("vector")
        return out

    @app.post("/api/v1/ai/answers", tags=["ai"])
    def ask(body: Ask, user: Viewer):
        """An answer with checked sources, from the stored documents or from passages you send."""
        paid(user)
        return answers.ask(body.question.strip(), user.name, body.mode, body.limit, body.filters.model_dump(),
                           None if body.passages is None else [p.model_dump() for p in body.passages], body.fresh)

    @app.get("/api/v1/ai/usage", tags=["ai"])
    def usage(_: Admin, days: Annotated[int, Query(ge=1, le=365)] = 30):
        """Calls, tokens, cost and errors of the AI service."""
        since = "?"
        back = (datetime.now(timezone.utc) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        group = ("COUNT(*) AS calls, COUNT(CASE WHEN status='failed' THEN 1 END) AS failed, COUNT(CASE WHEN status='reused' THEN 1 END) AS reused, "
                 "COALESCE(SUM(tokens_in),0) AS tokens_in, COALESCE(SUM(tokens_out),0) AS tokens_out, "
                 "SUM(cost) AS cost, CAST(AVG(CASE WHEN status='ok' THEN ms END) AS INTEGER) AS ms")
        q = svc.store.all
        return {"days": q(f"SELECT substr(at,1,10) AS day, kind, {group} FROM ai_log WHERE at>={since} "
                          "GROUP BY day, kind ORDER BY day", back),
                "people": q(f"SELECT actor, {group} FROM ai_log WHERE at>={since} GROUP BY actor "
                            "ORDER BY SUM(tokens_in+tokens_out) DESC LIMIT 20", back),
                "total": svc.store.one(f"SELECT {group} FROM ai_log WHERE at>={since}", back),
                "kinds": q(f"SELECT kind, {group} FROM ai_log WHERE at>={since} GROUP BY kind", back),
                "latest": q("SELECT * FROM ai_log WHERE actor!='index' ORDER BY id DESC LIMIT 25"),
                "currency": cfg.ai_currency, "tokens_today": provider.tokens_today(),
                "daily_limit": cfg.ai_daily_tokens or None}

    return Indexer(index)
