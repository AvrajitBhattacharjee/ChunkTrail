"""Find values by the labels printed next to them.

First every label/value pair in the document is collected, from running
headers, text lines and tables. Pairs whose label belongs to a configured field
fill that field. The rest are returned as additional fields.
"""

import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime

from ..parsing.layout import GAP

SPLIT = re.compile(r"\s{3,}|\t+")
PAIR = re.compile(r"^([A-Za-z][^:]{0,48}?)\s*:\s*(.*)$")
MONTHS = "%d %b %Y|%d %B %Y|%b %d %Y|%B %d %Y"


@dataclass
class Pair:
    label: str
    value: str
    page: int | None
    box: tuple | None
    conf: float
    strong: bool                    # weak pairs are used only as a fallback
    where: str
    full: str = ""                  # with the lines the value runs on to
    below: bool = False             # the value stands on the line under its label
    begins: bool = True             # not in the middle of a paragraph
    paragraph: str = ""             # the whole value, when it is running text


def key(label):
    """Compare labels by letters and digits only, so OCR spacing is harmless."""
    return re.sub(r"[^a-z0-9]", "", label.lower().replace("(s)", ""))


def parse_date(text):
    """Return (ISO date, problem). Refuses to guess between day and month.

    A date printed as month and year only gives "2027-03".
    """
    t = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", text.strip())
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t)
    if m:
        try:
            return date(*map(int, m.groups())).isoformat(), None
        except ValueError:
            return None, "is not a real date"
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", t)
    if m:
        a, b, y = map(int, m.groups())
        if a <= 12 and b <= 12 and a != b:
            return None, "could be day/month or month/day"
        d, mth = (a, b) if a > 12 or a == b else (b, a)
        try:
            return date(y, mth, d).isoformat(), None
        except ValueError:
            return None, "is not a real date"
    # "12-Nov-2026", "12Nov2026" (OCR) and "November 12, 2026"
    t = re.sub(r"(?<=\d)(?=[A-Za-z])|(?<=[A-Za-z])(?=\d)", " ", t)
    t = " ".join(re.sub(r"[-/.,]", " ", t).split())
    for fmt in MONTHS.split("|"):
        try:
            return datetime.strptime(t, fmt).date().isoformat(), None
        except ValueError:
            continue
    m = re.fullmatch(r"(\d{1,2}) (\d{4})", t)
    if m and 1 <= int(m.group(1)) <= 12:
        return f"{m.group(2)}-{int(m.group(1)):02d}", None
    for fmt in ("%b %Y", "%B %Y"):
        try:
            return datetime.strptime(t, fmt).strftime("%Y-%m"), None
        except ValueError:
            continue
    return None, "is not a date"


def _runs_on(lines, i, start, edges):
    """The lines below that continue a value which begins at 'start' in line i."""
    out, last = [], lines[i]
    edge = edges.get((last.page, round(start * 50)), 0) or edges.get((last.page, round(start * 50) + 1), 0)
    for line in lines[i + 1:i + 9]:
        if (not line.box or not last.box or line.page != last.page or len(line.starts) != 1
                or abs(line.starts[0] - start) > 0.012 or PAIR.match(line.text)
                or not -0.002 <= line.box[1] - last.box[1] < 2.2 * (last.box[3] - last.box[1])):
            break
        # A line that had room for the next word was ended on purpose.
        per = (line.box[2] - line.box[0]) / max(len(line.text), 1)
        if last.box[2] + per * (len(line.text.split()[0]) + 1) < edge - 0.015:
            break
        out.append(line.text)
        last = line
    return out


def _cut(value, labels):
    """Stop a value where another known label starts on the same line."""
    for label in labels:
        m = re.search(r"\s" + re.escape(label) + r"\s*:", value, re.I)
        if m:
            value = value[:m.start()]
    return value.strip()


def _line_pairs(lines, labels, known, where, prose=()):
    edges = {}                      # the right edge of the text that begins at a place
    for line in lines:
        if line.box and line.starts:
            for at in {line.starts[0], line.starts[-1]}:
                for near in (0, 1):
                    k = (line.page, round(at * 50) + near)
                    edges[k] = max(edges.get(k, 0), line.box[2])

    def whole(i, value, n):
        """The value with the lines it runs on to, when it ends line i."""
        line = lines[i]
        if len(line.starts) <= n or n != len(line.starts) - 1:
            return value
        found = _runs_on(lines, i, line.starts[n], edges)
        if not found and n == 0 and line.value_at:
            found = _runs_on(lines, i, line.value_at, edges)
        return " ".join([value, *found])

    for i, line in enumerate(lines):
        parts = [p for p in SPLIT.split(line.text.strip()) if p]
        used = False
        for n, part in enumerate(parts):
            if used:
                used = False
                continue
            m = PAIR.match(part)
            follow = parts[n + 1] if n + 1 < len(parts) else ""
            if m and m.group(2):
                rest = m.group(2)
                yield Pair(m.group(1), _cut(rest, labels), line.page, line.box,
                           line.conf, True, where, whole(i, _cut(rest, labels), n))
                for label in labels:      # further labels on the same line
                    x = re.search(r"\s(" + re.escape(label) + r")\s*:\s*(.+)$", rest, re.I)
                    if x:
                        yield Pair(x.group(1), _cut(x.group(2), labels), line.page,
                                   line.box, line.conf, True, where)
            elif m or key(part) in known:
                label = m.group(1) if m else part
                if follow and not PAIR.match(follow) and key(follow) not in known:
                    used = True
                    yield Pair(label, follow, line.page, line.box, line.conf,
                               bool(m), where, whole(i, follow, n + 1))
                elif m and len(parts) == 1 and key(label) in known and i + 1 < len(lines):
                    below = lines[i + 1]
                    if below.page == line.page and not PAIR.match(below.text):
                        value = SPLIT.split(below.text)[0]
                        yield Pair(label, value, below.page, below.box, below.conf, True, where,
                                   whole(i + 1, value, 0), True)
            else:
                for label in labels if id(line) not in prose else ():
                    x = re.match(re.escape(label) + r"\s*[.#]*\s+([A-Z0-9].{0,79})$", part, re.I)
                    if x and not (x.group(1).endswith(".") or x.group(1)[0].islower()):
                        yield Pair(label, x.group(1), line.page, line.box, line.conf, False, where)
                        break


def _table_pairs(el, known):
    rows = el.rows
    conf = el.cell_conf or [[1.0] * len(r) for r in rows]
    box, page = (el.lines[-1].box, el.lines[-1].page) if el.lines else (None, None)

    def hit(cell):
        return bool(cell) and (cell.rstrip().endswith(":") or key(cell) in known)

    places = el.cell_boxes or [[None] * len(r) for r in rows]

    def pair(label, value, c, at, strong=True):
        where = (at[0], tuple(at[1:])) if at else (page, box)
        return Pair(label.rstrip(" :"), value, *where, c, strong, "table", value)

    width = max(map(len, rows))
    left = [r[i] for r in rows for i in range(0, len(r) - 1, 2) if r[i]]
    hits = sum(map(hit, left))
    if width in (2, 4, 6) and left and (hits >= 2 and hits >= len(left) / 3
                                        or hits == len(left)):
        for r, cs, at in zip(rows, conf, places):
            for i in range(0, len(r) - 1, 2):
                if r[i] and r[i + 1] and r[i] != r[i + 1]:
                    yield pair(r[i], r[i + 1], cs[i + 1], at[i + 1])
    elif width == 2 or not any(rows[0]):
        form = not any(rows[0])     # no headings: every row is a label and its value
        for r, cs, at in zip(rows, conf, places):
            filled = [i for i, v in enumerate(r) if v]
            if len(filled) == 2 and filled[0] == 0 and (key(r[0]) in known or form and len(r[0]) < 60):
                yield pair(r[0], r[filled[1]], cs[filled[1]], at[filled[1]])
    elif len(rows) == 2 and sum(map(hit, rows[0])) >= 2:
        for label, value, c, at in zip(rows[0], rows[1], conf[1], places[1]):
            if label and value:
                yield pair(label, value, c, at, False)
    for r, cs, at in zip(rows, conf, places):     # "Label: value" inside one cell
        for cell, c, p in zip(r, cs, at):
            m = PAIR.match(cell)
            if m and m.group(2) and key(m.group(1)) in known:
                yield pair(m.group(1), m.group(2), c, p)


def collect(parsed, fields):
    labels = sorted({x for f in fields.values() for x in f["labels"]},
                    key=len, reverse=True)
    known = {key(x) for x in labels}
    pairs = list(_line_pairs(parsed.furniture, labels, known, "header or footer"))
    run, paragraphs, prose = [], {}, set()
    for el in parsed.elements:
        if el.kind == "table":
            pairs += _table_pairs(el, known)
        elif el.kind != "image":
            run += el.lines
            if len(el.lines) > 1:       # sentences can begin with the word of a label
                prose.update(map(id, el.lines))
            m = PAIR.match(el.lines[0].text) if len(el.lines) > 1 else None
            if (m and m.group(2) and key(m.group(1)) in known and GAP not in el.lines[0].text
                    and not any(PAIR.match(x.text) for x in el.lines[1:])):
                paragraphs[id(el.lines[0])] = " ".join([m.group(2), *(x.text for x in el.lines[1:])])
    pairs += _line_pairs(run, labels, known, "text", prose)
    inside, texts = set(), {}       # lines in the middle of running text; whole paragraphs
    for el in parsed.elements:
        found = [PAIR.match(x.text) for x in el.lines]
        pairs_here = sum(map(bool, found))
        if el.kind in ("title", "heading"):
            middle = 0
        elif el.kind in ("text", "list") and len(found) > 1 and (pairs_here < 2 or pairs_here < 0.5 * len(found)):
            middle = 1
            if found[0] and found[0].group(2):
                texts[(el.lines[0].page, el.lines[0].box, found[0].group(2))] = " ".join(
                    [found[0].group(2), *(x.text for x in el.lines[1:])])
        else:
            continue
        for x, m in list(zip(el.lines, found))[middle:]:
            inside.add((x.page, x.box) if x.box else m and m.group(2))
    for p in pairs:
        if p.where == "text":
            p.begins = ((p.page, p.box) if p.box else p.value) not in inside
            p.paragraph = texts.get((p.page, p.box, p.value), "")
    long = {(x.page, x.box): paragraphs[id(x)] for x in run if id(x) in paragraphs and x.box}
    for p in pairs:                 # a value that fills a paragraph
        text = long.get((p.page, p.box), "")
        if p.where == "text" and text.startswith(p.value) and len(text) > len(p.full):
            p.full = text
    return [p for p in pairs if p.value]


def _phrase(parsed, patterns):
    """Look for a value that is only given in a sentence."""
    lines = [x for e in parsed.elements if e.kind not in ("table", "image") for x in e.lines
             if x.page is None or x.page <= 40]
    text, starts = "", []
    for x in lines:
        starts.append(len(text))
        text += x.text + " "
    for pattern in patterns or []:
        m = re.search(pattern, text)
        if m:
            line = lines[bisect_right(starts, m.start(1)) - 1]
            value = " ".join(m.group(1).split())
            return Pair("", value, line.page, line.box, line.conf * 0.95, True, "text", value)
    return None


def _below_heading(parsed, headings):
    """The text that directly follows a heading with one of these names."""
    names = {key(x) for x in headings or []}
    for el, after in zip(parsed.elements, parsed.elements[1:]) if names else ():
        if (el.kind in ("title", "heading") and key(re.sub(r"^[\d.\s]+", "", el.text)) in names
                and after.kind in ("text", "list") and after.lines):
            value, line = " ".join(after.text.split()), after.lines[0]
            if len(value) > 200:
                value = value[:200].rsplit(" ", 1)[0] + "…"
            return Pair("", value, line.page, line.box, line.conf * 0.95, True, "text", value)
    return None


NOT_LABEL = re.compile(r"(?i)(table|figure|fig\.?|annex|appendix|page|note|notes|step|section|chapter|part)\b[\s\d.]*[ivxa-z]?$")


def _useful(p):
    """Unknown labels are reported only when they look like a label, not like a sentence."""
    label = p.label.strip()
    if NOT_LABEL.match(label) or label[-1].isdigit() and p.value[:1].isdigit():     # "Table 2: ...", "2:1"
        return False
    if len(p.value.split()) > 8 and p.value.rstrip()[-1:] not in ".!?)”" and p.where == "text":
        return False                # a sentence that was cut off
    return (p.begins and len(label.split()) <= 7 and re.match(r"[A-Z0-9(]", label) and re.search(r"[A-Za-z]{2}", label)
            and label.count("(") == label.count(")") and not p.value.startswith("//")
            and not re.search(r"\.{5}", p.value) and re.search(r"\w", p.value))


def _signature(pairs, spec, parsed, ink):
    names = {key(x) for x in spec["labels"]}
    for p in pairs:
        if p.strong and not p.below and key(p.label) in names and re.search(r"\w", p.value):
            return "true", p, 0.95
    for el in parsed.elements:
        for line in el.lines if el.kind not in ("table", "image") else []:
            text = key(line.text)
            if any(n in text for n in names):
                p = Pair("", "", line.page, line.box, line.conf, True, "text")
                if ink is None or line.box is None:
                    return "false", p, 0.5
                printed = [x.box for e in parsed.elements for x in e.lines
                           if x.page == line.page and x.box and e.kind != "image"]
                printed += [x.box for x in parsed.furniture if x.page == line.page and x.box]
                marked = ink(line.page, line.box, printed)
                return ("true" if marked else "false"), p, 0.85
    return None, None, 0


def make_field(name, spec, raw, conf, page=None, box=None, where="", conflict=None):
    value, problem, kind = raw, None, spec.get("type", "text")
    if raw is None:
        problem = "was not found"
    elif kind == "date":
        value, problem = parse_date(raw)
    elif kind == "number":
        m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[%\w°/]*\s*", raw)
        value, problem = (m.group(1), None) if m else (None, "is not a number")
    elif kind == "text" and spec.get("pattern") and not re.fullmatch(spec["pattern"], raw):
        problem = "does not have the expected format"
    if raw is not None and problem:
        conf = min(conf, 0.6)
    if conflict:
        conf = min(conf, 0.5)
    return {"name": name, "type": kind, "required": bool(spec.get("required")),
            "raw": raw, "value": value, "problem": problem, "conflict": conflict,
            "conf": round(conf, 3), "page": page, "box": box, "where": where,
            "corrected_by": None, "reason": None}


def extract(parsed, doc_type, config, ink=None):
    fields = (config["types"].get(doc_type) or {}).get("fields") or {}
    pairs = collect(parsed, fields)
    out, claimed = [], set()
    for name, spec in fields.items():
        names = {key(x) for x in spec["labels"]}
        claimed |= names
        if spec.get("type") == "signature":
            raw, p, conf = _signature(pairs, spec, parsed, ink)
            out.append(make_field(name, spec, raw, conf * (p.conf if p else 1),
                                  p and p.page, p and p.box, p.where if p else ""))
            continue
        hits = [p for p in pairs if key(p.label) in names]
        strong = [p for p in hits if p.strong]
        found = None if strong else (_below_heading(parsed, spec.get("headings"))
                                     or _phrase(parsed, spec.get("phrases")))
        hits = strong or ([found] if found else hits)
        plain = spec.get("type", "text") == "text" and not spec.get("pattern")
        for p in hits if plain else ():
            p.value = (p.full or p.value).strip(' "“”').strip()
        if not hits:
            out.append(make_field(name, spec, None, 0))
            continue
        # Prefer a value that has the right form, then reading order.
        best = min(hits, key=lambda p: make_field(name, spec, p.value, 1)["problem"] is not None)
        values = {}
        for p in hits:
            f = make_field(name, spec, p.value, 1)
            values.setdefault(key(str(f["value"] or p.value)), p.value)
        # The same value can stand in a page header and in a table; the table cell is
        # the more exact place to point at.
        best = next((p for p in hits if p.where == "table" and key(p.value) == key(best.value)), best)
        conflict = list(values.values()) if len(values) > 1 else None
        out.append(make_field(name, spec, best.value,
                              best.conf * (0.99 if best.strong else 0.9),
                              best.page, best.box, best.where, conflict))
    extra, seen, varied = [], set(), {}
    for p in pairs:
        if p.where == "header or footer":
            varied.setdefault(key(p.label), set()).add(p.value)
    for p in pairs:
        p.value = p.paragraph if p.paragraph.startswith(p.value) else p.value
        if p.where == "header or footer" and len(varied[key(p.label)]) > 3:
            continue                # it counts pages
        k = key(p.label)
        if k in claimed or (k, p.value) in seen or len(p.value) > 200 or not k or not _useful(p):
            continue
        seen.add((k, p.value))
        extra.append({"label": p.label.strip(), "value": p.value, "page": p.page,
                      "box": p.box, "conf": round(p.conf * 0.9, 3), "where": p.where})
    return out, extra[:100]


__all__ = ["extract", "make_field", "parse_date", "key", "GAP"]
