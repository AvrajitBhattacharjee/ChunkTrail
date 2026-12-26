"""Split a parsed document into self-contained chunks.

A chunk never crosses a heading. Tables and images are chunks of their own, and
every chunk knows its section path, pages and position.
"""

import hashlib
import re
from collections import Counter

from ..parsing.model import words

SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")


def content_hash(text):
    return hashlib.sha256(" ".join(words(text)).encode()).hexdigest()


def is_pairs(rows):
    """True for tables that list a label and its value side by side, without headings."""
    if len(rows[0]) == 2 and not any(rows[0]):
        return True
    width = max(map(len, rows))
    left = [r[i].rstrip() for r in rows for i in range(0, len(r) - 1, 2) if r[i]]
    return width % 2 == 0 and len(left) > 0 and (
        sum(c.endswith(":") for c in left) >= 0.6 * len(left))


def table_text(rows, caption="", notes=()):
    """Write each row with its column names so it can be read on its own."""
    head, out = rows[0], [caption] if caption else []
    if is_pairs(rows):
        for r in rows:
            out += [f"{r[i].rstrip(' :')}: {r[i + 1]}" if r[i] and r[i + 1] else r[i] or r[i + 1]
                    for i in range(0, len(r) - 1, 2)
                    if r[i] or r[i + 1]]
        return "\n".join(out + list(notes))
    for row in rows[1:]:
        out.append("; ".join(f"{h}: {c}" if h else c
                             for h, c in zip(head, row) if c or h))
    if len(rows) == 1:
        out.append("; ".join(c for c in head if c))
    return "\n".join(out + list(notes))


def _merge_boxes(elements):
    out = {}
    for el in elements:
        for page, x0, y0, x1, y1 in el.boxes:
            b = out.get(page)
            out[page] = [x0, y0, x1, y1] if b is None else [
                min(b[0], x0), min(b[1], y0), max(b[2], x1), max(b[3], y1)]
    return [[p, *b] for p, b in sorted(out.items())]


def build_chunks(parsed, config):
    limit = config["settings"].get("max_chunk_words", 300)
    chunks, path, buffer, opened = [], [], [], []
    title, pending_heading = "", None

    def add(kind, elements, text, **extra):
        nonlocal pending_heading
        pages = [p for e in elements for p in e.pages]
        if kind != "heading" and pending_heading is not None:
            pending_heading = None
        heads = [t for t in opened if t in [p[1] for p in path]]
        opened.clear()
        chunks.append({
            "opened": heads,        # headings that start here, used by coverage()
            "seq": len(chunks) + 1, "kind": kind,
            "path": [p[1] for p in path], "text": text,
            "rows": None, "cell_conf": None, "cell_boxes": None, "caption": "", "notes": [],
            "image": None, "image_ext": "",
            "page_start": min(pages, default=None),
            "page_end": max(pages, default=None),
            "boxes": _merge_boxes(elements), "words": len(words(text)),
            "conf": round(min((ln.conf for e in elements for ln in e.lines),
                              default=1.0), 3),
            "hash": content_hash(text), "tags": _tags(text, path, config), **extra})

    def flush():
        nonlocal buffer
        group, size = [], 0
        for el in buffer:
            count = len(words(el.text))
            if group and size + count > limit:
                add("text", group, "\n".join(e.text for e in group))
                group, size = [], 0
            if count > limit:
                part, n = [], 0
                for sentence in SENTENCE.split(el.text):
                    k = len(words(sentence))
                    if part and n + k > limit:
                        add("text", [el], " ".join(part))
                        part, n = [], 0
                    part.append(sentence)
                    n += k
                add("text", [el], " ".join(part))
                continue
            group.append(el)
            size += count
        if group:
            add("text", group, "\n".join(e.text for e in group))
        buffer = []

    def close_heading(next_level):
        # Keep a heading that has neither text nor sub-headings below it.
        nonlocal pending_heading
        if pending_heading is not None and next_level <= pending_heading.level:
            el, pending_heading = pending_heading, None
            add("heading", [el], el.text)

    for el in parsed.elements:
        if el.kind == "title":
            title = el.text
        elif el.kind == "heading":
            flush()
            close_heading(el.level)
            path[:] = [p for p in path if p[0] < el.level] + [(el.level, el.text)]
            opened.append(el.text)
            pending_heading = el
        elif el.kind == "table":
            flush()
            add("table", [el], table_text(el.rows, el.caption, el.notes),
                rows=el.rows, cell_conf=el.cell_conf, cell_boxes=el.cell_boxes, caption=el.caption,
                notes=el.notes)
        elif el.kind == "image":
            flush()
            caption = "Image"
            add("image", [el], caption, image=el.image, image_ext=el.image_ext,
                hash=hashlib.sha256(el.image).hexdigest())
        else:
            buffer.append(el)
    flush()
    close_heading(0)
    return title or _first_heading(parsed), chunks


def _first_heading(parsed):
    """A name for documents without a clear title."""
    for el in parsed.elements:
        if el.pages and el.pages[0] > 2:
            break
        if (el.kind == "heading" and len(words(el.text)) >= 3
                and re.sub(r"\W", "", el.text).lower() != "tableofcontents"):
            return el.text.strip("-–_ ")
    return ""


def _tags(text, path, config):
    hay = (" ".join(p[1] for p in path) + " " + text).lower()
    return [tag for tag, terms in (config.get("tags") or {}).items()
            if any(re.search(r"\b" + re.escape(t.lower()), hay) for t in terms)]


def coverage(parsed, title, chunks):
    """Compare the words in the file with the words that came out.

    Returns the share kept and the words that are missing.
    """
    out = Counter(words(title)) if any(e.kind == "title" for e in parsed.elements) else Counter()
    # Count each heading once, however many chunks sit below it.
    for el in parsed.elements:
        out.update(words(" ".join(el.repeated_header)))
    for c in chunks:
        for heading in c["opened"]:
            out.update(words(heading))
        if c["kind"] in ("image", "heading"):
            continue
        if c["rows"]:
            for row in c["rows"]:
                out.update(words(" ".join(row)))
            out.update(words(" ".join([c["caption"], *c["notes"]])))
        else:
            out.update(words(c["text"]))
    for line in parsed.furniture:
        out.update(words(line.text))
    missing = parsed.source_words - out
    total = sum(parsed.source_words.values())
    share = 1 - sum(missing.values()) / total if total else 0.0
    return round(share, 5), [w for w, _ in missing.most_common(25)]
