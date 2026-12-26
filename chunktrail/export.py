"""Write results as JSON, JSON Lines, CSV, XML, DITA or a ZIP package.

Package layout:
  metadata.xml                      batch summary, checksums and audit trail
  DOC_00001/
    DOC_00001_extracted.xml         fields, tables, sections, checks, positions
    DOC_00001_source.pdf            the original file (only when asked for)
    sections/section_0001.xml       one file per text chunk
    assets/table_p2_01.png          tables and figures cut from the page
"""

import csv
import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image

from .parsing.pdf import render_page
from .pipeline.chunk import is_pairs
from .store import now

SCHEMA_VERSION = "1.0"
CONTROL = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _s(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return CONTROL.sub("", str(value))


def _el(parent, tag, text=None, **attrs):
    el = ET.SubElement(parent, tag, {k: _s(v) for k, v in attrs.items() if v is not None})
    if text is not None:
        el.text = _s(text)
    return el


def _xml(root, doctype=""):
    ET.indent(root)
    return (b'<?xml version="1.0" encoding="UTF-8"?>\n' + doctype.encode()
            + ET.tostring(root, encoding="utf-8"))


def _points(box, sizes, page):
    """x0,top,x1,bottom in points from the top left corner of the page."""
    if not box or not page or page > len(sizes):
        return None
    w, h = sizes[page - 1]
    return ",".join(f"{v:.0f}" for v in (box[0] * w, box[1] * h, box[2] * w, box[3] * h))


def column_names(header):
    """Turn printed headings into unique XML-friendly names."""
    out = []
    for i, h in enumerate(header, 1):
        name = "".join(w[:1].upper() + w[1:] for w in re.findall(r"[A-Za-z0-9]+", h)) or f"Column{i}"
        base, n = name, 2
        while name in out:
            name, n = f"{base}{n}", n + 1
        out.append(name)
    return out


def _cell_place(boxes, i, k, sizes):
    at = boxes[i][k] if boxes and i < len(boxes) and k < len(boxes[i]) else None
    return {"page": at[0], "bbox": _points(at[1:], sizes, at[0])} if at else {}


def _location(c, sizes):
    first = c["boxes"][0] if c["boxes"] else None
    return {"page": c["page_start"], "pageEnd": c["page_end"],
            "bbox": _points(first[1:], sizes, first[0]) if first else None}


def _smaller(path):
    """Return (extension, bytes) of a figure for sending. Drawings stay exact; photos
    and shaded charts become JPEG when that saves a lot. The stored file is not changed."""
    data, kind = path.read_bytes(), path.suffix[1:]
    if len(data) < 20_000 or kind.lower() in ("jpg", "jpeg"):
        return kind, data
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (OSError, ValueError):
        return kind, data
    buf = io.BytesIO()
    if image.mode in ("RGB", "L") and image.convert("RGB").getcolors(256):
        image.convert("RGB").quantize(256, dither=Image.Dither.NONE).save(buf, "PNG", optimize=True)
        new = "png"
    elif image.mode in ("RGB", "L"):
        image.save(buf, "JPEG", quality=85, optimize=True)
        new = "jpg"
    else:
        return kind, data
    return (new, buf.getvalue()) if len(buf.getvalue()) < 0.7 * len(data) else (kind, data)


class Exporter:
    def __init__(self, service):
        self.svc = service

    def result(self, doc):
        """The complete result as one JSON object. This is the main caller contract."""
        checks = self.svc.checks(doc["id"])
        sizes = doc["page_sizes"]
        return {
            "schema_version": SCHEMA_VERSION, "document_id": doc["id"],
            "external_id": doc["external_id"], "version": doc["version"], "status": doc["status"],
            "metadata": {
                "filename": doc["filename"], "sha256": doc["sha256"], "title": doc["title"],
                "document_type": doc["doc_type"], "type_confidence": doc["type_conf"],
                "pages": doc["pages"], "text_coverage": doc["parse"].get("coverage"),
                "ocr_pages": doc["parse"].get("ocr_pages", []),
                "warnings": doc["parse"].get("warnings", []), "imported_at": doc["created_at"],
                "decided_by": doc["decided_by"], "decided_at": doc["decided_at"],
                "configuration": doc["config_version"], "caller": doc["meta"]},
            "fields": [{
                "name": f["name"], "type": f["type"], "value": f["value"], "raw": f["raw"],
                "confidence": f["conf"], "page": f["page"],
                "bbox": _points(f["box"], sizes, f["page"]), "problem": f["problem"],
                "corrected_by": f["corrected_by"]} for f in self.svc.fields(doc["id"])],
            "additional_fields": [{
                "label": f["label"], "value": f["value"], "confidence": f["conf"], "page": f["page"],
                "bbox": _points(f["box"], sizes, f["page"])} for f in doc["extra"]],
            "chunks": [{
                "id": c["id"], "stable_id": c["stable_id"], "kind": c["kind"], "path": c["path"],
                "text": c["text"], "caption": c["caption"], "rows": c["rows"], "cell_boxes": [
                    [at and {"page": at[0], "bbox": _points(at[1:], sizes, at[0])} for at in r]
                    for r in c["cell_boxes"]] if c["cell_boxes"] else None, "notes": c["notes"],
                "tags": c["tags"], "confidence": c["conf"], "change": c["change"],
                "duplicate_of": c["dup_of"], "similarity": c["dup_score"],
                **_location(c, sizes)} for c in self.svc.chunks(doc["id"])],
            "checks": [{
                "label": c["label"], "status": c["status"], "severity": c["severity"],
                "message": c["message"], "page": c["page"], "accepted_by": c["accepted_by"],
                "reason": c["reason"]} for c in checks]}

    def json(self, doc):
        return json.dumps(self.result(doc), ensure_ascii=False, indent=2).encode()

    def jsonl(self, doc):
        """One chunk per line, ready for a search or retrieval index."""
        r = self.result(doc)
        lines = []
        for c in r["chunks"]:
            if c["kind"] == "image":
                continue
            context = " > ".join([doc["title"] or doc["filename"], *c["path"]])
            lines.append(json.dumps({
                "id": c["stable_id"], "text": f"{context}\n{c['text']}",
                "metadata": {
                    "document_id": doc["id"], "external_id": doc["external_id"],
                    "version": doc["version"], "status": doc["status"], "filename": doc["filename"],
                    "document_type": doc["doc_type"], "path": c["path"], "kind": c["kind"],
                    "page": c["page"], "tags": c["tags"], "duplicate_of": c["duplicate_of"]}},
                ensure_ascii=False))
        return ("\n".join(lines) + "\n").encode()

    def csv(self, doc):
        buf = io.StringIO()
        out = csv.writer(buf)

        def safe(v):                # stop spreadsheets from running cell text
            v = _s(v)
            risky = v[:1] in "=+-@\t\r" and not re.fullmatch(r"[+-]?[\d.,]+\s*%?", v)
            return "'" + v if v and risky else v

        out.writerow(["section", "name", "value", "confidence", "page", "problem"])
        for f in self.svc.fields(doc["id"]):
            out.writerow(map(safe, ["field", f["name"], f["value"], f["conf"], f["page"], f["problem"]]))
        for f in doc["extra"]:
            out.writerow(map(safe, ["additional", f["label"], f["value"], f["conf"], f["page"], ""]))
        for i, c in enumerate((c for c in self.svc.chunks(doc["id"]) if c["rows"]), 1):
            out.writerow([])
            out.writerow([safe(f"table {i}"), safe(c["caption"] or " > ".join(c["path"]))])
            for row in c["rows"]:
                out.writerow(map(safe, row))
        return ("\ufeff" + buf.getvalue()).encode()

    def xml(self, doc, in_package=False):
        return self._extracted(doc, in_package)[0]

    def _extracted(self, doc, in_package, images=True):
        """Return (xml, files); files are (path, chunk) pairs the XML points to."""
        pictures = in_package and images
        sizes, stamp = doc["page_sizes"], now()
        fields, chunks = self.svc.fields(doc["id"]), self.svc.chunks(doc["id"])
        root = ET.Element("DocumentExport", schemaVersion=SCHEMA_VERSION,
                          documentId=doc["id"], exportTimestamp=stamp)
        meta = _el(root, "DocumentMetadata")
        for tag, value in (
                ("SourceFileName", doc["filename"]), ("SourceSha256", doc["sha256"]),
                ("ExternalId", doc["external_id"]), ("Version", doc["version"]),
                ("Title", doc["title"]), ("DocumentType", doc["doc_type"]),
                ("PageCount", doc["pages"]), ("ValidationStatus", doc["status"].upper()),
                ("TextCoverage", doc["parse"].get("coverage")), ("DecidedBy", doc["decided_by"]),
                ("DecidedAt", doc["decided_at"])):
            if value is not None:
                _el(meta, tag, value)
        for k, v in doc["meta"].items():
            _el(meta, "CallerValue", v, name=k)

        group = _el(root, "ExtractedFields")
        for f in fields:
            node = _el(group, "Field", name=f["name"],
                       dataType={"signature": "boolean", "text": "string"}.get(f["type"], f["type"]),
                       confidence=f"{f['conf']:.3f}", page=f["page"],
                       bbox=_points(f["box"], sizes, f["page"]), problem=f["problem"],
                       correctedBy=f["corrected_by"])
            if f["value"] is not None:
                _el(node, "Value", f["value"])
            elif f["raw"] is not None:
                _el(node, "RawValue", f["raw"])
        group = _el(root, "AdditionalFields")
        for f in doc["extra"]:
            node = _el(group, "Field", label=f["label"], confidence=f"{f['conf']:.3f}",
                       page=f["page"], bbox=_points(f["box"], sizes, f["page"]))
            _el(node, "Value", f["value"])

        files, per_page = [], {}
        tables, sections, figures = (_el(root, "ExtractedTables"), _el(root, "Sections"),
                                     _el(root, "Figures"))
        for c in chunks:
            path, place = " > ".join(c["path"]), _location(c, sizes)
            if c["kind"] == "table":
                page = c["page_start"] or 0
                per_page[page] = per_page.get(page, 0) + 1
                asset = f"assets/table_p{page}_{per_page[page]:02d}.png" if c["boxes"] and pictures else None
                if asset:
                    files.append((asset, c))
                node = _el(tables, "Table", id=f"tbl_{c['seq']:04d}", stableId=c["stable_id"],
                           change=c["change"], duplicateOf=c["dup_of"],
                           name="".join(column_names([c["caption"]])) if c["caption"] else None,
                           caption=c["caption"] or None, path=path or None,
                           assetRef=asset, **place)
                pairs = is_pairs(c["rows"])
                header = ([("Label", "Value")[i % 2] for i in range(len(c["rows"][0]))]
                          if pairs else c["rows"][0])
                names, first = column_names(header), 0 if any(c["rows"][0]) and pairs else 1
                cols = _el(node, "Columns")
                for name, label in zip(names, header):
                    _el(cols, "Column", name=name, label=label)
                conf, at = c["cell_conf"], c["cell_boxes"]
                for i, row in enumerate(c["rows"][first:], first):
                    r = _el(node, "Row", index=i + 1 - first)
                    for k, cell in enumerate(row):
                        value = conf[i][k] if conf and i < len(conf) and k < len(conf[i]) else 1.0
                        _el(r, "Cell", cell, column=names[k] if k < len(names) else f"Column{k + 1}",
                            confidence=f"{value:.3f}", **_cell_place(at, i, k, sizes))
                for note in c["notes"]:
                    _el(node, "Note", note)
            elif c["kind"] == "image":
                asset = None
                if pictures:
                    kind, c["picture"] = _smaller(self.svc.files / doc["id"] / "assets" / c["asset"])
                    asset = f"assets/figure_p{c['page_start'] or 0}_{c['seq']:04d}.{kind}"
                    files.append((asset, c))
                _el(figures, "Figure", id=f"fig_{c['seq']:04d}", stableId=c["stable_id"], path=path or None,
                    assetRef=asset, **place)
            else:
                href = f"sections/section_{c['seq']:04d}.xml"
                files.append((href, c))
                node = _el(sections, "Section", id=f"sec_{c['seq']:04d}", stableId=c["stable_id"],
                           path=path or None, confidence=f"{c['conf']:.3f}", change=c["change"],
                           duplicateOf=c["dup_of"], href=href if in_package else None, **place)
                for tag in c["tags"]:
                    _el(node, "Tag", tag)
                if not in_package:
                    _el(node, "Text", c["text"])
        group = _el(root, "ValidationResults")
        for c in self.svc.checks(doc["id"]):
            _el(group, "Check", c["message"], label=c["label"], status=c["status"],
                severity=c["severity"], page=c["page"], acceptedBy=c["accepted_by"], reason=c["reason"])
        return _xml(root), files

    def dita(self, doc):
        """A DITA composite with one topic per heading."""
        root = ET.Element("dita")
        head = _el(root, "topic", id=doc["id"])
        _el(head, "title", doc["title"] or doc["filename"])
        info = _el(_el(head, "prolog"), "metadata")
        for name, value in (("source", doc["filename"]), ("sha256", doc["sha256"]),
                            ("version", doc["version"]), ("status", doc["status"]),
                            ("type", doc["doc_type"])):
            _el(info, "othermeta", name=name, content=value)
        topics = {(): head}
        chunks = self.svc.chunks(doc["id"])
        # Bodies come before nested topics in DITA, so make them on first use.
        bodies, used = {}, 0
        for c in chunks:
            path = ()
            for heading in c["path"]:
                parent, path = path, (*path, heading)
                if path not in topics:
                    used += 1
                    topics[path] = _el(topics[parent], "topic", id=f"{doc['id']}_t{used:04d}")
                    _el(topics[path], "title", heading)
            if path not in bodies:
                bodies[path] = ET.Element("body")
                topic = topics[path]
                at = next((i for i, x in enumerate(topic) if x.tag == "topic"), len(topic))
                topic.insert(at, bodies[path])
            body = bodies[path]
            if c["kind"] == "table":
                section = _el(body, "section", id=c["id"])
                if c["caption"]:
                    _el(section, "title", c["caption"])
                table = _el(section, "simpletable")
                for i, row in enumerate(c["rows"]):
                    r = _el(table, "strow" if i else "sthead")
                    for cell in row:
                        _el(r, "stentry", cell)
                for note in c["notes"]:
                    _el(section, "p", note)
            elif c["kind"] == "text":
                section = _el(body, "section", id=c["id"])
                for line in c["text"].split("\n"):
                    _el(section, "p", line)
        return _xml(root, '<!DOCTYPE dita PUBLIC "-//OASIS//DTD DITA Composite//EN" "ditabase.dtd">\n')

    def _section_file(self, doc, c):
        root = ET.Element("Section", documentId=doc["id"], id=f"sec_{c['seq']:04d}",
                          stableId=c["stable_id"])
        for heading in c["path"]:
            _el(root, "Heading", heading)
        for line in c["text"].split("\n"):
            _el(root, "Paragraph", line)
        return _xml(root)

    def _crop(self, doc, chunk, pages):
        """Cut the chunk out of the page; parts on several pages are stacked."""
        parts = []
        for page, x0, y0, x1, y1 in chunk["boxes"]:
            if page not in pages:
                pages.clear()       # chunks come in page order; keep one page
                pages[page] = render_page(self.svc.source(doc).read_bytes(), page, 2)
            image = pages[page]
            w, h = image.size
            parts.append(image.crop((max(int(x0 * w) - 8, 0), max(int(y0 * h) - 8, 0),
                                     min(int(x1 * w) + 8, w), min(int(y1 * h) + 8, h))))
        out = Image.new("RGB", (max(p.width for p in parts), sum(p.height for p in parts)), "white")
        y = 0
        for p in parts:
            out.paste(p, (0, y))
            y += p.height
        buf = io.BytesIO()
        # 32 colours are enough for a printed table and make the file far smaller.
        out.quantize(32, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(buf, "PNG", optimize=True)
        return buf.getvalue()

    def package(self, docs, name, include_source=False, include_images=True):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            root = ET.Element("BatchExport", schemaVersion=SCHEMA_VERSION, batchId=name,
                              exportTimestamp=now(), documentCount=str(len(docs)))
            listing, trail = _el(root, "Documents"), ET.Element("AuditTrail")
            for doc in docs:
                node = _el(listing, "Document", id=doc["id"], documentKey=doc["doc_key"], externalId=doc["external_id"],
                           version=doc["version"], sourceFileName=doc["filename"],
                           documentType=doc["doc_type"], status=doc["status"].upper(),
                           extractedRef=f"{doc['id']}/{doc['id']}_extracted.xml")

                def write(path, data, node=node, doc=doc):
                    full = f"{doc['id']}/{path}"
                    z.writestr(full, data)
                    _el(node, "File", path=full, size=len(data),
                        sha256=hashlib.sha256(data).hexdigest())

                main, files = self._extracted(doc, True, include_images)
                write(f"{doc['id']}_extracted.xml", main)
                if include_source:
                    write(f"{doc['id']}_source.{doc['kind']}", self.svc.source(doc).read_bytes())
                pages = {}
                for path, c in files:
                    if c["kind"] == "table":
                        write(path, self._crop(doc, c, pages))
                    elif c["kind"] == "image":
                        write(path, c["picture"])
                    else:
                        write(path, self._section_file(doc, c))
                for a in self.svc.store.all("SELECT * FROM audit WHERE doc_id=? ORDER BY seq", doc["id"]):
                    _el(trail, "Event", json.dumps(a["detail"], ensure_ascii=False), sequence=a["seq"],
                        timestamp=a["at"], actor=a["actor"], action=a["action"], documentId=a["doc_id"],
                        hash=a["hash"])
            root.append(trail)
            z.writestr("metadata.xml", _xml(root))
        return buf.getvalue()
