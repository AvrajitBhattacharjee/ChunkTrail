"""Run the pipeline on real documents and compare it with independent references.

    python real_docs/evaluate.py [part of a file name ...]

Nobody has labelled these documents by hand, so the references are:
  words     text read by a different PDF engine (PDFium)
  headings  the bookmarks stored in the PDF by its author
"""

import json
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("CHUNKTRAIL_OCR_THREADS", "2")
os.environ.setdefault("CHUNKTRAIL_WORKERS", "1")   # files already run side by side
sys.path.insert(0, str(HERE.parent))

import pypdfium2 as pdfium  # noqa: E402

from chunktrail import parsing  # noqa: E402
from chunktrail.config import load_doctypes  # noqa: E402
from chunktrail.pipeline.chunk import build_chunks, coverage  # noqa: E402
from chunktrail.pipeline.classify import classify  # noqa: E402
from chunktrail.pipeline.extract import extract  # noqa: E402


# What each file is, by the start of its name. Written down before the files were read.
EXPECTED = {
    "assessment": "assessment_report", "orphan": "assessment_report", "withdrawal": "assessment_report",
    "review": "assessment_report", "quality": "assessment_report", "certificate": "reference_certificate",
    "consent": "informed_consent", "guideline": "guideline", "gmp": "guideline", "inspection": "inspection_report",
    "label": "prescribing_information", "leaflet": "product_information", "referral": "product_information",
    "smpc": "product_information", "protocol": "clinical_protocol", "sap": "statistical_analysis_plan",
    "safety": "safety_data_sheet", "concept": "general", "guide": "general", "slides": "general",
    "procedure": "general",
}


def key(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def evaluate(path):
    config, data, start = load_doctypes(), path.read_bytes(), time.perf_counter()
    kind = path.suffix[1:]
    try:
        parsed = parsing.parse(data, kind)
    except Exception as exc:
        return {"file": path.name, "error": f"{type(exc).__name__}: {exc}"}
    title, chunks = build_chunks(parsed, config)
    share, _ = coverage(parsed, title, chunks)
    doc_type, _, scores = classify(parsed, title, config)
    fields, extra = extract(parsed, doc_type, config)
    seconds = time.perf_counter() - start
    out = {"file": path.name, "pages": parsed.page_count, "seconds": round(seconds, 1), "type": doc_type, "expected": EXPECTED.get(path.name.split("_")[0]),
           "score": scores[0]["score"], "title": title, "chunks": len(chunks), "kept": share,
           "tables": sum(c["kind"] == "table" for c in chunks), "images": sum(c["kind"] == "image" for c in chunks),
           "headings": sum(e.kind == "heading" for e in parsed.elements), "ocr": len(parsed.ocr_pages),
           "fields": {f["name"]: f["value"] or f["raw"] for f in fields}, "extra": len(extra)}
    if kind == "pdf":
        doc = pdfium.PdfDocument(data)
        reference, spaced, ours = Counter(), Counter(), Counter()
        for page in doc:
            # Join letters only; engines differ in where they put spaces.
            text = page.get_textpage().get_text_bounded()
            reference.update(key(text))
            spaced.update(re.findall(r"[^\W\d_]{2,}", text.lower()))
        got = Counter()
        for c in chunks:
            if c["kind"] != "image":
                got.update(key(" ".join(" ".join(r) for r in c["rows"]) + c["caption"] + " ".join(c["notes"])
                               if c["rows"] else c["text"]))
        for e in parsed.elements:
            if e.kind in ("heading", "title"):
                got.update(key(e.text))
            got.update(key(" ".join(e.repeated_header)))
        for line in parsed.furniture:
            got.update(key(line.text))
        for t in [title, *(f.text for f in parsed.furniture), *(e.text for e in parsed.elements),
                  *(" ".join([e.caption, *e.notes, *e.repeated_header, *(" ".join(r) for r in e.rows)])
                    for e in parsed.elements if e.rows)]:
            ours.update(re.findall(r"[^\W\d_]{2,}", t.lower()))
        # Words joined or cut by mistake show up here; the letter count cannot see them.
        out["words_vs_pdfium"] = round(1 - sum((spaced - ours).values()) / max(sum(spaced.values()), 1), 4)
        total = sum(reference.values())
        out["letters_vs_pdfium"] = round(1 - sum((reference - got).values()) / total, 4) if total else None
        marks = []
        for b in doc.get_toc():
            dest = b.get_dest() if hasattr(b, "get_dest") else None
            text = b.get_title() if hasattr(b, "get_title") else b.title
            page = dest.get_index() if dest else getattr(b, "page_index", None)
            if len(key(text)) > 3 and page is not None:
                marks.append((key(text), page + 1, text.strip()))
        heads = [(key(e.text), e.pages[0]) for e in parsed.elements if e.kind in ("heading", "title") and e.pages]
        if len(marks) >= 5:
            def same(a, b):
                strip = lambda s: re.sub(r"^\d+", "", s)
                return a == b or (len(strip(a)) > 3 and strip(a) == strip(b)) or (
                    min(len(a), len(b)) > 14 and (a.startswith(b) or b.startswith(a)))
            missed = [t for k, p, t in marks if not any(same(k, h) and abs(p - q) <= 1 for h, q in heads)]
            out["bookmarks"] = len(marks)
            out["bookmarks_found"] = round(1 - len(missed) / len(marks), 3)
            out["missed"] = missed[:12]
    return out


def main(only):
    files = sorted(p for p in (HERE / "files").iterdir() if p.suffix in (".pdf", ".docx")
                   and (not only or any(o in p.name for o in only)))
    files.sort(key=lambda p: -p.stat().st_size)
    with ProcessPoolExecutor(int(os.getenv("EVAL_JOBS") or max(2, (os.cpu_count() or 2) // 2))) as pool:
        rows = []
        for job in as_completed([pool.submit(evaluate, f) for f in files]):
            r = job.result()
            rows.append(r)
            if not only:            # keep what is done, in case the run is stopped
                (HERE / "results.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), "utf-8")
            print(r["file"], r.get("pages"), "pages", r.get("seconds"), "s", r.get("error", ""), file=sys.stderr, flush=True)
    rows.sort(key=lambda r: r["file"])
    print(f"{'File':30}{'Pages':>6}{'Sec':>6}{'Kept':>8}{'Letters':>8}{'Words':>8}{'Marks':>7}{'Found':>7}{'Heads':>7}{'Tables':>7}{'Images':>7}{'OCR':>5}  Type")
    for r in rows:
        if "error" in r:
            print(f"{r['file']:30}ERROR {r['error']}")
            continue
        pct = lambda v: "-" if v is None else f"{v:.1%}"
        print(f"{r['file']:30}{r['pages']:>6}{r['seconds']:>6}{pct(r['kept']):>8}{pct(r.get('letters_vs_pdfium')):>8}{pct(r.get('words_vs_pdfium')):>8}"
              f"{r.get('bookmarks', '-'):>7}{pct(r.get('bookmarks_found')):>7}{r['headings']:>7}{r['tables']:>7}{r['images']:>7}{r['ocr']:>5}  {r['type']}{'' if r['type'] == r['expected'] else '  (expected ' + str(r['expected']) + ')'}")
    good = [r for r in rows if "error" not in r]
    marks = sum(r.get("bookmarks", 0) for r in good)
    print(f"\n{len(good)} of {len(rows)} files read, {sum(r['pages'] for r in good):,} pages; "
          f"type right {sum(r['type'] == r['expected'] for r in good)}/{len(good)}; "
          f"lowest share of words kept {min(r['kept'] for r in good):.2%}; bookmarks found "
          f"{sum(r['bookmarks'] * r['bookmarks_found'] for r in good if 'bookmarks' in r) / max(marks, 1):.1%} of {marks}")
    if not only:
        (HERE / "results.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), "utf-8")
    return rows


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for r in main(sys.argv[1:]):
        if r.get("missed"):
            print("\n", r["file"], "title:", r["title"][:80], "\n   missed:", r["missed"][:6])
