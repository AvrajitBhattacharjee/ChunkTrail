"""Check the table cells of the answer files on their single pages, in about a minute.

    python real_docs/pages.py [expected.yaml ...]

Faster than accuracy.py and without the API; use it while changing the parser.
"""

import io
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pypdfium2 as pdfium
import yaml

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]


def check(job):
    from accuracy import same, words

    from chunktrail import parsing
    name, page, cells = job
    source, one, out = pdfium.PdfDocument(HERE / "files" / f"{name}.pdf"), pdfium.PdfDocument.new(), io.BytesIO()
    one.import_pages(source, [page - 1])
    one.save(out)
    tables = [e.rows for e in parsing.parse(out.getvalue(), "pdf").elements if e.kind == "table"]
    missed = []
    for row, column, want in cells:
        ok = any(any(words(v) == words(row) for v in r) and same(v) == same(str(want)) and words(column) in words(head)
                 for t in tables for r in t for head, v in zip(t[0], r))
        if not ok:
            missed.append(f"{name} p{page} [{row} / {column}] {want}")
    return len(cells), missed


if __name__ == "__main__":
    for file in sys.argv[1:] or ["expected.yaml"]:
        jobs = {}
        for name, cells in yaml.safe_load((HERE / file).read_text("utf-8"))["tables"].items():
            for page, *cell in cells:
                jobs.setdefault((name, page), []).append(cell)
        with ProcessPoolExecutor(6) as pool:
            found = list(pool.map(check, [(*k, v) for k, v in jobs.items()]))
        missed = [m for _, ms in found for m in ms]
        total = sum(n for n, _ in found)
        print(f"{file}: {total - len(missed)} of {total} cells", *missed, sep="\n   ")
