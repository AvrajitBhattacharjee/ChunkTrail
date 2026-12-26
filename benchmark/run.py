"""Measure extraction accuracy on generated documents with known answers.

    python benchmark/run.py [documents per group]

The documents are synthetic. They vary in layout, labels, date formats, values
and scan quality, but they do not replace a test on your own documents: put
those in a folder with expected values and compare the same way.
"""

import json
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("CHUNKTRAIL_OCR_THREADS", "1")    # one per process
sys.path[:0] = [str(ROOT), str(ROOT / "samples")]

import make_samples as make  # noqa: E402

from chunktrail import parsing  # noqa: E402
from chunktrail.config import load_doctypes  # noqa: E402
from chunktrail.parsing import ocr  # noqa: E402
from chunktrail.pipeline.chunk import build_chunks, coverage  # noqa: E402
from chunktrail.pipeline.classify import classify  # noqa: E402
from chunktrail.pipeline.extract import extract  # noqa: E402
from chunktrail.pipeline.limits import check_limit  # noqa: E402

PRODUCTS = ["Examplamine Hydrochloride", "Samplozole Sodium", "Testoprofen Tablets 200 mg",
            "Demovastatin Calcium", "Fictocillin Capsules 500 mg"]
MAKERS = ["Example Pharma Ltd", "Sample Labs GmbH", "Demo Biologics Inc"]
DATES = ["%d %B %Y", "%Y-%m-%d", "%d-%b-%Y", "%B %d, %Y"]
LABELS = {"ProductName": ["Product", "Product Name", "Material"],
          "BatchNumber": ["Batch No", "Lot Number", "Batch Number", "Lot No"],
          "ManufactureDate": ["Manufacture Date", "Date of Manufacture", "Mfg Date"],
          "ExpiryDate": ["Expiry Date", "Retest Date", "Expiration Date"],
          "Manufacturer": ["Manufacturer", "Manufactured By"]}


def case(rng):
    made = date(2026, 1, 1) + timedelta(rng.randrange(330))
    expiry, fmt = made + timedelta(rng.choice([365, 730, 1095])), rng.choice(DATES)
    truth = {"ProductName": rng.choice(PRODUCTS), "Manufacturer": rng.choice(MAKERS),
             "BatchNumber": f"{rng.choice(['LOT-', 'B', 'EX/'])}{rng.randrange(1000, 99999)}{rng.choice(['', 'A', 'C'])}",
             "ManufactureDate": made.isoformat(), "ExpiryDate": expiry.isoformat()}
    printed = {**truth, "ManufactureDate": made.strftime(fmt), "ExpiryDate": expiry.strftime(fmt)}
    order = list(truth)
    rng.shuffle(order)
    meta = [(rng.choice(LABELS[k]), printed[k]) for k in order]

    def num(low, high, digits):
        return round(rng.uniform(low, high), digits)

    rows, verdicts = [["Identification (IR)", "Complies with reference", "Complies"]], [True]
    for name, spec, value, unit, good in (
            ("Assay (HPLC)", "98.0 % - 102.0 %", num(97, 103, 1), " %", lambda v: 98 <= v <= 102),
            ("Water content", "NMT 0.5 %", num(0.1, 0.8, 1), " %", lambda v: v <= 0.5),
            ("pH", "5.0 to 7.0", num(4.5, 7.5, 1), "", lambda v: 5 <= v <= 7),
            ("Dissolution (30 min)", "NLT 80 %", num(72, 99, 0), " %", lambda v: v >= 80),
            ("Average weight", "250 ± 10 mg", num(235, 265, 1), " mg", lambda v: 240 <= v <= 260),
            ("Single impurity", "≤ 0.10 %", num(0.02, 0.15, 2), " %", lambda v: v <= 0.10)):
        shown = f"{int(value)}" if name.startswith("Diss") else str(value)
        if rng.random() < 0.85:
            rows.append([name, spec, shown + unit])
            verdicts.append(good(value))
    return truth, meta, rows, verdicts


def word_coa(meta, rows):
    d = make.docx.Document()
    d.add_heading("Certificate of Analysis", 0)
    make._table(d, [[f"{a}:", b] for a, b in meta])
    d.add_heading("Analytical results", 1)
    make._table(d, [["Test", "Specification", "Result"]] + rows)
    return make._docx(d)


def norm(text):
    return " ".join(str(text or "").split()).lower()


def groups():
    yield "PDF, tables with lines", "pdf", lambda r, m, t: make.coa(m, t, True, True, False)
    yield "PDF, tables without lines", "pdf", lambda r, m, t: make.coa(m, t, False, True, False)
    yield "Word", "docx", lambda r, m, t: word_coa(m, t)
    if ocr.available():
        yield "Scan, tables with lines", "pdf", lambda r, m, t: make.scan(
            make.coa(m, t, True, True, False), r.uniform(-0.5, 0.5), r.randint(4, 14), r.randrange(999),
            r.choice([150, 200]))
        yield "Scan, tables without lines", "pdf", lambda r, m, t: make.scan(
            make.coa(m, t, False, True, False), r.uniform(-0.5, 0.5), r.randint(4, 14), r.randrange(999),
            r.choice([150, 200]))


def measure(job):
    """Score one share of a group. Every document has its own fixed seed."""
    index, numbers = job
    group, kind, build = list(groups())[index]
    config, misses = load_doctypes(), []
    tally = {k: [0, 0] for k in ("type", "fields", "cells", "verdicts", "words")}
    wrong_pass, start = 0, time.perf_counter()
    for n in numbers:
        rng = random.Random(f"{index}-{n}")
        truth, meta, rows, verdicts = case(rng)
        parsed = parsing.parse(build(rng, meta, rows), kind)
        title, chunks = build_chunks(parsed, config)
        doc_type = classify(parsed, title, config)[0]
        fields = {f["name"]: f for f in extract(parsed, "coa", config)[0]}

        def score(name, ok, note="", n=n):
            tally[name][0] += bool(ok)
            tally[name][1] += 1
            if not ok:
                misses.append(f"{group} #{n}: {name} {note}")

        score("type", doc_type == "coa", doc_type)
        for k, v in truth.items():
            score("fields", norm(fields[k]["value"]) == norm(v), f"{k}: {v!r} -> {fields[k]['raw']!r}")
        tables = [c["rows"] for c in chunks if c["rows"] and len(c["rows"][0]) == 3]
        got = tables[0][1:] if tables else []
        for i, row in enumerate(rows):
            for j, cell in enumerate(row):
                value = got[i][j] if i < len(got) and j < len(got[i]) else None
                score("cells", norm(value) == norm(cell), f"{cell!r} -> {value!r}")
            r = check_limit(got[i][1], got[i][2])[0] if i < len(got) else None
            score("verdicts", r == verdicts[i], f"{row} -> {r}")
            wrong_pass += r is True and not verdicts[i]
        share, _ = coverage(parsed, title, chunks)
        tally["words"][0] += share
        tally["words"][1] += 1
    return index, tally, wrong_pass, misses, time.perf_counter() - start


def run(count=20, show=15):
    # Scans take far longer, so they get 60% of the documents.
    names = [g[0] for g in groups()]
    sizes = [round(count * 0.6) if x.startswith("Scan") else count for x in names]
    jobs = [(i, list(range(n, sizes[i], 3))) for i in range(len(names)) for n in range(3)]
    # Leave half of the processor free.
    workers = max(1, min(6, (os.cpu_count() or 2) // 2))
    total = {i: [{}, 0, 0.0] for i in range(len(names))}
    misses = []
    with ProcessPoolExecutor(workers) as pool:
        for i, tally, wrong, missed, seconds in pool.map(measure, jobs[::-1]):
            for k, (a, b) in tally.items():
                old = total[i][0].get(k, (0, 0))
                total[i][0][k] = (old[0] + a, old[1] + b)
            total[i][1] += wrong
            total[i][2] += seconds
            misses += missed
    report = [{"group": names[i], "documents": sizes[i],
               **{k: round(a / b, 4) for k, (a, b) in t.items()},
               "failures_shown_as_pass": wrong, "seconds_per_document": round(sec / sizes[i], 2)}
              for i, (t, wrong, sec) in total.items()]
    print(f"{'Group':30}{'Type':>8}{'Fields':>9}{'Cells':>9}{'Verdicts':>10}{'Words kept':>12}{'Missed fails':>14}{'Sec/doc':>9}")
    for r in report:
        print(f"{r['group']:30}{r['type']:>8.1%}{r['fields']:>9.1%}{r['cells']:>9.1%}{r['verdicts']:>10.1%}"
              f"{r['words']:>12.1%}{r['failures_shown_as_pass']:>14}{r['seconds_per_document']:>9}")
    print(f"\n{len(misses)} misses" + (":" if misses else ""))
    for m in misses[:show]:
        print(" ", m)
    (Path(__file__).parent / "results.json").write_text(json.dumps(report, indent=2), "utf-8")
    return report


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
