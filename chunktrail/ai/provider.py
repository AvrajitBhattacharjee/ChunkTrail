"""The only place that talks to an AI service.

Every call is limited, retried, timed and written to the usage log here, so no
other module needs to know which service is used.
"""

import json
import logging
import random
import threading
import time
import urllib.error
import urllib.request

import numpy as np

from ..store import dumps, now

log = logging.getLogger("chunktrail")
BATCH = 64                                      # texts in one embedding request
RETRY = {408, 409, 429, 500, 502, 503, 504}


class AIError(Exception):
    """status is what our own caller should see."""

    def __init__(self, message, status=503):
        super().__init__(message)
        self.message, self.status = message, status


class Breaker:
    """Stop calling a service that keeps failing, and try it again after a pause."""

    def __init__(self, failures, seconds):
        self.limit, self.seconds = failures, seconds
        self.lock, self.failures, self.until, self.trial = threading.Lock(), 0, 0.0, False

    @property
    def open(self):
        return self.failures >= self.limit and time.monotonic() < self.until

    def enter(self):
        with self.lock:
            if self.failures < self.limit:
                return
            left = self.until - time.monotonic()
            if left > 0 or self.trial:
                raise AIError("The AI service keeps failing, so calls are paused. "
                              f"The next try is in {max(1, round(left))} s.")
            self.trial = True                   # one call finds out whether it is back

    def leave(self, ok):
        with self.lock:
            self.trial = False
            self.failures = 0 if ok else self.failures + 1
            if self.failures >= self.limit:
                self.until = time.monotonic() + self.seconds

    def release(self):
        """The call never said anything about the health of the service."""
        with self.lock:
            self.trial = False


class Provider:
    def __init__(self, cfg, store):
        self.cfg, self.store = cfg, store
        self.breaker = Breaker(cfg.ai_breaker_failures, cfg.ai_breaker_seconds)
        self.slots = threading.BoundedSemaphore(cfg.ai_parallel)
        self.last_error = None

    @property
    def embed_model(self):
        return self.cfg.ai_embed_model if self.cfg.ai != "off" else ""

    @property
    def chat_model(self):
        return self.cfg.ai_chat_model if self.cfg.ai != "off" else ""

    @property
    def vector_key(self):
        """Vectors can only be compared when all of this is the same."""
        return f"{self.embed_model}|{self.cfg.ai_passage_prefix}" if self.embed_model else ""

    # ---- usage ----

    def cost(self, kind, tokens_in, tokens_out):
        """None when no price is set: an unknown price is not a price of zero."""
        c = self.cfg
        prices = (c.ai_price_embed, 0.0) if kind == "embedding" else (c.ai_price_in, c.ai_price_out)
        if None in prices:
            return None
        return (tokens_in * prices[0] + tokens_out * prices[1]) / 1e6

    def record(self, who, kind, model, status, tokens_in=0, tokens_out=0, ms=0, detail=None):
        with self.store.tx() as db:
            db.execute("INSERT INTO ai_log(at, actor, kind, model, status, tokens_in, tokens_out, ms, cost, detail)"
                       " VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (now(), who, kind, model, status, tokens_in, tokens_out, ms,
                        self.cost(kind, tokens_in, tokens_out), dumps(detail or {})))

    def tokens_today(self):
        return self.store.one("SELECT COALESCE(SUM(tokens_in + tokens_out), 0) AS n FROM ai_log WHERE at>=?",
                              now()[:10])["n"]

    # ---- calls ----

    def _request(self, model, action, body):
        c = self.cfg
        base = c.ai_endpoint.rstrip("/")
        headers = {"Content-Type": "application/json"}
        if c.ai == "azure":
            url = f"{base}/openai/deployments/{model}/{action}?api-version={c.ai_api_version}"
            headers["api-key"] = c.ai_key
        else:
            url, body = f"{base}/{action}", {"model": model, **body}
            headers["Authorization"] = f"Bearer {c.ai_key}"
        return urllib.request.Request(url, json.dumps(body).encode(), headers)

    def _call(self, who, kind, model, action, body, detail):
        limit = self.cfg.ai_daily_tokens
        if limit and self.tokens_today() >= limit:
            raise AIError(f"Today's limit of {limit:,} tokens is used up.", 429)
        start, problem = time.perf_counter(), ""
        for attempt in range(1, self.cfg.ai_attempts + 1):
            self.breaker.enter()
            pause = min(8, 0.5 * 2 ** attempt) * random.uniform(0.7, 1.3)
            try:
                with self.slots, urllib.request.urlopen(
                        self._request(model, action, body), timeout=self.cfg.ai_timeout) as r:
                    out = json.load(r)
                self.breaker.leave(True)
                self.last_error = None
                used = out.get("usage") or {}
                self.record(who, kind, model, "ok", used.get("prompt_tokens") or 0,
                            used.get("completion_tokens") or 0,
                            round((time.perf_counter() - start) * 1000), {**detail, "attempts": attempt})
                return out
            except urllib.error.HTTPError as exc:
                text = exc.read(2000).decode("utf-8", "replace")
                problem = f"HTTP {exc.code}"
                log.warning("AI %s call failed: %s %s", kind, exc.code, text[:300])
                if exc.code not in RETRY:       # our request is wrong; the service is fine
                    self.breaker.release()
                    problem += {401: ": the key was refused", 403: ": access was refused",
                                404: ": the model or address was not found"}.get(exc.code, ": the request was refused")
                    break
                self.breaker.leave(False)
                try:
                    pause = min(30.0, float(exc.headers.get("Retry-After") or pause))
                except ValueError:
                    pass
            except (OSError, ValueError) as exc:
                problem = "no answer in time" if isinstance(exc, TimeoutError) else "it could not be reached"
                log.warning("AI %s call failed: %s", kind, exc)
                self.breaker.leave(False)
            if attempt < self.cfg.ai_attempts:
                time.sleep(pause)
        self.last_error = {"at": now(), "message": problem}
        self.record(who, kind, model, "failed", ms=round((time.perf_counter() - start) * 1000),
                    detail={**detail, "error": problem})
        raise AIError(f"The AI service did not work: {problem}.")

    def embed(self, texts, who, query=False, detail=None):
        """One vector of length 1 per text."""
        model = self.embed_model
        if not model:
            raise AIError("No embedding model is set up on this server.", 409)
        prefix = self.cfg.ai_query_prefix if query else self.cfg.ai_passage_prefix
        parts = []
        for i in range(0, len(texts), BATCH):
            batch = [prefix + t for t in texts[i:i + BATCH]]
            data = self._call(who, "embedding", model, "embeddings", {"input": batch},
                              {**(detail or {}), "texts": len(batch)}).get("data") or []
            if len(data) != len(batch):
                raise AIError("The AI service returned the wrong number of vectors.", 502)
            parts.append(np.array([d["embedding"] for d in sorted(data, key=lambda d: d.get("index", 0))],
                                  dtype=np.float32))
        out = np.vstack(parts)
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)

    def chat(self, messages, who, detail=None):
        model = self.chat_model
        if not model:
            raise AIError("No answer model is set up on this server.", 409)
        body = {"messages": messages}
        if self.cfg.ai_temperature is not None:
            body["temperature"] = self.cfg.ai_temperature
        out = self._call(who, "answer", model, "chat/completions", body, detail or {})
        try:
            text = out["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise AIError("The AI service returned no answer.", 502) from None
        used = out.get("usage") or {}
        return text.strip(), {"in": used.get("prompt_tokens") or 0, "out": used.get("completion_tokens") or 0}
