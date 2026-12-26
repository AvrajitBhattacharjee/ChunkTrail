import io
import re
import zipfile
from collections import Counter

import docx
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from .layout import attach_tables
from .model import Element, Line, ParsedDocument, ParseError, words

MAX_UNZIPPED = 300 * 1024 * 1024
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
TEXTBOX = qn("w:txbxContent")
HEADING = re.compile(r"^heading (\d)$", re.I)


def _text(node, inside_box=False):
    """Visible text of a node: keeps insertions, drops deletions and fields."""
    out = []

    def walk(el):
        if el.tag in (FALLBACK, qn("w:del"), qn("w:moveFrom"), qn("w:pPr"),
                      qn("w:rPr")):
            return
        if el.tag == TEXTBOX and el is not node:
            return
        if el.tag == qn("w:t"):
            out.append(el.text or "")
        elif el.tag == qn("w:tab"):
            out.append("   ")
        elif el.tag in (qn("w:br"), qn("w:cr")):
            out.append("\n")
        elif el.tag == qn("w:noBreakHyphen"):
            out.append("-")
        for child in el:
            walk(child)
        if el.tag == qn("w:p") and el is not node:
            out.append("\n")

    walk(node)
    return "".join(out).strip()


def _level(paragraph):
    style = paragraph.style
    while style is not None:
        match = HEADING.match(style.name or "")
        if match:
            return int(match.group(1))
        style = style.base_style
    outline = paragraph._p.find(f"{qn('w:pPr')}/{qn('w:outlineLvl')}")
    if outline is not None:
        value = int(outline.get(qn("w:val"), "9"))
        return value + 1 if value < 9 else 0
    return 0


def _is_list(paragraph):
    if paragraph._p.find(f"{qn('w:pPr')}/{qn('w:numPr')}") is not None:
        return True
    return (paragraph.style.name or "").lower().startswith("list ")


def _table_rows(table):
    # Merged cells repeat their value so that every row reads on its own.
    return [[re.sub(r"\s*\n\s*", " ", _text(c._tc)) for c in row.cells]
            for row in table.rows]


class _Reader:
    def __init__(self, document):
        self.doc = document
        self.elements = []
        self.block = 0

    def add(self, kind, text="", **kw):
        self.block += 1
        self.elements.append(Element(
            kind, text, lines=[Line(t) for t in text.split("\n")], **kw))

    def images(self, node, part):
        for blip in node.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed"))
            target = part.related_parts.get(rid) if rid else None
            if target is not None:
                ext = str(target.partname).rsplit(".", 1)[-1].lower()
                self.add("image", image=target.blob,
                         image_ext=re.sub(r"\W", "", ext) or "bin")

    def boxes(self, node):
        for box in node.iter(TEXTBOX):
            if any(a.tag == FALLBACK for a in box.iterancestors()):
                continue
            text = _text(box)
            if text:
                self.add("text", text)

    def body(self, container):
        for child in container:
            if child.tag == qn("w:p"):
                self.paragraph(Paragraph(child, self.doc._body))
            elif child.tag == qn("w:tbl"):
                rows = _table_rows(Table(child, self.doc._body))
                if any(any(r) for r in rows):
                    self.add("table", rows=rows)
                    self.elements[-1].lines = [
                        Line("  |  ".join(dict.fromkeys(c for c in r if c)))
                        for r in rows]
                self.images(child, self.doc.part)
            elif child.tag == qn("w:sdt"):
                content = child.find(qn("w:sdtContent"))
                if content is not None:
                    self.body(content)

    def paragraph(self, p):
        text = _text(p._p)
        if text:
            level = _level(p)
            name = (p.style.name or "").lower()
            if name == "title" and not any(e.kind == "title" for e in self.elements):
                self.add("title", text)
            elif level:
                self.add("heading", text.replace("\n", " "), level=min(level, 6))
            else:
                self.add("list" if _is_list(p) else "text", text)
        self.boxes(p._p)
        self.images(p._p, self.doc.part)


def _notes(document):
    out = []
    for rel in document.part.rels.values():
        if rel.reltype.endswith(("/footnotes", "/endnotes")):
            from lxml import etree
            root = etree.fromstring(rel.target_part.blob, etree.XMLParser(
                resolve_entities=False, no_network=True))
            for note in root:
                if note.get(qn("w:type")) is None and _text(note):
                    out.append(_text(note))
    return out


def _source_words(xml_nodes):
    found = Counter()
    for node in xml_nodes:
        for p in node.iter(qn("w:p")):
            skip = {FALLBACK, qn("w:del"), qn("w:moveFrom")}
            text = ""
            for t in p.iter(qn("w:t"), qn("w:tab"), qn("w:br")):
                owner = next((a for a in t.iterancestors() if a.tag == qn("w:p")), None)
                if owner is not p or any(a.tag in skip for a in t.iterancestors()):
                    continue
                text += (t.text or "") if t.tag == qn("w:t") else " "
            found.update(words(text))
    return found


def parse_docx(data: bytes) -> ParsedDocument:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                raise ParseError("This Word file is too large when unpacked.")
        document = docx.Document(io.BytesIO(data))
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError("This Word file is damaged or password-protected.") from exc
    reader = _Reader(document)
    reader.body(document.element.body)
    furniture, nodes, seen = [], [document.element.body], set()
    for section in document.sections:
        for part in (section.header, section.footer, section.first_page_header,
                     section.first_page_footer):
            if part.is_linked_to_previous or part._element in seen:
                continue
            seen.add(part._element)
            nodes.append(part._element)
            for line in _text(part._element).split("\n"):
                if line.strip():
                    furniture.append(Line(line.strip()))
    notes = _notes(document)
    for note in notes:
        reader.add("text", note)
    source = _source_words(nodes)
    for note in notes:
        source.update(words(note))
    return ParsedDocument(attach_tables(reader.elements), furniture, 0, source, [])
