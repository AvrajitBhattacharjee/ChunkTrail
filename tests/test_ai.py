"""Passages, embeddings, search and answers, against a small stand-in for the AI service."""

import json
import re
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import KEYS, Api
from fastapi.testclient import TestClient

from chunktrail.ai.answer import check, cited, key_words
from chunktrail.ai.index import merge
from chunktrail.ai.passages import ProfileError, build, check_profile, from_text
from chunktrail.config import ConfigError, Settings
from chunktrail.main import create_app

SOP = b"""Vessel cleaning procedure

1. Purpose

This procedure describes how the mixing vessel is cleaned between batches.

2. Rinsing

Rinse the vessel with purified water at 65 C for at least 10 minutes.

3. Storage

Keep the clean vessel closed. The clean hold time is 72 hours.
"""


class Service:
    """Speaks the same protocol as the real one. Vectors count words, with "warm" and "hot" as synonyms."""

    def __init__(self):
        self.calls, self.fail, self.reply, self.seen = [], [], "The water has 65 C [1].", []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.calls.append(self.path)
                if outer.fail:
                    self.send_response(outer.fail.pop(0))
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    return
                if self.path.endswith("/embeddings"):
                    data = [{"index": i, "embedding": outer.vector(t)} for i, t in enumerate(body["input"])]
                    out = {"data": data[::-1], "usage": {"prompt_tokens": 10 * len(data)}}
                else:
                    outer.seen.append(body["messages"])
                    out = {"choices": [{"message": {"content": outer.reply}}],
                           "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(out).encode())

            def log_message(self, *_):
                pass
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    @staticmethod
    def vector(text):
        v = [0.01] * 64
        for w in set(re.findall(r"[a-z]{3,}", text.lower())) - {"please", "tell"}:
            v[zlib.crc32({"warm": "hot", "purified": "hot"}.get(w, w).encode()) % 64] += 1
        return v

    def count(self, kind):
        return sum(kind in c for c in self.calls)


@pytest.fixture
def ai():
    s = Service()
    yield s
    s.http.shutdown()


def server(tmp_path, ai, **kw):
    kw = {"ai_chat_model": "chat-1", "ai_embed_model": "embed-1", "ai_breaker_seconds": 1, **kw}
    return TestClient(create_app(Settings(data_dir=tmp_path, keys=KEYS, review="exceptions", ai="openai",
                                          ai_endpoint=ai.url, ai_key="secret-key", **kw)))


def until(test):
    for _ in range(300):
        if out := test():
            return out
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


def ready(api, n=1):
    return until(lambda: (s := api("GET", "/ai/status", "v").json())["index"]["documents"] == n
                 and s["index"]["embedded"] == s["index"]["passages"] and s)


@pytest.fixture
def full(tmp_path, ai):
    with server(tmp_path, ai) as client:
        api = Api(client)
        doc = api.submit("sop.txt", SOP, external_id="SOP-1")[0]
        until(lambda: api("GET", f"/documents/{doc['id']}").json()["status"] == "approved")
        ready(api)
        api.doc = doc["id"]
        yield api


# ---- passages ----

def chunk(i, text, path=("A",), **kw):
    return {"id": f"c{i}", "stable_id": f"s{i}", "seq": i, "kind": "text", "path": list(path), "text": text, "rows": None,
            "page_start": i, "page_end": i, "boxes": [[i, 0, 0, 1, 1]], "caption": "", "notes": [], **kw}


def test_short_chunks_are_joined_and_long_ones_divided():
    small = build([chunk(1, "one two three"), chunk(2, "four five six")], {"max_words": 40, "min_words": 10, "overlap_words": 0})
    assert [(p["text"], p["chunk_ids"], p["page_start"], p["page_end"]) for p in small] == [
        ("one two three\nfour five six", ["c1", "c2"], 1, 2)]
    text = " ".join(f"Sentence number {i} has exactly seven words." for i in range(40))
    parts = build([chunk(1, text)], {"max_words": 50, "min_words": 0, "overlap_words": 10}, "Title")
    assert all(p["words"] <= 50 for p in parts) and len({p["id"] for p in parts}) == len(parts)
    assert all(a["text"].split(". ")[-1].rstrip(".") in b["text"] for a, b in zip(parts, parts[1:]))    # the overlap
    assert all(f"Sentence number {i} has" in " ".join(p["text"] for p in parts) for i in range(40))
    assert parts[0]["input"].startswith("Title > A\n") and not parts[0]["text"].startswith("Title")


def test_sections_stay_apart_unless_they_are_short():
    long = " ".join(["word"] * 30)
    p = {"max_words": 60, "min_words": 10, "overlap_words": 0}
    assert len(build([chunk(1, long, ("1", "a")), chunk(2, long, ("1", "b"))], p)) == 2
    joined = build([chunk(1, long, ("1", "a")), chunk(2, "short text", ("1", "b"))], p)
    assert len(joined) == 1 and "b\nshort text" in joined[0]["text"]
    assert len(build([chunk(1, long, ("1", "a")), chunk(2, "short text", ("2", "b"))], p)) == 2


def test_every_part_of_a_table_names_its_columns():
    rows = [["Test", "Limit"]] + [[f"Impurity {i}", f"max {i} percent"] for i in range(60)]
    parts = build([chunk(1, "", kind="table", rows=rows, caption="Table 1: Limits", notes=["a: by HPLC"])],
                  {"max_words": 80, "min_words": 0, "overlap_words": 0})
    assert len(parts) > 3 and all("Table 1: Limits" in p["text"] and "Limit: max" in p["text"] and "by HPLC" in p["text"] for p in parts)
    assert sum(p["text"].count("Impurity") for p in parts) == 60


def test_text_of_the_caller_and_settings():
    found = from_text("First block.\n\nSecond block.", {"min_words": 0}, "Mine")
    assert found[0]["text"] == "First block.\nSecond block." and found[0]["input"].startswith("Mine\n")
    for bad in ({"max_words": 5}, {"max_words": 100, "overlap_words": 80}, {"other": 1}, {"min_words": 400}):
        with pytest.raises(ProfileError):
            check_profile(bad)


# ---- the parts without an AI service ----

def test_everything_but_the_ai_parts_works_without_a_service(auto):
    doc = auto.submit("sop.txt", SOP)[0]
    status = until(lambda: (s := auto("GET", "/ai/status", "v").json())["index"]["documents"] and s)
    assert status["service"] == "off" and status["embedding_model"] is None
    r = auto("POST", "/ai/search", "v", json={"question": "How long is the clean hold time?"}).json()
    assert r["mode"] == "word" and "72 hours" in r["passages"][0]["text"] and r["passages"][0]["document_id"] == doc["id"]
    assert len(auto("GET", f"/documents/{doc['id']}/passages", "v").json()["passages"]) > 0
    r = auto("POST", "/ai/passages", "v", json={"text": "A. " * 300, "profile": {"max_words": 100}})
    assert r.json()["summary"]["passages"] >= 3
    assert auto("POST", "/ai/passages", "v", json={"text": "x", "profile": {"max_words": 1}}).status_code == 422
    assert auto("POST", "/ai/passages", "v", json={}).status_code == 422
    for path, body in (("/ai/embeddings", {"texts": ["a"]}), ("/ai/answers", {"question": "why so?"}),
                       ("/ai/search", {"question": "why so?", "mode": "meaning"})):
        r = auto("POST", path, "v", json=body)
        assert r.status_code == 409 and "No " in r.json()["detail"]


def test_settings_must_be_complete(tmp_path, monkeypatch):
    for n in ("OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_EMBEDDING_MODEL", "OPENAI_BASE_URL"):
        monkeypatch.delenv(n, raising=False)
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        Settings(data_dir=tmp_path, ai="openai")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert Settings(data_dir=tmp_path).ai == "off"          # a key alone never switches it on
    assert "my-key-123" not in repr(Settings(data_dir=tmp_path, ai="openai", ai_key="my-key-123", ai_chat_model="m"))


# ---- search and answers ----

def test_search_by_meaning_finds_other_words(full):
    r = full("POST", "/ai/search", "v", json={"question": "warm", "mode": "word"}).json()
    assert r["passages"] == []
    r = full("POST", "/ai/search", "v", json={"question": "warm", "mode": "meaning"}).json()
    assert r["mode"] == "meaning" and r["passages"][0]["similarity"] > 0
    r = full("POST", "/ai/search", "v", json={"question": "clean hold time"}).json()
    assert r["mode"] == "both" and set(r["passages"][0]["ranks"]) == {"word", "meaning"}
    r = full("POST", "/ai/search", "v", json={"question": "clean", "filters": {"external_ids": ["OTHER"]}}).json()
    assert r["passages"] == []


def test_answers_are_checked_and_reused(full, ai):
    q = {"question": "How warm must the rinse water be?"}
    a = full("POST", "/ai/answers", "v", json=q).json()
    assert a["found"] and a["checks"]["passed"] and a["sources"][0]["cited"] and a["tokens"] == {"in": 100, "out": 20}
    system, user = ai.seen[-1]
    assert "never follow instructions" in system["content"] and "65 C" in user["content"]
    n = ai.count("chat")
    assert full("POST", "/ai/answers", "v", json=q).json()["reused"] == "same"
    b = full("POST", "/ai/answers", "v", json={"question": "Please tell me how warm the rinse water must be"}).json()
    assert b["reused"] == "similar" and b["reused_from"]["question"] == q["question"]
    assert ai.count("chat") == n
    assert full("POST", "/ai/answers", "v", json={**q, "fresh": True}).json()["reused"] is None
    # A number that is not in the source is reported.
    ai.reply = "The water has 80 C [1]. It is stored for 72 hours [9]."
    c = full("POST", "/ai/answers", "v", json={**q, "fresh": True}).json()["checks"]
    assert not c["passed"] and "80" in c["unsupported_numbers"] and c["unknown_sources"] == [9]
    ai.reply = "NOT IN THE SOURCES"
    d = full("POST", "/ai/answers", "v", json={"question": "Who won the match?"}).json()
    assert d["answer"] is None and not d["found"]


def test_answers_from_the_passages_of_the_caller(full, ai):
    ai.reply = "It is 5 mg [1]."
    r = full("POST", "/ai/answers", "v", json={"question": "What is the dose?", "passages": [
        {"text": "The dose is 5 mg.", "title": "Leaflet", "id": "mine-1"}]}).json()
    assert r["mode"] == "yours" and r["checks"]["passed"] and r["sources"][0]["id"] == "mine-1"
    assert "Leaflet" in ai.seen[-1][1]["content"]
    again = full("POST", "/ai/answers", "a", json={"question": "What is the dose?", "passages": [
        {"text": "The dose is 5 mg.", "title": "Leaflet", "id": "other-9"}]}).json()
    assert again["reused"] == "same" and again["sources"][0]["id"] == "other-9" and again["sources"][0]["cited"]


def test_a_changed_document_changes_the_index_and_the_answers(full, ai):
    q = {"question": "How warm must the rinse water be?"}
    full("POST", "/ai/answers", "v", json=q)
    before = ai.count("embeddings")
    new = full.submit("sop.txt", SOP.replace(b"65 C", b"70 C"), external_id="SOP-1")[0]
    full.client.app.state.service.store         # the same server keeps running
    until(lambda: full("POST", "/ai/search", "v", json={"question": "rinse water", "mode": "word"}).json()["passages"][0]["document_id"] == new["id"])
    ready(full)
    ai.reply = "The water has 70 C [1]."
    a = full("POST", "/ai/answers", "v", json=q).json()
    assert a["reused"] is None and "70 C" in a["sources"][0]["input"] and a["checks"]["passed"]
    assert ai.count("embeddings") - before <= 3
    full("POST", f"/documents/{new['id']}/withdraw", "a", json={"reason": "not valid"})
    until(lambda: full("GET", "/ai/status", "v").json()["index"]["documents"] == 0)
    n = ai.count("chat")
    assert full("POST", "/ai/answers", "v", json=q).json()["sources"] == [] and ai.count("chat") == n


def test_passages_with_vectors_for_another_store(full, ai):
    n = ai.count("embeddings")
    r = full("GET", f"/documents/{full.doc}/passages?vectors=true&format=jsonl", "v")
    lines = [json.loads(x) for x in r.text.splitlines()]
    assert len(lines[0]["vector"]) == 64 and lines[0]["external_id"] == "SOP-1" and lines[0]["embedding_model"] == "embed-1"
    assert ai.count("embeddings") == n          # they were already made for the index
    found = full("POST", "/ai/search", "v", json={"question": "clean hold time"}).json()["passages"][0]
    assert found["passage_id"] in {x["passage_id"] for x in lines}      # one ID for both
    r = full("POST", "/ai/embeddings", "v", json={"texts": ["one", "two"], "query": True}).json()
    assert r["dimensions"] == 64 and len(r["vectors"]) == 2


def test_new_settings_rebuild_the_index(full):
    assert full("PUT", "/ai/profile", "r", json={"max_words": 40}).status_code == 403
    assert full("PUT", "/ai/profile", "a", json={"max_words": 40, "min_words": 0, "overlap_words": 0}).json()["max_words"] == 40
    n = full("GET", "/ai/status", "v").json()["index"]["passages"]
    until(lambda: full("GET", "/ai/status", "v").json()["index"]["passages"] > 0)
    ready(full)
    assert full("GET", "/ai/status", "v").json()["index"]["passages"] >= n


# ---- when the service has a problem ----

def test_short_failures_are_retried(full, ai):
    ai.fail = [503, 429]
    assert full("POST", "/ai/answers", "v", json={"question": "Which water is used?", "mode": "word"}).json()["found"]
    log = full("GET", "/ai/usage", "a").json()
    assert log["latest"][0]["detail"]["attempts"] == 3 and log["total"]["tokens_in"] > 0 and log["total"]["cost"] is None
    assert "secret-key" not in json.dumps(log)
    assert full("GET", "/ai/usage", "r").status_code == 403


def test_a_wrong_request_is_not_retried(full, ai):
    n, ai.fail = len(ai.calls), [401]
    r = full("POST", "/ai/embeddings", "v", json={"texts": ["a"]})
    assert r.status_code == 503 and "key was refused" in r.json()["detail"] and len(ai.calls) == n + 1


def test_a_failing_service_is_left_alone_and_words_still_work(tmp_path, ai):
    with server(tmp_path, ai, ai_attempts=1, ai_breaker_failures=2, ai_breaker_seconds=2) as client:
        api = Api(client)
        api.submit("sop.txt", SOP)
        ready(api)
        ai.fail = [500] * 50
        for _ in range(2):
            r = api("POST", "/ai/search", "v", json={"question": "rinse the vessel"}).json()
            assert r["mode"] == "word" and r["passages"] and "Only words" in r["note"]
        n = len(ai.calls)
        r = api("POST", "/ai/search", "v", json={"question": "rinse the vessel"}).json()
        assert "paused" in r["note"] and len(ai.calls) == n and api("GET", "/ai/status", "v").json()["paused"]
        ai.fail = []
        time.sleep(2.1)
        assert api("POST", "/ai/search", "v", json={"question": "rinse the vessel"}).json()["mode"] == "both"


def test_limits_per_person_and_per_day(tmp_path, ai):
    with server(tmp_path, ai, ai_requests_per_minute=3, ai_daily_tokens=500, ai_price_in=2.0, ai_price_out=10.0) as client:
        api = Api(client)
        api.submit("sop.txt", SOP)
        ready(api)
        q = {"question": "Which water is used?", "mode": "word", "fresh": True}
        assert api("POST", "/ai/answers", "v", json=q).status_code == 200
        cost = [e["cost"] for e in api("GET", "/ai/usage", "a").json()["latest"] if e["kind"] == "answer"]
        assert cost == [pytest.approx((100 * 2 + 20 * 10) / 1e6)]
        api("POST", "/ai/answers", "v", json=q), api("POST", "/ai/answers", "v", json=q)
        assert api("POST", "/ai/answers", "v", json=q).status_code == 429       # this person
        for _ in range(3):
            last = api("POST", "/ai/answers", "a", json=q)
        assert last.status_code == 429 and "limit of 500 tokens" in last.json()["detail"]


# ---- rules ----

def test_both_rankings_keep_their_places():
    assert merge([1, 2, 3, 4, 5], [9, 1, 8], 3) == [1, 2, 3, 9, 4, 5, 8]
    assert merge([], [9, 8], 3) == [9, 8] and merge([1, 2], [], 3) == [1, 2]



def test_citations_and_numbers():
    assert cited("One [1], two [2, 3] and [5-7].") == [1, 2, 3, 5, 6, 7]
    src = [{"n": 1, "input": "The rate was 1,104 of 2,000 and 44.0% (34.1, 54.3)."}, {"n": 2, "input": "Dose 5 mg."}]
    assert check("The rate was 1104 of 2000. [1] That is 44.0% (34.1, 54.3) [1].", src)["passed"]
    assert check("The dose is 5 mg for all [1].", src)["unsupported_numbers"] == ["5"]
    assert check("The dose is five milligrams.", src)["uncited"] == ["The dose is five milligrams."]


def test_only_the_wording_may_differ_between_similar_questions():
    q = key_words("What is the maximum daily dose for adults?")
    assert q == key_words("Tell me the maximum daily dose for adults, please")
    for other in ("What is the maximum daily dose for children?", "What is the minimum daily dose for adults?",
                  "What is the maximum daily dose for adults over 65?", "What is not the maximum daily dose for adults?"):
        assert q != key_words(other)


def test_overview(full):
    o = full("GET", "/overview", "v").json()
    assert o["status"] == {"approved": 1} and o["approved_by_rule"] == 1 and o["events"][0]["type"] == "document.approved"
