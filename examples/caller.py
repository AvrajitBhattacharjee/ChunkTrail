"""A complete calling app: submit files and keep a local search index in step.

    python examples/caller.py SOP-142 samples/1_SOP_Vessel_Cleaning.pdf
    python examples/caller.py SOP-142 samples/6_SOP_Vessel_Cleaning.v2.pdf

The index here is a JSON file. Replace write() and delete() with calls to your
own search engine or vector store. Only the standard library is used.
"""

import json
import os
import sys
import time
import urllib.request
import uuid
from pathlib import Path

URL = os.getenv("CHUNKTRAIL_URL", "http://127.0.0.1:8095")
KEY = os.getenv("CHUNKTRAIL_KEY", "demo-reviewer")
STATE = Path(os.getenv("CALLER_STATE", "caller-index.json"))


def call(path, body=None, content_type=None):
    headers = {"X-API-Key": KEY, **({"Content-Type": content_type} if content_type else {})}
    with urllib.request.urlopen(urllib.request.Request(URL + path, body, headers), timeout=60) as r:
        return json.load(r)


def submit(external_id, path):
    mark = uuid.uuid4().hex
    parts = [f'--{mark}\r\nContent-Disposition: form-data; name="external_id"\r\n\r\n{external_id}\r\n'.encode(),
             f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n\r\n'.encode(),
             path.read_bytes(), f"\r\n--{mark}--\r\n".encode()]
    return call("/api/v1/documents", b"".join(parts), f"multipart/form-data; boundary={mark}")["documents"]


def main(external_id, filename):
    state = json.loads(STATE.read_text("utf-8")) if STATE.exists() else {"after": 0, "chunks": {}}
    index = state["chunks"]
    waiting = {d["id"] for d in submit(external_id, Path(filename)) if not d["already_known"]}
    print("submitted", ", ".join(waiting) or "nothing new")
    while True:
        page = call(f"/api/v1/events?after={state['after']}")
        for e in page["events"]:
            if e["type"] == "document.processed":
                # To index reviewed content only, use "document.approved" here and
                # ask for the changes since e["replaces"].
                change = call(f"/api/v1/documents/{e['document_id']}/changes")
                if e["rerun"]:              # same version, read again: refresh all of it
                    chunks = call(f"/api/v1/documents/{e['document_id']}/result")["chunks"]
                else:
                    chunks = change["upsert"]
                for c in chunks:
                    index[c["stable_id"]] = {"text": c["text"], "path": c["path"], "key": e["document_key"]}
                current = set(change["current_ids"])
                gone = [k for k, v in index.items() if v["key"] == e["document_key"] and k not in current]
                for k in gone:
                    del index[k]
                print(f"{e['external_id'] or e['filename']} version {e['version']}: wrote {len(chunks)}, "
                      f"deleted {len(gone)}, left {len(current) - len(chunks)} alone")
            elif e["type"] == "document.withdrawn":
                for k in [k for k, v in index.items() if v["key"] == e["document_key"]]:
                    del index[k]
            elif e["type"] == "document.failed":
                print("failed:", e["error"])
            waiting.discard(e["document_id"])
        state["after"] = page["next"]
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
        if not waiting and not page["events"]:
            break
        time.sleep(0.5)
    print(f"index holds {len(index)} chunks")


if __name__ == "__main__":
    main(*sys.argv[1:3])
