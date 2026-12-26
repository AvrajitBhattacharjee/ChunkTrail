"""Layout rules shared by digital PDFs and scanned pages.

Input is a list of positioned words. Output is lines, borderless tables,
headings, lists and paragraphs.
"""

import re
from collections import Counter
from dataclasses import dataclass, field

from .model import Element, Line, words as split_words

NUMBERED = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,4})\.?\s+\S")
BULLET = re.compile(r"^(?:[•▪◦‣●○■☐☑☒✓\-–—−*]\s+|o\s+(?=[A-Z])|\(?[a-zA-Z]\)\s+|\(?\d{1,2}[)]\s+)")
CAPTION = re.compile(r"^(?:table|figure|fig\.)\s+[A-Z]?\d+", re.I)
CELL_NOTE = re.compile(r"^(?:[*†‡§]|\([a-z*]\)|(?:notes?|sources?|abbreviations?)\b)", re.I)
NUMBER = re.compile(r"^[<>≤≥=~±]?\s*[-−–]?\d[\d.,%()\[\]\s±/;:–−<>*-]*$")
NOTE = re.compile(r"^(?:[*†‡§]|\(\*\)|notes?\s*:|\d\)\s)", re.I)
LEADER = re.compile(r"\s*(?:\.\s?|…\s?|·\s?|_){4,}\s*([\divxlc]{0,6})\s*$", re.I)
LEAD = re.compile(r"^((?:\d{1,2}(?:\.\d{1,2}){0,4}\.?|[A-Z]\.|[•▪◦‣●○■\-–—−*]))\s{3,}")
RULE = re.compile(r"^[-–—_=*\s]{4,}|[-–—_=*\s]{4,}$")     # dashes drawn around a heading
LETTERED = re.compile(r"^(?:[A-Z]|[IVX]{1,5})\.\s")
LABELLED = re.compile(r"^[A-Za-z][^:]{0,48}:\s+\S")
GAP = "   "                         # marks a wide horizontal gap in a line


def is_number(text):
    return bool(NUMBER.match(text))


@dataclass
class Word:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    size: float
    bold: bool = False
    conf: float = 1.0
    font: str = ""


@dataclass
class Row:
    """A visual line of text."""
    words: list
    page: int
    width: float
    height: float
    segments: list = field(default_factory=list)
    turn: int = 0                   # the page was turned to read this row

    def __post_init__(self):
        self.words.sort(key=lambda w: w.x0)
        self.x0 = self.words[0].x0
        self.x1 = max(w.x1 for w in self.words)
        self.top = min(w.top for w in self.words)
        self.bottom = max(w.bottom for w in self.words)
        self.size = Counter()
        for w in self.words:
            self.size[round(w.size * 2) / 2] += len(w.text)
        self.size = self.size.most_common(1)[0][0]
        letters = sum(len(w.text) for w in self.words)
        self.bold = sum(len(w.text) for w in self.words if w.bold) >= 0.9 * letters
        seg = [self.words[0]]
        for prev, cur in zip(self.words, self.words[1:]):
            gap = cur.x0 - prev.x1
            # "12.9 ± 0.8" is one value, even when its parts are set in columns.
            if gap > 1.25 * self.size and not (
                    "±" in (prev.text, cur.text) and gap < 4 * self.size):
                self.segments.append(seg)
                seg = []
            seg.append(cur)
        self.segments.append(seg)

    @property
    def text(self):
        return GAP.join(" ".join(w.text for w in s) for s in self.segments)

    def line(self):
        return Line(self.text, self.page, self.place(self.x0, self.top, self.x1, self.bottom),
                    min(w.conf for w in self.words),
                    () if self.turn else tuple(s[0].x0 / self.width for s in self.segments),
                    next((b.x0 / self.width for a, b in zip(self.words, self.words[1:])
                          if a.text.endswith(":")), None))

    def place(self, x0, top, x1, bottom):
        """The position as fractions of the page as it is shown."""
        a, b, c, d = x0 / self.width, top / self.height, x1 / self.width, bottom / self.height
        if self.turn == 90:
            return b, 1 - c, d, 1 - a
        if self.turn == 270:
            return 1 - d, a, 1 - b, c
        return a, b, c, d

    @property
    def scanned(self):
        return any(w.conf < 1 for w in self.words)


def rows_from_words(words, page, width, height):
    rows, current, mid = [], [], None
    for w in sorted(words, key=lambda w: ((w.top + w.bottom) / 2, w.x0)):
        centre = (w.top + w.bottom) / 2
        if current and abs(centre - mid) > 0.5 * min(w.size, current[-1].size):
            rows.append(Row(current, page, width, height))
            current = []
        if not current:
            mid = centre
        current.append(w)
    if current:
        rows.append(Row(current, page, width, height))
    return rows


def _seg_text(seg):
    return " ".join(w.text for w in seg)


def _seg_box(seg, row):
    return [row.page, *row.place(seg[0].x0, min(w.top for w in seg),
                                 max(w.x1 for w in seg), max(w.bottom for w in seg))]


def _fit(row, cols):
    """Give each part of a row its own column. Returns None when two parts share one."""
    out = [None] * len(cols)
    for seg in row.segments:
        x0, x1 = seg[0].x0, max(w.x1 for w in seg)
        best = min(range(len(cols)), key=lambda i: min(
            abs(x0 - cols[i][0]), abs((x0 + x1) / 2 - (cols[i][0] + cols[i][1]) / 2)))
        if out[best]:
            return None
        out[best] = seg
    return out


def _is_data(row):
    """A row name followed by at least two numbers."""
    texts = [_seg_text(s) for s in row.segments]
    return len(texts) >= 3 and not is_number(texts[0]) and all(map(is_number, texts[1:]))


def _heading_block(rows, start):
    """Find centred headings above rows of numbers. Returns the first data row or None."""
    head, wide = rows[start], False
    for i in range(start, min(start + 7, len(rows))):
        row = rows[i]
        if (not isinstance(row, Row) or row.page != head.page
                or i > start and row.top - rows[i - 1].bottom > 2.5 * head.size):
            return None
        if _is_data(row):
            if not (i > start and wide):
                return None
            # Once every column has its heading, a further full row that looks like
            # the data belongs to the data, even when it holds only words.
            full = [j for j in range(start, i) if len(rows[j].segments) >= len(row.segments)]
            if len(full) > 1 and not (rows[full[1]].bold and not row.bold):
                return full[0] + 1
            return i
        if (CAPTION.match(row.text) or ":" in row.text or row.text.endswith(".") or any(
                s[-1].x1 - s[0].x0 > 0.4 * row.width for s in row.segments)):
            return None
        wide = wide or len(row.segments) >= 2
        if i == start and not wide:
            return None
    return None


def _borderless_table(rows, start):
    """Rows of three or more aligned columns form a table. Returns (end, cells)."""
    head = rows[start]
    data = _heading_block(rows, start)
    if data is None and (len(head.segments) < 3 or any(":" in _seg_text(s) for s in head.segments)):
        return start, None
    base = rows[data] if data is not None else head
    cols = [(s[0].x0, max(w.x1 for w in s)) for s in base.segments]
    empty = [""] * len(cols)
    out, boxes, end = [], [], start
    if data is not None:            # stacked headings: join them per column
        names, places = [[] for _ in cols], [None] * len(cols)
        for row in rows[start:data]:
            for seg in row.segments:
                x0, x1 = seg[0].x0, max(w.x1 for w in seg)
                under = [i for i, c in enumerate(cols) if min(x1, c[1]) - max(x0, c[0]) > 0]
                if not under:
                    under = [min(range(len(cols)), key=lambda i: abs(
                        (x0 + x1) / 2 - (cols[i][0] + cols[i][1]) / 2))]
                for i in under:
                    names[i].append(_seg_text(seg))
                    places[i] = _seg_box(seg, row)
        out, boxes, end = [[" ".join(n) for n in names]], [places], data
    elif _is_data(head):            # numbers from the first row on: no headings
        out, boxes = [empty], [[None] * len(cols)]
    first = end
    while end < len(rows) and isinstance(rows[end], Row):
        row = rows[end]
        if row.page != head.page or end > first and row.top - rows[end - 1].bottom > 2.2 * head.size:
            break
        if len(row.segments) < 2:
            # A short line at the left, followed by more data, opens a section.
            after = rows[end + 1] if end + 1 < len(rows) else None
            if not (end > first and isinstance(after, Row) and after.page == row.page and _is_data(after)
                    and _is_data(rows[end - 1]) and abs(row.x0 - cols[0][0]) < 2 * row.size
                    and row.x1 < cols[1][0] and not CAPTION.match(row.text)
                    and after.top - row.bottom < 1.2 * row.size):
                break
            out.append([row.text, *empty[1:]])
            boxes.append([_seg_box(row.segments[0], row), *[None] * (len(cols) - 1)])
            end += 1
            continue
        fit = _fit(row, cols)
        if not fit or not fit[0] or (end > first and re.fullmatch(r"\([a-z*]\)", _seg_text(fit[0]))):
            break
        out.append([_seg_text(s) if s else "" for s in fit])
        boxes.append([s and _seg_box(s, row) for s in fit])
        end += 1
    enough = 2 if data is not None else 3
    return (end, (out, boxes)) if len(out) >= enough and end > first else (start, None)


def _key(text):
    return "".join(split_words(text))


def close_lead(text):
    """Close the wide gap that often follows a number or a bullet."""
    return LEAD.sub(r"\1 ", text)


def _contents(rows):
    """Read the printed table of contents: {page: rows on it}, {heading keys}."""
    pages, keys, before = {}, set(), None
    for r in rows:
        if isinstance(r, Row):
            pages.setdefault(r.page, []).append(r)
    pages = {p: rs for p, rs in pages.items()
             if sum(bool(LEADER.search(r.text)) for r in rs) >= max(4, 0.35 * len(rs))}
    for rs in pages.values():
        before = None
        for r in rs:
            text = LEADER.sub("", r.text)
            if text != r.text:
                keys.add(_key(text))
                if before:          # an entry that runs over two lines
                    keys.add(_key(before + " " + text))
                before = None
            else:
                before = text
    return pages, {k for k in keys if len(k) > 5}


def _block(rows, i):
    """Rows that belong to one heading: same size and weight, close together."""
    first, out = rows[i], [rows[i]]
    for r in rows[i + 1:i + 6]:
        last = out[-1]
        if (not isinstance(r, Row) or r.page != first.page or r.bold != first.bold
                or abs(r.size - first.size) > 0.6 or not -2 <= r.top - last.bottom < 0.7 * first.size
                or GAP in close_lead(r.text) or NUMBERED.match(close_lead(r.text))
                or LABELLED.match(r.text) and not CAPTION.match(first.text)
                or BULLET.match(close_lead(r.text)) or re.match(r"[A-Z]\.\s", close_lead(r.text))):
            break
        out.append(r)
    return out


def _heading_level(text, row, body, count, known):
    if len(text) > 240 or GAP in text or not re.search(r"[^\W\d_]{2}", text):
        return 0
    # Sizes measured from a scan are rough, and bold is not known.
    bigger = row.size >= body * (1.35 if row.scanned else 1.12)
    num = NUMBERED.match(text)
    level = min(num.group(1).rstrip(".").count(".") + 1, 6) if num else 0
    if known and _key(text) in known:
        return level or (1 if bigger else 2)
    short = row.scanned and len(text) < 60 and not text.endswith((".", ";", ","))
    if num and (row.bold or bigger or (short and "." not in num.group(1))):
        return level if count <= 3 else 0
    if (CAPTION.match(text) or text.endswith((".", ",", ";", ":")) or LABELLED.match(text)
            or count > 4 or BULLET.match(text)):
        return 0
    if bigger:
        return 1
    if text[:1].islower():
        return 0                    # the rest of a sentence, not a heading
    return 2 if row.bold and len(text) < 160 and count <= 3 else 0


def build_elements(items, body, first_title=True):
    """items: Row or ready-made Element objects, in reading order."""
    out, i, title_seen = [], 0, not first_title
    rows = items
    biggest = max((r.size for r in rows[:12] if isinstance(r, Row)), default=0)
    contents, known = _contents(rows)
    prev, over, over_letter = None, 0, 0
    while i < len(rows):
        row = rows[i]
        if isinstance(row, Element):
            out.append(row)
            prev, i = None, i + 1
            continue
        listing = row.page in contents
        end, cells = (i, None) if listing else _borderless_table(rows, i)
        if cells:
            out.append(Element("table", rows=cells[0], cell_boxes=cells[1],
                               lines=[r.line() for r in rows[i:end]]))
            prev, i = None, end
            continue
        text, block, whole = close_lead(row.text), [row], close_lead(row.text)
        if not (listing and LEADER.search(row.text)):
            block = _block(rows, i)
            whole = " ".join([text, *(r.text for r in block[1:])])
            if known:               # stop where the printed contents say it ends
                for n in range(len(block), 0, -1):
                    part = " ".join([text, *(r.text for r in block[1:n])])
                    if _key(part) in known:
                        block, whole = block[:n], part
                        break
        level = 0 if listing and LEADER.search(row.text) else _heading_level(
            whole, row, body, len(block), known)
        if listing and level and not (row.size >= body * 1.12 or _key(whole).startswith("tableofcontents")
                                      or _key(whole) == "contents"):
            level = 0
        if (row.scanned and not title_seen and not out and not level
                and row.size >= body * 1.2 and len(text) < 90 and ":" not in text):
            level, block, whole = 1, [row], text    # the large first line of a scanned page
        if (not title_seen and row.size == biggest and GAP not in whole and len(whole) < 240
                and re.search(r"[^\W\d_]{2}", whole) and not whole.endswith((".", ","))
                and row.size >= body * (1.2 if row.scanned else 1.3) and not NUMBERED.match(text)):
            out.append(Element("title", whole, lines=[r.line() for r in block]))
            title_seen, prev, i = True, None, i + len(block)
            continue
        if level:
            if NUMBERED.match(whole) or LETTERED.match(whole) or level == 1:
                if LETTERED.match(whole) and level == 2 and not over_letter:
                    over_letter = min(over + 1, 5) if over else 2
                level = over_letter if LETTERED.match(whole) and level == 2 else level
                over = level
                if not LETTERED.match(whole):
                    over_letter = 0
            elif level == 2 and _key(whole) not in known:
                level = min(over + 1, 6) if over else 2     # below the last numbered heading
            out.append(Element("heading", RULE.sub("", whole).strip() or whole, level,
                               [r.line() for r in block]))
            prev, i = None, i + len(block)
            continue
        if CAPTION.match(text) and len(block) > 1 and not listing:
            out.append(Element("text", whole, lines=[r.line() for r in block]))
            prev, i = None, i + len(block)
            continue
        if listing:                 # one entry per line, without the dots
            entry = LEADER.sub(lambda m: f" … {m.group(1)}".rstrip(" …") if not m.group(1)
                               else f" … {m.group(1)}", text)
            if out and out[-1].kind == "text" and prev is not None and prev.page in contents:
                out[-1].text += "\n" + entry
                out[-1].lines.append(row.line())
            else:
                out.append(Element("text", entry, lines=[row.line()]))
            prev = row
        elif BULLET.match(text) or NUMBERED.match(text):
            out.append(Element("list", text, lines=[row.line()]))
            prev = row
        else:
            joined = False
            if prev is not None and out and out[-1].kind in ("text", "list"):
                same_page = prev.page == row.page
                close = same_page and -2 * row.size < row.top - prev.bottom < 0.75 * row.size
                # A sentence that runs over a page break or a column is one paragraph.
                runs_on = (not close and text[:1].islower()
                           and (not same_page or row.top < prev.top)
                           and not prev.text.rstrip().endswith((".", ":", ";")))
                if ((close or runs_on) and prev.bold == row.bold and prev.page not in contents
                        and GAP not in text and GAP not in prev.text
                        and not CAPTION.match(text) and not text.endswith(":")):
                    glue = "" if out[-1].text.endswith("-") else " "
                    out[-1].text += glue + text
                    out[-1].lines.append(row.line())
                    joined = True
            if not joined:
                out.append(Element("text", text, lines=[row.line()]))
            prev = row
        i += 1
    return out


def _norm(row):
    return [re.sub(r"\s+", " ", c).strip().lower() for c in row]


def _is_note(text, table):
    if NOTE.match(text) or re.match(r"(?:abbreviations?|sources?)\s*:", text, re.I):
        return True
    mark = re.match(r"([a-z])\s+[A-Z(%]", text)
    if mark and any(re.search(r"[^\W\d_]{2}[)]?\s?" + mark.group(1) + r"(?:,[a-z])*$", c)
                    for c in [table.caption, *(c for r in table.rows for c in r)]):
        return True
    mark = re.match(r"\(([a-z])\)\s", text)
    if not mark:
        return False
    if table.notes and table.notes[-1].startswith("("):
        return True
    where = " ".join([table.caption, *(c for r in table.rows for c in r)])
    return bool(re.search(r"\([a-z,\s]*\b" + mark.group(1) + r"\b[a-z,\s]*\)", where))


def attach_tables(elements):
    """Join tables split by a page break and attach captions and footnotes."""
    out = []
    for el in elements:
        last = out[-1] if out else None
        if (el.kind == "table" and last is not None and last.kind == "table"
                and not last.notes and el.pages and last.pages
                and min(el.pages) == max(last.pages) + 1
                and len(el.rows[0]) == len(last.rows[0]) and not el.caption
                and (not (el.headed and last.headed) or _norm(el.rows[0]) == _norm(last.rows[0]))):
            rows = el.rows
            last.notes += el.notes
            if _norm(rows[0]) == _norm(last.rows[0]) or not any(rows[0]):
                last.lines += el.lines
                last.repeated_header += rows[0]
                rows = rows[1:]
            else:
                last.lines += el.lines
            last.rows += rows
            if last.cell_conf and el.cell_conf:
                last.cell_conf += el.cell_conf[len(el.cell_conf) - len(rows):]
            if last.cell_boxes and el.cell_boxes:
                last.cell_boxes += el.cell_boxes[len(el.cell_boxes) - len(rows):]
            continue
        if (el.kind == "table" and last is not None and last.kind == "text"
                and not el.caption and CAPTION.match(last.text) and len(last.text) < 300):
            out.pop()
            el.caption = " ".join(last.text.split())
            el.lines = last.lines + el.lines
        if (el.kind == "table" and last is not None and last.kind == "table" and not el.caption
                and el.pages and last.pages and el.pages[0] == last.pages[-1] and not last.notes):
            el.caption = last.caption       # one printed table in several blocks
        if (el.kind in ("text", "list") and last is not None
                and last.kind == "table" and _is_note(el.text, last)):
            last.notes.append(el.text)
            last.lines += el.lines
            continue
        out.append(el)
    return out
