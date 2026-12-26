"""Work out how a ruled table is built: caption, heading rows, body and notes.

Input is a grid of cells as drawn on the page, where a merged cell stands once
and the places it covers are None. Output tables have exactly one heading row.
It is empty when the table prints no headings, as in a form.
"""

import re
from dataclasses import dataclass, field

from .layout import CAPTION, CELL_NOTE, is_number


VALUE = re.compile(r"[<>≤≥~−–-]?\s?\d|(?:NA|N/A|NE|NR|ND|-|–|—)$")



def join_lines(lines):
    """Join the lines of one cell. A word or range cut at its hyphen is closed again."""
    out = ""
    for line in lines:
        cut = re.search(r"\w-$", out) and re.match(r"[a-z]", line) or re.search(r"\d[-–]$", out) and line[:1].isdigit()
        out += line if cut or not out else " " + line
    return out


@dataclass
class Cell:
    text: str
    box: tuple                      # x0, top, x1, bottom
    lines: list = field(default_factory=list)       # (top, text)
    bold: bool | None = None        # None when the source does not say
    conf: float = 1.0


@dataclass
class Table:
    rows: list
    boxes: list
    conf: list
    area: tuple
    caption: str = ""
    notes: list = field(default_factory=list)
    headed: bool = False            # the heading row is certain


def _filled(row):
    return [c for c in row if c and c.text]


def _columns(grid):
    """Drop columns without text, and join columns that no row keeps apart."""
    width = max(map(len, grid))
    grid = [list(r) + [None] * (width - len(r)) for r in grid]
    i = 0
    while i < len(grid[0]) - 1:
        starts = [min((r[k].box[0] for r in grid if r[k]), default=None) for k in (i, i + 1)]
        same = None not in starts and abs(starts[1] - starts[0]) < 8 and not any(
            r[i] and r[i + 1] and r[i].text and r[i + 1].text for r in grid)
        if same or not any(r[i] and r[i + 1] for r in grid):
            for r in grid:
                a, b = r[i], r[i + 1]
                r[i:i + 2] = [a if a and (a.text or not b) else b]
        else:
            i += 1
    keep = [i for i in range(len(grid[0])) if any(r[i] and r[i].text for r in grid)]
    return [[r[i] for i in keep] for r in grid]


def _join_covered(grid):
    """A row that only continues its first cell belongs to the row above."""
    out = []
    for r in grid:
        if out and r[0] and r[0].text and not any(r[1:]) and any(
                c and c.box[3] >= r[0].box[3] - 2 for c in out[-1][1:]) and out[-1][0]:
            a, b = out[-1][0], r[0]
            out[-1][0] = Cell(f"{a.text} {b.text}", (*a.box[:3], b.box[3]), a.lines + b.lines, a.bold, min(a.conf, b.conf))
        else:
            out.append(r)
    return out


def _split_lines(row):
    """Several values under each other between two rules are rows of their own.

    A new row starts where at least half of the columns, and the row name,
    begin a value at the same height. Other lines continue the row above.
    """
    first, others = row[0], [c for c in row[1:] if c and c.text]
    if not first or len(first.lines) < 2 or len(others) < 2:
        return [row]
    starts = []
    for top, _ in first.lines:
        here = [t for c in others for y, t in c.lines if abs(y - top) <= 3]
        if len(here) >= max(2, 0.5 * len(others)) and all(VALUE.match(t) for t in here):
            starts.append(top)
    if len(starts) < 2:
        return [row]
    if any(y < starts[0] - 3 for c in others for y, _ in c.lines):
        return [row]                # values stand higher than the first name: centred text
    if first.lines[0][0] < starts[0] - 3:
        starts.insert(0, first.lines[0][0])     # a title above the first value
    out = [[None if c is None else Cell("", c.box, [], c.bold, c.conf) for c in row] for _ in starts]
    for i, c in enumerate(row):
        for top, text in c.lines if c else ():
            n = max(n for n, y in enumerate(starts) if n == 0 or y <= top + 3)
            out[n][i].lines.append((top, text))
    for cells in out:
        for c in cells:
            if c:
                c.text = join_lines(t for _, t in c.lines)
    return out


def _share_names(grid):
    """One tall first cell can hold the names of several rows; give each row its own."""
    out = [list(r) for r in grid]
    for n, r in enumerate(out):
        first = r[0]
        if not first or len(first.lines) < 2:
            continue
        below = n + 1
        while below < len(out) and out[below][0] is None and _filled(out[below]) and any(
                c.box[1] < first.box[3] - 2 for c in out[below] if c):
            below += 1
        tops = [min(c.box[1] for c in x[1:] if c) for x in out[n:below] if any(x[1:])]
        if below - n < 2 or len(tops) != below - n:
            continue
        shares = [[] for _ in tops]
        for top, text in first.lines:
            shares[max(i for i, y in enumerate(tops) if i == 0 or y <= top + 2)].append((top, text))
        if all(shares) and all(re.match(r"[A-Z0-9<>≤≥]", x[0][1]) for x in shares):
            for i, lines in enumerate(shares):
                end = tops[i + 1] if i + 1 < len(tops) else first.box[3]
                out[n + i][0] = Cell(join_lines(t for _, t in lines), (first.box[0], tops[i], first.box[2], end),
                                     lines, first.bold, first.conf)
    return out


def _under_corner(grid, n):
    """True when the first cell of the top row reaches down beside row n."""
    corner, row = grid[0][0], grid[n]
    if corner and any(c and c.box[1] < corner.box[3] - 2 for c in grid[-1]):
        return False                # it names the whole table, not a column
    return bool(corner and row[0] is None and any(c.box[1] < corner.box[3] - 2 for c in row if c))


def _heading_rows(grid):
    """Return (number of heading rows, True when bold type proves it)."""
    count, wide = len(grid), len(grid[0])
    others = [c for r in grid for c in r[1:] if c and c.text]
    if any(c.bold for c in others) and any(c.bold is False for c in others):
        n = 0
        while n < min(count - 1, 6) and all(c.bold for c in _filled(grid[n])):
            n += 1
        # A single title at the left opens a section of the body.
        while n and len(_filled(grid[n - 1])) == 1 and grid[n - 1][0] and grid[n - 1][0].text:
            n -= 1
        if n:
            while n < min(count - 1, 6) and _under_corner(grid, n):
                n += 1
            return n, True
    first = grid[0]
    if wide == 1:
        return 0, False
    if wide == 2:
        a, b = first
        if not (a and a.text):
            return 1, False
        if not (b and b.text):
            return 0, False
        if a.bold is None:          # scans and Word files: judge by the text
            return int(not (a.text.endswith(":") or is_number(b.text))), False
        return 0, False
    values = [c for c in first[1:] if c and c.text]
    if first[0] and first[0].text and values and (
            sum(is_number(c.text) for c in values) >= 0.6 * len(values)):
        return 0, False
    n = 1
    while n < min(count - 1, 5):
        row = grid[n]
        under = _under_corner(grid, n)
        # A blank corner goes on only below headings that span several columns.
        open_corner = (n == 1 and row[0] is not None and not row[0].text
                       and len(_filled(row)) > len(_filled(grid[0]))
                       and not any(is_number(c.text) for c in _filled(row)))
        if not (under or open_corner):
            break
        n += 1
    return n, False


def _fold(grid, count):
    """Join stacked headings, so each column carries its full name."""
    wide = len(grid[0])
    out = []
    for i in range(wide):
        cells = [r[i] for r in grid if r[i]]
        narrow = min(cells, key=lambda c: c.box[2] - c.box[0])
        middle = (narrow.box[0] + narrow.box[2]) / 2
        texts, last = [], None
        for r in grid[:count]:
            for c in _filled(r):
                if c.box[0] <= middle <= c.box[2] and c.text not in texts:
                    texts.append(c.text)
                    last = c
        out.append(Cell(" ".join(texts), last.box if last else None, conf=last.conf if last else 1.0))
    return out


def _parts(grid):
    """A form followed by a real table inside one frame are two tables."""
    right = max(c.box[2] for r in grid for c in r if c)
    for n in range(2, len(grid) - 1):
        upper, lower = grid[:n], grid[n:]
        if (all(len(_filled(r)) <= 2 for r in upper)
                and sum(len(_filled(r)) == 2 for r in upper) >= 2
                and all(max(c.box[2] for c in r if c) > right - 3 and not any(
                    c and c.box[2] < right - 3 for c in r[1:]) for r in upper if _filled(r))
                and all(len(_filled(r)) >= 3 for r in lower[:2])):
            return [upper, lower]
    return [grid]


def settle(grid):
    """Turn one drawn grid into finished tables."""
    grid = [r for r in grid if _filled(r)]
    if len(grid) < 2:
        return []
    grid, caption, out = _join_covered(_columns(grid)), "", []
    while len(grid) > 2 and len(_filled(grid[0])) == 1 and CAPTION.match(_filled(grid[0])[0].text) and not caption:
        caption = _filled(grid.pop(0))[0].text
    notes = []
    left, right = min(c.box[0] for r in grid for c in r if c), max(c.box[2] for r in grid for c in r if c)
    while len(grid) > 2 and len(_filled(grid[-1])) == 1:
        c = _filled(grid[-1])[0]
        across = len(grid[0]) > 2 and c.box[2] - c.box[0] > 0.9 * (right - left)
        if not (across or CELL_NOTE.match(c.text)):
            break
        notes.insert(0, c.text)
        grid.pop()
    if not grid:
        return []
    parts = _parts(grid)
    for part in parts:
        part = _columns(part)
        count, sure = _heading_rows(part)
        rows = [*part[:count], *(x for r in _share_names(part[count:]) for x in _split_lines(r))]
        head = _fold(rows, count) if count else [Cell("", None) for _ in rows[0]]
        cells = [c for r in part for c in r if c]
        body = [head, *rows[count:]]
        out.append(Table([[c.text if c else "" for c in r] for r in body],
                         [[c.box if c else None for c in r] for r in body],
                         [[c.conf if c else 1.0 for c in r] for r in body],
                         (min(c.box[0] for c in cells), min(c.box[1] for c in cells),
                          max(c.box[2] for c in cells), max(c.box[3] for c in cells)), headed=sure))
    out[0].caption, out[-1].notes = caption, notes
    return out


def open_tables(rules, words, width, taken):
    """Find tables drawn with horizontal rules only: one above and one below the
    headings, and one at the end. Yields finished tables.

    rules are (x0, x1, y). words are positioned words of the page.
    """
    rules = sorted({(round(a), round(b), round(y, 1)) for a, b, y in rules if b - a > 20}, key=lambda r: r[2])
    wide = [r for r in rules if r[1] - r[0] > 0.35 * width]
    used = 0
    for n, top in enumerate(wide):
        if top[2] < used:
            continue
        same = [r for r in wide[n + 1:] if abs(r[0] - top[0]) < 6 and abs(r[1] - top[1]) < 6 and r[2] - top[2] > 6]
        if len(same) < 2 or same[0][2] - top[2] > 110:
            continue
        above = " ".join(w.text for w in sorted(
            (w for w in words if top[2] - 60 < w.bottom <= top[2] + 3 and w.x1 > top[0] - 30), key=lambda w: (round(w.top / 4), w.x0)))
        if not re.search(r"\btable\s+[A-Z]?\d", above, re.I):
            continue
        area = (top[0] - 3, top[2] - 2, top[1] + 3, same[-1][2] + 2)
        if any(min(area[2], b[2]) > max(area[0], b[0]) and min(area[3], b[3]) > max(area[1], b[1]) for b in taken):
            continue
        # Stop at a rule that is followed by text of another kind, such as the page footer.
        end = same[-1][2]
        for a, b in zip(same[1:], same[2:]):
            between = [w for w in words if a[2] < (w.top + w.bottom) / 2 < b[2]]
            if not between or any(re.match(r"(?i)table$", w.text) for w in between):
                end = a[2]
                break
        table = _open_table(rules, words, top, same[0][2], end)
        if table:
            used = end
            yield table


def _lines(words):
    out = []
    for w in sorted(words, key=lambda w: ((w.top + w.bottom) / 2, w.x0)):
        middle = (w.top + w.bottom) / 2
        if out and abs(middle - out[-1][0]) < 0.45 * w.size:
            out[-1][1].append(w)
        else:
            out.append((middle, [w]))
    return [sorted(ws, key=lambda w: w.x0) for _, ws in out]


def _open_table(rules, words, top, split, end):
    x0, x1, y0 = top

    def inside(a, b):
        return [w for w in words if a < (w.top + w.bottom) / 2 < b and x0 - 4 <= w.x0 and w.x1 <= x1 + 6]
    heads, body = _lines(inside(y0, split)), _lines(inside(split, end))
    if not heads or len(body) < 2:
        return None
    size = body[0][0].size
    # Columns are kept apart by strips that nearly no line crosses.
    cover = [0] * int(x1 - x0 + 20)
    for line in body:
        marks = set()
        for a, b in zip(line, [*line[1:], None]):
            stop = b.x0 if b and b.x0 - a.x1 < 0.7 * size else a.x1
            marks.update(range(max(int(a.x0 - x0 + 4), 0), int(stop - x0 + 5)))
        for m in marks:
            cover[min(m, len(cover) - 1)] += 1
    limit, columns, start = 0.06 * len(body), [], None
    for i, c in enumerate([*cover, 0]):
        if c > limit and start is None:
            start = i
        elif c <= limit and start is not None:
            if columns and start - columns[-1][1] < 0.6 * size:
                columns[-1][1] = i
            else:
                columns.append([start, i])
            start = None
    if len(columns) < 2 or len(columns) > 25:
        return None
    columns = [(a + x0 - 4, b + x0 - 4) for a, b in columns]

    def column(w):
        return max(range(len(columns)), key=lambda i: (
            min(w.x1, columns[i][1]) - max(w.x0, columns[i][0]), -abs(w.x0 + w.x1 - sum(columns[i]))))

    def cell(ws):
        rows = _lines(ws)
        return Cell(join_lines(" ".join(w.text for w in r) for r in rows),
                    (min(w.x0 for w in ws), min(w.top for w in ws), max(w.x1 for w in ws), max(w.bottom for w in ws)),
                    [(min(w.top for w in r), " ".join(w.text for w in r)) for r in rows],
                    all(w.bold for w in ws), min(w.conf for w in ws)) if ws else Cell("", None)
    names = [[] for _ in columns]
    for line in heads:
        # A short rule below a heading shows which columns it spans.
        for a, b, y in [r for r in rules if y0 + 3 < r[2] < split - 3 and r[1] - r[0] < 0.95 * (x1 - x0)]:
            span = [w for w in line if a - 3 <= w.x0 and w.x1 <= b + 3 and 0 <= y - w.bottom + 2 < 1.6 * size]
            for i, c in enumerate(columns):
                if span and a - 3 <= sum(c) / 2 <= b + 3:
                    names[i] += span
            line = [w for w in line if w not in span]
        for w in line:
            names[column(w)].append(w)
    if sum(bool(n) for n in names) < max(2, 0.6 * len(columns)):
        return None
    grid, right = [], 0
    for line in body:
        parts = [[] for _ in columns]
        for w in line:
            parts[column(w)].append(w)
        first, rest = parts[0], any(parts[1:])
        if first:
            wraps = grid and grid[-1][0] and not rest and (
                first[0].text[:1].islower() or first[0].text[:1] in "(%"
                or max(w.x1 for w in grid[-1][0][-len(first):]) + first[0].x1 - first[0].x0 > right)
            right = max(right, first[-1].x1)
        else:
            wraps = bool(grid)
        if wraps:
            for old, new in zip(grid[-1], parts):
                old += new
        else:
            grid.append(parts)
    rows = [[cell(n) for n in names], *([cell(p) for p in r] for r in grid)]
    return Table([[c.text for c in r] for r in rows], [[c.box for c in r] for r in rows],
                 [[c.conf for c in r] for r in rows], (x0, y0 - 1, x1, end + 1), headed=True)
