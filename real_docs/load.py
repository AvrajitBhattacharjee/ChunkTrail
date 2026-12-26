"""Send the real files to a running ChunkTrail, wait, and keep the packages it returns.

    python real_docs/load.py [--fetch] [http://localhost:8095] [part of a file name ...]

The key comes from CHUNKTRAIL_KEY (default: the demo reviewer). --fetch only gets the
packages again, without reading the files again. Afterwards
python real_docs/accuracy.py --score measures exactly what the running service returned.
"""

import json
import os
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent


def main(args):
    base = next((a for a in args if a.startswith("http")), "http://localhost:8095")
    fetch, names = "--fetch" in args, [a for a in args if not a.startswith(("http", "--"))]
    client = httpx.Client(base_url=base + "/api/v1", timeout=300,
                          headers={"X-API-Key": os.getenv("CHUNKTRAIL_KEY", "demo-reviewer")})
    files = sorted((p for p in (HERE / "files").glob("*.pdf") if not names or any(n in p.name for n in names)),
                   key=lambda p: p.stat().st_size)
    waiting = {}
    for path in files:
        while True:
            sent = client.post("/documents", files={"file": (path.name, path.read_bytes())},
                               data={"external_id": path.stem})
            if sent.status_code != 429:
                break
            time.sleep(int(sent.headers.get("Retry-After") or 5))
        sent.raise_for_status()
        doc = sent.json()["documents"][0]
        waiting[path.stem] = doc["id"]
        if not fetch and doc["already_known"] and doc["status"] not in ("queued", "processing"):
            if doc["status"] == "approved":     # read it again with the present rules
                client.post(f"/documents/{doc['id']}/reopen", json={"reason": "Read again with newer rules"}).raise_for_status()
            client.post(f"/documents/{doc['id']}/rerun", json={}).raise_for_status()
    print(len(waiting), "files sent", flush=True)
    (HERE / "packages").mkdir(exist_ok=True)
    runs = HERE / "packages.json"
    log = json.loads(runs.read_text("utf-8")) if runs.exists() else {}
    start = time.perf_counter()
    while waiting:
        for name, doc_id in list(waiting.items()):
            doc = client.get(f"/documents/{doc_id}").json()
            if doc["status"] in ("queued", "processing"):
                continue
            time.sleep(0.5)                     # approval by rule follows right after
            doc = client.get(f"/documents/{doc_id}").json()
            del waiting[name]
            if doc["status"] != "failed":
                data = client.get(f"/documents/{doc_id}/package", params={"include_source": "false"})
                data.raise_for_status()
                (HERE / "packages" / f"{name}.zip").write_bytes(data.content)
            log[name] = {"file": name, "id": doc_id, "status": doc["status"], "type": doc["doc_type"],
                         "why": [doc["error"]] if doc["status"] == "failed" else
                         [f"{c['label']}: {c['message']}" for c in doc["checks"]
                          if c["status"] != "pass" and c["severity"] == "error"]}
            runs.write_text(json.dumps(log, indent=1, ensure_ascii=False), "utf-8")
            print(round(time.perf_counter() - start), "s", name, doc["status"], doc["doc_type"], flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main(sys.argv[1:])
