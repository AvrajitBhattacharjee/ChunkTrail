"""Show what is read from given pages:  python real_docs/show.py smpc_uptravi:14 label_journavx:5,9"""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pypdfium2 as pdfium  # noqa: E402

from chunktrail import parsing  # noqa: E402

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    tables_only = "-t" in sys.argv
    for arg in (a for a in sys.argv[1:] if a != "-t"):
        name, pages = arg.split(":")
        source = pdfium.PdfDocument(Path(__file__).parent / "files" / f"{name}.pdf")
        part, buf = pdfium.PdfDocument.new(), io.BytesIO()
        part.import_pages(source, [int(p) - 1 for p in pages.split(",")])
        part.save(buf)
        print(f"===== {arg}")
        for e in parsing.parse(buf.getvalue(), "pdf").elements:
            if e.kind == "table":
                print(f"[table] caption={e.caption!r} notes={len(e.notes)}")
                for r in e.rows:
                    print("    ", " | ".join(r))
            elif not tables_only:
                print(f"[{e.kind}{e.level or ''}] {e.text[:150]}")
