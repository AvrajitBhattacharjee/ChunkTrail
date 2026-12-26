"""Measure search and answers of a running server against questions with known answers.

    python real_docs/retrieval.py [--heldout | --final | --reworded] [--answers] [mode ...]

Modes: word, meaning, both. A question counts as answered when one of the best 5
passages comes from the right file and holds the expected words. --answers also asks
for written answers and looks for the expected words in them.
Uses CHUNKTRAIL_URL and CHUNKTRAIL_KEY.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
URL = os.getenv("CHUNKTRAIL_URL", "http://127.0.0.1:8095")
KEY = os.getenv("CHUNKTRAIL_KEY", "demo-viewer")


def plain(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def post(path, body):
    while True:
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    URL + path, json.dumps(body).encode(),
                    {"X-API-Key": KEY, "Content-Type": "application/json"}), timeout=600) as r:
                return json.load(r)
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise
            time.sleep(10)


def questions(name=""):
    return yaml.safe_load((HERE / f"expected{name}.yaml").read_text("utf-8"))["questions"]


def score(find, asked):
    """find(question) returns passages; the result is (in the best 5, first, misses)."""
    top, first, misses = 0, 0, []
    for question, name, wanted in asked:
        right = [p["filename"] == f"{name}.pdf" and plain(wanted) in plain(p["text"]) for p in find(question)[:5]]
        top += any(right)
        first += bool(right and right[0])
        if not any(right):
            misses.append(question)
    return top, first, misses


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    asked = questions(next((f"_{n}" for n in ("final", "heldout", "reworded") if f"--{n}" in args), ""))
    for mode in [a for a in args if not a.startswith("--")] or ["word", "meaning", "both"]:
        top, first, misses = score(lambda q: post("/api/v1/ai/search", {"question": q, "mode": mode, "limit": 5})["passages"], asked)
        print(f"{mode:8} best 5: {top} of {len(asked)}   first: {first} of {len(asked)}")
        for m in misses:
            print("   miss", m)
    if "--answers" in args:
        good = none = wrong = flagged = 0
        for question, name, wanted in asked:
            r = post("/api/v1/ai/answers", {"question": question, "fresh": True})
            ok = r["found"] and plain(wanted) in plain(re.sub(r"\[[\d, ]+\]", "", r["answer"]))
            good, none = good + ok, none + (not r["found"])
            if r["found"] and not ok:
                wrong += 1
                flagged += not r["checks"]["passed"]
                print(f"   other {question}\n         wanted {wanted}\n         got {r['answer'][:300]!r} checks {r['checks']}")
        print(f"answers: {good} of {len(asked)} hold the expected words, {none} not found, {wrong} other ({flagged} flagged by the checks)")
