import io
import os
import re
import threading
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor

import pdfplumber
import pypdfium2 as pdfium

from . import ocr
from .layout import GAP, Row, Word, attach_tables, build_elements, close_lead, rows_from_words
from .model import Element, Line, ParsedDocument, ParseError, words
from .tables import Cell, join_lines, open_tables, settle

PDFIUM_LOCK = threading.Lock()      # PDFium is not thread-safe
BOLD = re.compile(r"bold|black|heavy|semibold|demi", re.I)
PICTURE_FONT = re.compile(r"symbol|wingdings|webdings|dingbats", re.I)
MIN_IMAGE_PT = 24                   # ignore rules, icons and spacer images
OCR_SCALE = 200 / 72
# The old Symbol font stores these signs under Latin letters.
SYMBOL = str.maketrans({"£": "≤", "³": "≥", "´": "×", "¹": "≠", "»": "≈", "¥": "∞", "-": "−",
                        "a": "α", "b": "β", "g": "γ", "d": "δ", "D": "Δ", "m": "µ", "l": "λ",
                        "s": "σ", "S": "Σ", "p": "π", "W": "Ω", "·": "•", "Ò": "®", "Ó": "©", "Ô": "™",
                        "®": "→", "¬": "←", "¯": "↓", "¢": "′", "²": "″", "¤": "/", "Ö": "√", "º": "≡",
                        "k": "κ", "q": "θ", "t": "τ", "c": "χ", "e": "ε", "h": "η", "r": "ρ", "w": "ω"})
PRIVATE = {"\uf8e8": "®", "\uf8e9": "©", "\uf8ea": "™"}
BOXES = {"ü": "✓", "û": "✗", "¨": "☐", "q": "☐", "o": "☐", "þ": "☑", "ý": "☒", "x": "☒"}
UNREADABLE = "\ufffd"
LOOSE = set("•▪◦‣●○■□☐☑☒✓✗–—-|")      # signs that stand on their own
LONG = 40                           # pages; longer files are read in parallel


def render_page(data: bytes, number: int, scale: float):
    """Render a one-based page as a PIL image."""
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(data)
        try:
            if not 1 <= number <= len(doc):
                raise IndexError(number)
            return doc[number - 1].render(scale=scale).to_pil().convert("RGB")
        finally:
            doc.close()


def _inside(w, box):
    x, y = (w.x0 + w.x1) / 2, (w.top + w.bottom) / 2
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _clean(cell):
    return re.sub(r"\s+", " ", cell or "").strip()


def _glue(found):
    """Join parts of one word that differ in size or font, such as C and max."""
    out, ends = [], defaultdict(list)
    for x in sorted(found, key=lambda x: x.x0):
        left = None
        for at in range(int(x.x0) - 2, int(x.x0) + 3):
            for y in ends[at]:
                size = max(x.size, y.size)
                if y.size < 0.85 * x.size and y.top + y.bottom < x.top + x.bottom:
                    continue        # a footnote mark in front of its text
                if x.font == y.font and x.size == y.size:
                    continue        # there is a space between them
                near = 0.12 if abs(x.size - y.size) > 0.1 * size else 0.05
                if (-0.2 * size < x.x0 - y.x1 < near * size and y.text not in LOOSE
                        and (x.text in "–—-" or x.text not in LOOSE)
                        and min(x.bottom, y.bottom) - max(x.top, y.top)
                        > 0.3 * min(x.bottom - x.top, y.bottom - y.top)):
                    left = y
        if left is None:
            out.append(x)
            ends[int(x.x1)].append(x)
            continue
        ends[int(left.x1)].remove(left)
        raised = (x.size < 0.85 * left.size and left.text[-1].isdigit() and x.text[0].isdigit()
                  and x.top + x.bottom < left.top + left.bottom)
        left.text += ("^" if raised else "") + x.text       # 10³ must not become 103
        if x.size > left.size:
            left.size, left.bold, left.top, left.bottom = x.size, x.bold, x.top, x.bottom
        left.x1, left.font = max(left.x1, x.x1), "joined"
        ends[int(left.x1)].append(left)
    return sorted(out, key=lambda x: (round(x.top), x.x0))


def _joined(edges):
    """Rules are often drawn in pieces, one per cell."""
    out = []
    for e in sorted(edges, key=lambda e: (round(e["top"]), e["x0"])):
        if out and abs(out[-1]["top"] - e["top"]) < 1.5 and e["x0"] <= out[-1]["x1"] + 3:
            out[-1]["x1"] = max(out[-1]["x1"], e["x1"])
        else:
            out.append({k: e[k] for k in ("x0", "x1", "top")})
    return out


def _cell(box, inside, w, h):
    lines = [(r.top, " ".join(x.text for x in r.words)) for r in rows_from_words(inside, 0, w, h)]
    size = sum(len(x.text) for x in inside)
    return Cell(join_lines(t for _, t in lines), box, lines,
                sum(len(x.text) for x in inside if x.bold) > 0.6 * size,
                min((x.conf for x in inside), default=1.0))


def _ruled_table(table, found, number, w, h):
    """Fill the cells of a drawn table with whole words."""
    boxes = [r.cells for r in table.rows]
    content = defaultdict(list)
    for x in found:
        if _inside(x, table.bbox):
            mine = [c for r in boxes for c in r if c and _inside(x, c)]
            if mine:
                content[min(mine, key=lambda c: (c[2] - c[0]) * (c[3] - c[1]))].append(x)
    grid = [[c and _cell(c, content.get(c, []), w, h) for c in r] for r in boxes]
    return _table_elements(settle(grid), number, w, h)


def _shading(page, found):
    """Colour behind words is drawn as boxes too. Unlike table cells, those boxes
    fit the words exactly or cover just the space between two words."""
    fitting, gaps = set(), []
    for r in page.rects:
        box = (r["x0"], r["top"], r["x1"], r["bottom"])
        wide, high = box[2] - box[0], box[3] - box[1]
        if r.get("stroke") or not r.get("fill") or not 5 < high < 40:
            continue
        ws = [x for x in found if box[0] - 1 <= x.x0 and x.x1 <= box[2] + 1
              and box[1] < (x.top + x.bottom) / 2 < box[3]]
        if ws and high < 1.6 * ws[0].size and max(x.x1 for x in ws) - min(x.x0 for x in ws) > 0.93 * wide:
            fitting.add(box)
        elif not ws and 1.5 < wide < 5:     # thinner boxes are the borders of a table
            gaps.append(box)
    ends = {(round(b[2]), round(b[1])) for b in fitting}
    return fitting | {b for b in gaps if (round(b[0]), round(b[1])) in ends}


def _table_elements(tables, page, w, h, scanned=False):
    out = []
    for t in tables:
        if max(map(len, t.rows)) < 2:
            continue                # a plain box around text is not a table
        box = (t.area[0] / w, t.area[1] / h, t.area[2] / w, t.area[3] / h)
        shown = [[t.caption], *t.rows, t.notes] if t.caption or t.notes else t.rows
        lines = [Line("  |  ".join(c for c in r if c), page, box) for r in shown if any(r)]
        for line in lines:
            line.conf = min(c for r in t.conf for c in r) if scanned else 1.0
        places = [[c and [page, c[0] / w, c[1] / h, c[2] / w, c[3] / h] for c in r] for r in t.boxes]
        out.append((t.area, Element("table", rows=t.rows, lines=lines, cell_boxes=places, caption=t.caption,
                                    notes=t.notes, headed=t.headed, cell_conf=t.conf if scanned else None)))
    return out


def _png(image):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def _glyph(char):
    """Give symbol-font characters their meaning; mark unknown ones."""
    text, name = char["text"], char["fontname"].rsplit("+", 1)[-1]
    if text in PRIVATE:
        return PRIVATE[text]
    pictures = PICTURE_FONT.search(name)
    if text.startswith("(cid:"):    # the file does not say which letter this is
        if "symbolmt" in name.lower():      # but the glyphs of this font have a fixed order
            glyph = int(text[5:-1])
            return chr(glyph + (29 if glyph <= 97 else 63)).translate(SYMBOL) if 3 <= glyph <= 191 else UNREADABLE
        return "•" if pictures else UNREADABLE
    if len(text) == 1 and "\uf020" <= text <= "\uf0ff":
        text = chr(ord(text) - 0xF000)
        pictures = pictures or text == "·"
    if not pictures:
        return text
    if "symbol" in name.lower():
        return text.translate(SYMBOL)
    return BOXES.get(text, "•") if text.strip() else text


def _turn_box(box, turn):
    """Map a box from a turned page back to the page as it is shown."""
    x0, y0, x1, y1 = box
    if turn == 90:
        return y0, 1 - x1, y1, 1 - x0
    if turn == 270:
        return 1 - y1, x0, 1 - y0, x1
    return box


def _sideways(page, data, number, turn):
    """Read a page whose text runs up or down as if it had been turned upright."""
    with PDFIUM_LOCK:
        source = pdfium.PdfDocument(data)
        single = pdfium.PdfDocument.new()
        try:
            single.import_pages(source, [number - 1])
            single[0].set_rotation((single[0].get_rotation() + turn) % 360)
            buf = io.BytesIO()
            single.save(buf)
        finally:
            single.close()
            source.close()
    flat = buf.getvalue()
    with pdfplumber.open(io.BytesIO(flat)) as pdf:
        items, found = _digital_page(pdf.pages[0], flat, number, shown=1, turned=True)
    for item in items:
        if isinstance(item, Row):
            item.turn = turn
            continue
        for line in item.lines:
            line.box = line.box and _turn_box(line.box, turn)
        for row in item.cell_boxes or []:
            row[:] = [c and [c[0], *_turn_box(c[1:], turn)] for c in row]
    return items, found


def _side_text(chars, number, w, h):
    """Text that runs up or down beside upright text, such as axis labels."""
    out = []
    for up in (True, False):
        # Blanks are needed to keep the words of a line apart.
        part = [c for c in chars if (c["matrix"][1] > 0) == up]
        if not part:
            continue
        for ln in pdfplumber.utils.extract_words(
                part, keep_blank_chars=True, line_dir_rotated="ltr" if up else "rtl",
                char_dir_rotated="btt" if up else "ttb"):
            text = _clean(ln["text"])
            if text:
                out.append(Element("text", text, lines=[Line(text, number, (
                    ln["x0"] / w, ln["top"] / h, ln["x1"] / w, ln["bottom"] / h))]))
    return out


def _columns(found, blocks, w, h):
    """Find areas set in two columns. Returns (top, bottom, gutter) tuples.

    A gutter is a vertical strip that no word or table crosses, with full lines
    of running text on both sides. Table-like areas do not qualify.
    """
    def search(top, bottom, depth):
        inside = [x for x in found if top <= x.top and x.bottom <= bottom]
        if len(inside) < 60 or bottom - top < 0.12 * h or depth > 3:
            return []
        solid = [(x.x0, x.top, x.x1, x.bottom) for x in inside]
        solid += [b for b in blocks if b[1] < bottom and b[3] > top]
        best = None
        for gutter in range(int(0.3 * w), int(0.7 * w), 3):
            cross = sorted((b[1], b[3]) for b in solid if b[0] < gutter + 3 and b[2] > gutter - 3)
            at = top
            for a, b in [*cross, (bottom, bottom)]:
                if a - at > 0.1 * h and (best is None or a - at > best[0] + 2):
                    best = (a - at, at, a, gutter)
                at = max(at, b)
        if not best:
            return []
        _, a, b, gutter = best
        here = [x for x in inside if x.top >= a - 1 and x.bottom <= b + 1]
        sides = ([x for x in here if x.x1 <= gutter], [x for x in here if x.x0 >= gutter])
        good = True
        for side in sides:
            rows = rows_from_words(side, 0, w, h)
            sizes = sorted(len(r.text) for r in rows)
            good = good and len(rows) >= 8 and sizes[len(sizes) // 2] >= 18 and (
                sum(GAP not in close_lead(r.text) for r in rows) >= 0.75 * len(rows)
                # Labels beside their values are a form, not columns of text.
                and sum(r.text.endswith(":") for r in rows) < 0.25 * len(rows))
        if not good:
            return []
        return [*search(top, a, depth + 1), (a - 1, b + 1, gutter), *search(b, bottom, depth + 1)]
    return search(0, h, 0)


def _arrange(blocks, found, number, w, h):
    """Put blocks (box, element) and free words into reading order."""
    bands = _columns(found, [b for b, _ in blocks], w, h)

    def place(x0, top, x1, bottom):
        middle = (top + bottom) / 2
        for a, b, gutter in bands:
            if a <= middle <= b and (x1 <= gutter + 3 or x0 >= gutter - 3):
                return a, int(x0 >= gutter - 3)
        return None
    groups = defaultdict(list)
    for x in found:
        groups[place(x.x0, x.top, x.x1, x.bottom)].append(x)
    items = []
    for where, part in groups.items():
        for row in rows_from_words(part, number, w, h):
            items.append(((*where, row.top) if where else (row.top, 0, 0), row))
    for box, element in blocks:
        where = place(*box)
        items.append(((*where, box[1]) if where else (box[1], 0, 0), element))
    items.sort(key=lambda t: t[0])
    return [i for _, i in items]


def _digital_page(page, data, number, shown=None, turned=False):
    w, h = float(page.width), float(page.height)
    for c in page.chars:
        c["text"] = _glyph(c)
    side = [c for c in page.chars if not c["upright"]]
    if any(c["text"].strip() for c in side):
        visible = sum(bool(c["text"].strip()) for c in page.chars)
        if not turned and len(side) > 0.6 * visible and len(side) > 40:
            up = sum(c["matrix"][1] > 0 for c in side) * 2 > len(side)
            return _sideways(page, data, number, 90 if up else 270)
        page = page.filter(lambda o: o["object_type"] != "char" or o["upright"])
    found = [Word(x["text"], x["x0"], x["top"], x["x1"], x["bottom"],
                  x["size"], bool(BOLD.search(x["fontname"])), font=x["fontname"])
             for x in page.extract_words(
                 extra_attrs=["fontname", "size"], x_tolerance_ratio=0.2)]
    found = _glue(found)
    source = Counter(t for x in found for t in words(x.text))
    blocks, taken = [], []
    shading = _shading(page, found)
    drawn = page.filter(lambda o: o["object_type"] != "rect" or (
        o["x0"], o["top"], o["x1"], o["bottom"]) not in shading) if len(shading) > 2 else page
    for table in drawn.find_tables():
        if any(_overlap(table.bbox, b) for b, _ in taken):
            continue
        made = _ruled_table(table, found, number, w, h)
        if made:
            blocks += made
            taken.append((table.bbox, [c for r in table.rows for c in r.cells if c]))
    rules = [(e["x0"], e["x1"], e["top"]) for e in _joined(drawn.horizontal_edges)]
    for table in open_tables(rules, found, w, [b for b, _ in taken]):
        blocks += _table_elements([table], number, w, h)
        taken.append((table.area, [table.area]))
    # Words between the cells of a table stay in the text, so nothing is lost.
    free = [x for x in found if not any(
        _inside(x, box) and any(_inside(x, c) for c in cells) for box, cells in taken)]
    pictures = [i for i in page.images
                if i["x1"] - i["x0"] >= MIN_IMAGE_PT
                and i["bottom"] - i["top"] >= MIN_IMAGE_PT]
    if pictures:
        shot = render_page(data, shown or number, 2)
        for i in pictures:
            box = (max(i["x0"], 0), max(i["top"], 0),
                   min(i["x1"], w), min(i["bottom"], h))
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            crop = shot.crop(tuple(int(v * 2) for v in box))
            blocks.append((box, Element(
                "image", image=_png(crop), lines=[Line("", number, (
                    box[0] / w, box[1] / h, box[2] / w, box[3] / h))])))
    beside = _side_text(side, number, w, h) if side else []
    for el in beside:
        source.update(words(el.text))
    return _arrange(blocks, free, number, w, h) + beside, source


def _overlap(a, b):
    return (min(a[2], b[2]) > max(a[0], b[0]) + 1
            and min(a[3], b[3]) > max(a[1], b[1]) + 1)


def _scanned_page(data, number):
    image = render_page(data, number, OCR_SCALE)
    w, h = (v / OCR_SCALE for v in image.size)
    found, tables = ocr.read_page(image, OCR_SCALE)
    source = Counter(t for x in found for t in words(x.text))
    blocks = []
    for rows, _, conf, places in tables:
        grid = [[p and Cell(t, p, conf=c) for t, p, c in zip(*r)] for r in zip(rows, places, conf)]
        blocks += _table_elements(settle(grid), number, w, h, scanned=True)
    free = [x for x in found if not any(_inside(x, b) for _, b, _, _ in tables)]
    return _arrange(blocks, free, number, w, h), source


def _signature(item):
    text = item.text if isinstance(item, Row) else item.text or " ".join(
        c for r in item.rows or [] for c in r)      # empty for images
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", text)).strip().lower()


def _at_edge(item):
    if isinstance(item, Row):
        return item.bottom / item.height < 0.17 or item.top / item.height > 0.88
    x0, top, x1, bottom = item.lines[0].box
    return bottom < 0.17 or top > 0.88 or (
        item.kind == "text" and (x1 < 0.12 or x0 > 0.88))     # along the side


def _split_furniture(pages):
    """Move text that repeats at the same place at the edge of pages out of the body."""
    def height(item):
        top = item.top / item.height if isinstance(item, Row) else item.lines[0].box[1]
        return round(top * 100)
    seen = defaultdict(set)
    for number, items in pages.items():
        for item in items:
            if _at_edge(item) and _signature(item):
                for near in (-1, 0, 1):
                    seen[_signature(item), height(item) + near].add(number)
    # Left and right pages, and chapters, can have headers of their own.
    count = len(pages)
    need = max(2, round(0.6 * count)) if count < 10 else max(5, round(0.2 * count))
    repeated = {s for s, p in seen.items() if len(p) >= need}
    furniture, body = [], []
    for items in pages.values():
        for item in items:
            if _at_edge(item) and (_signature(item), height(item)) in repeated:
                furniture += [item.line()] if isinstance(item, Row) else item.lines
            else:
                body.append(item)
    return furniture, body


def _read_pages(data, numbers):
    """Read some pages. Runs in a helper process for long files."""
    out = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for number in numbers:
            page = pdf.pages[number - 1]
            size = [float(page.width), float(page.height)]
            chars = len(page.chars)
            area = sum((i["x1"] - i["x0"]) * (i["bottom"] - i["top"])
                       for i in page.images)
            if chars < 20 and area > 0.4 * size[0] * size[1]:
                if ocr.available():
                    out.append((number, size, "ocr", *_scanned_page(data, number)))
                else:
                    out.append((number, size, "unread", [], Counter()))
            else:
                out.append((number, size, "", *_digital_page(page, data, number)))
            page.close()
    return out


def _workers():
    return int(os.getenv("CHUNKTRAIL_WORKERS") or min(4, max(1, (os.cpu_count() or 2) // 2)))


def parse_pdf(data: bytes, max_pages: int = 0) -> ParsedDocument:
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            count = len(pdf.pages)
    except Exception as exc:
        raise ParseError("This PDF is damaged or password-protected.") from exc
    if max_pages and count > max_pages:
        raise ParseError(f"This PDF has {count} pages; the limit is {max_pages}.")
    numbers, team = range(1, count + 1), _workers()
    if count >= LONG and team > 1:
        # Small parts, so one slow stretch does not hold up the rest.
        step = max(10, count // (team * 4) + 1)
        parts = [numbers[i:i + step] for i in range(0, count, step)]
        with ProcessPoolExecutor(min(team, len(parts))) as pool:
            done = [r for part in pool.map(_read_pages, [data] * len(parts), parts) for r in part]
    else:
        done = _read_pages(data, numbers)
    pages, source, warnings = {}, Counter(), []
    page_sizes, ocr_pages, unread = [], [], []
    for number, size, how, items, found in done:
        page_sizes.append(size)
        pages[number] = items
        source += found
        if how:
            (ocr_pages if how == "ocr" else unread).append(number)
    if unread:
        warnings.append(
            f"{len(unread)} scanned page(s) were not read because the OCR "
            "add-on is not installed.")
    if ocr_pages:
        warnings.append(
            f"{len(ocr_pages)} scanned page(s) were read with OCR. Check values "
            "against the page image.")
    pictures = sum(isinstance(i, Element) and i.kind == "image"
                   for items in pages.values() for i in items)
    if pictures:
        warnings.append(f"{pictures} image(s) were kept as pictures. Text inside them is not read.")
    strange = sum((i.text or " ".join(c for r in i.rows or [] for c in r)
                   if isinstance(i, Element) else i.text).count(UNREADABLE)
                  for items in pages.values() for i in items)
    if strange:
        warnings.append(f"{strange} character(s) are marked {UNREADABLE} because the file does not "
                        "say which letter they are.")
    furniture, body = _split_furniture(pages)
    sizes = Counter()
    for item in body:
        if isinstance(item, Row):
            sizes[item.size] += len(item.text)
    size = sizes.most_common(1)[0][0] if sizes else 10
    elements = attach_tables(build_elements(body, size))
    return ParsedDocument(elements, furniture, count, source, page_sizes,
                          warnings, ocr_pages, unread)
