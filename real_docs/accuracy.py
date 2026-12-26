"""Measure what a calling application gets, against answers read by eye.

    python real_docs/accuracy.py [--score] [--heldout | --final] [part of a file name ...]

Every file goes through the API. Its ZIP package is kept in real_docs/packages
and loaded with examples/rag.py. Fields and table cells are read from the XML;
questions are asked against the retrieval store holding all packages.
--score uses the packages that are there. --heldout scores the second set of answers
(expected_heldout.yaml), --final the third (expected_final.yaml).
With names given, only those files are processed again; all are scored.
"""

import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
PACKAGES = HERE / "packages"
os.environ.setdefault("CHUNKTRAIL_OCR_THREADS", "2")
os.environ.setdefault("CHUNKTRAIL_WORKERS", "1")   # files already run side by side
sys.path.insert(0, str(HERE.parent))


def process(path):
    from fastapi.testclient import TestClient

    from chunktrail.config import Settings
    from chunktrail.main import create_app
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        app = create_app(Settings(data_dir=Path(folder), keys="m:admin:k", requests_per_minute=100000))
        with TestClient(app, headers={"X-API-Key": "k"}) as client:
            sent = client.post("/api/v1/documents", files={"file": (path.name, path.read_bytes())},
                               data={"external_id": path.stem})
            sent.raise_for_status()
            url = f"/api/v1/documents/{sent.json()['documents'][0]['id']}"
            while (doc := client.get(url).json())["status"] in ("queued", "processing"):
                time.sleep(0.2)
            time.sleep(0.5)                     # approval by rule follows right after
            doc = client.get(url).json()
            if doc["status"] == "failed":
                return {"file": path.stem, "status": "failed", "why": [doc["error"]]}
            data = client.get(url + "/package?include_source=false").content
    PACKAGES.mkdir(exist_ok=True)
    (PACKAGES / f"{path.stem}.zip").write_bytes(data)
    return {"file": path.stem, "status": doc["status"], "type": doc["doc_type"], "seconds": round(time.perf_counter() - start, 1),
            "why": [f"{c['label']}: {c['message']}" for c in doc["checks"]
                    if c["status"] != "pass" and c["severity"] == "error"]}


def same(text):
    """Compare without case, spaces and typographic variants."""
    text = (text or "").lower().replace("–", "-").replace("−", "-").replace("×", "x")
    return re.sub(r"[\s\u00ad]", "", text).rstrip(".")


def words(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def main(only):
    answers = "_final" if "--final" in only else "_heldout" if "--heldout" in only else ""
    score = "--score" in only
    only = [o for o in only if not o.startswith("--")]
    key = yaml.safe_load((HERE / f"expected{answers}.yaml").read_text("utf-8"))
    runs = HERE / "packages.json"
    log = json.loads(runs.read_text("utf-8")) if runs.exists() else {}
    files = [p for p in (HERE / "files").glob("*.pdf")
             if (any(o in p.name for o in only) if only else not (PACKAGES / f"{p.stem}.zip").exists())]
    files = [] if score else sorted(files, key=lambda p: -p.stat().st_size)
    with ProcessPoolExecutor(int(os.getenv("EVAL_JOBS") or 6)) as pool:
        for job in as_completed([pool.submit(process, f) for f in files]):
            r = job.result()
            log[r["file"]] = r
            runs.write_text(json.dumps(log, indent=1, ensure_ascii=False), "utf-8")
            print(r["file"], r["status"], r.get("seconds"), "s", file=sys.stderr, flush=True)
    xml = {}
    for p in PACKAGES.glob("*.zip"):
        with zipfile.ZipFile(p) as z:
            xml[p.stem] = ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith("_extracted.xml"))))

    def report(name, rows):
        good = sum(ok for ok, _ in rows)
        print(f"\n{name}: {good} of {len(rows)} right ({good / max(len(rows), 1):.1%})")
        for ok, text in rows:
            if not ok:
                print("   miss ", text)

    rows, wrong = [], 0
    for name, fields in key["fields"].items():
        if name not in xml:
            continue
        got = {f.get("name"): f.findtext("Value") for f in xml[name].find("ExtractedFields")}
        for field, want in fields.items():
            options = want if isinstance(want, list) else [want]
            ok = same(got.get(field)) in [same(o) for o in options]
            wrong += not ok and got.get(field) is not None
            rows.append((ok, f"{name}.{field}: wanted {options[0]!r}, got {got.get(field)!r}"))
    if rows:
        report("Fields", rows)
        print(f"   {wrong} of the misses are wrong values; the rest were left empty")

    rows = []
    for name, cells in key["tables"].items():
        if name not in xml:
            continue
        for page, label, column, value in cells:
            ok, near = False, None
            for t in xml[name].iter("Table"):
                heads = {c.get("name"): c.get("label") for c in t.iter("Column")}
                pages = {t.get("page")} | {c.get("page") for c in t.iter("Cell")}
                if str(page) not in pages:
                    continue
                for r in t.iter("Row"):
                    line = [(heads.get(c.get("column")) or "", c.text or "") for c in r.iter("Cell")]
                    if any(words(v) == words(label) for _, v in line):
                        near = line
                        ok = ok or any(same(v) == same(value) and words(column) in words(h) for h, v in line)
            rows.append((ok, f"{name} p{page} [{label} / {column}]: wanted {value!r}, row {near}"))
    report("Table cells", rows)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ["RAG_STORE"] = folder
        for n in ("AZURE_OPENAI_EMBEDDING_MODEL", "AZURE_OPENAI_MODEL"):
            os.environ.pop(n, None)
        spec = importlib.util.spec_from_file_location("rag", HERE.parent / "examples" / "rag.py")
        rag = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rag)
        db, out = rag.store(), sys.stdout
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
        for p in sorted(PACKAGES.glob("*.zip")):
            rag.ingest(db, p.read_bytes())
        sys.stdout = out
        total = db.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
        rows, first = [], 0
        for question, name, words_wanted in key["questions"]:
            if name not in xml:
                continue
            found = rag.find(db, question, 5)
            right = [p["file"] == f"{name}.pdf" and words(words_wanted) in words(p["text"]) for p in found]
            first += bool(right and right[0])
            rows.append((any(right), f"{question} ({name}), got " + "; ".join(
                f"{p['file']} p{p['page']} {p['kind']}" for p in found)))
        report(f"Questions answered by the best 5 of {total:,} passages", rows)
        print(f"   {first} of {len(rows)} already by the first passage")
        db.close()
    done = [log[n] for n in sorted(log)]
    print(f"\nApproved without a person: {sum(d['status'] == 'approved' for d in done)} of {len(done)}")
    for d in done:
        if d["status"] != "approved":
            print(f"   {d['file']}: {d['status']}: " + " | ".join(w[:150] for w in d["why"]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
