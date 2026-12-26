"""Turn the content of a document into passages for retrieval.

Chunks follow the document: one per block of text, table or picture. Passages
follow the reader, a search engine or a language model: neighbouring small
chunks are joined, long ones are divided at sentences, and each part of a table
repeats its caption and column names. A passage always knows its chunks, pages
and positions, so an answer can be traced to the page.
"""

import hashlib
import re

from ..pipeline.chunk import SENTENCE, is_pairs, table_text

PROFILE = {"max_words": 300, "min_words": 100, "overlap_words": 40, "context": True, "values": True}
LIMITS = {"max_words": (40, 1000), "min_words": (0, 500), "overlap_words": (0, 200)}


class ProfileError(ValueError):
    pass


def check_profile(profile):
    out = {**PROFILE, **{k: v for k, v in (profile or {}).items() if v is not None}}
    if unknown := set(out) - set(PROFILE):
        raise ProfileError(f"Unknown setting: {', '.join(sorted(unknown))}.")
    for name, (low, high) in LIMITS.items():
        if not isinstance(out[name], int) or isinstance(out[name], bool) or not low <= out[name] <= high:
            raise ProfileError(f"{name} must be a whole number from {low} to {high}.")
    if out["overlap_words"] * 2 > out["max_words"]:
        raise ProfileError("overlap_words can be at most half of max_words.")
    if out["min_words"] > out["max_words"]:
        raise ProfileError("min_words cannot be larger than max_words.")
    return out


def count(text):
    return len(text.split())


def split_text(text, size, overlap):
    """Divide at line ends, then sentences, then words. Each part repeats the end of
    the one before it, so that a statement across the border is found in full."""
    units = []
    for line in text.split("\n"):
        pieces = SENTENCE.split(line) if count(line) > size // 2 else [line]
        for i, piece in enumerate(pieces):
            w = piece.split()
            cut = [" ".join(w[k:k + size]) for k in range(0, len(w), size)] if len(w) > size else [piece]
            units += [x + " " for x in cut[:-1]] + [cut[-1] + ("\n" if i == len(pieces) - 1 else " ")]
    parts, now, used = [], [], 0
    for u in units:
        n = count(u)
        if now and used + n > size:
            parts.append("".join(now).strip())
            tail, kept = [], 0
            for old in reversed(now):
                if kept + count(old) > overlap or kept + count(old) + n > size:
                    break
                tail.insert(0, old)
                kept += count(old)
            now, used = tail, kept
        now.append(u)
        used += n
    if now:
        parts.append("".join(now).strip())
    return [p for p in parts if p]


def split_table(chunk, size):
    """Rows stay whole, and every part names its caption and columns."""
    rows, caption = chunk["rows"], chunk["caption"] or ""
    pairs = is_pairs(rows)
    head, body = ([], rows) if pairs else (rows[:1], rows[1:])
    if not body:
        return [chunk["text"]]
    parts, now, used = [], [], 0
    for row in body:
        n = count(table_text([row] if pairs else [*head, row]))
        if now and used + n > size:
            parts.append(now)
            now, used = [], 0
        now.append(row)
        used += n
    parts.append(now)
    out = [table_text([*head, *part], caption) for part in parts]
    notes = "\n".join(chunk["notes"] or [])
    if notes:                                   # notes explain the marks in every part
        out = [f"{t}\n{notes}" if count(t) + count(notes) <= size * 1.5 else t for t in out]
        if not any(notes in t for t in out):
            out += split_text(f"{caption}\n{notes}".strip(), size, 0)
    return [p for t in out for p in (split_text(t, size * 2, 0) if count(t) > size * 2 else [t])]


def build(chunks, profile, title="", values=(), key=""):
    """Return the passages of one document, in reading order."""
    p = check_profile(profile)
    size, out, group = p["max_words"], [], []

    def add(kind, source, text, n=0, path=None):
        path = source[0]["path"] if path is None else path
        place = " > ".join(x for x in [title, *path] if x)
        full = f"{place}\n{text}" if p["context"] and place else text
        pages = [c[k] for c in source for k in ("page_start", "page_end") if c.get(k)]
        first = source[0]["stable_id"] if source else "values"
        out.append({
            "id": f"{key}|{first}.{n}" if key else f"{first}.{n}", "seq": len(out) + 1, "kind": kind,
            "path": path, "page_start": min(pages, default=None), "page_end": max(pages, default=None),
            "boxes": [b for c in source for b in c.get("boxes") or []],
            "chunk_ids": [c["id"] for c in source], "caption": source[0].get("caption") or "" if source else "",
            "text": text, "input": full, "words": count(text),
            "hash": hashlib.sha256(full.encode()).hexdigest()})

    def flush():
        nonlocal group
        if group:
            text = "\n".join(c["text"] for c in group)
            for n, part in enumerate(split_text(text, size, p["overlap_words"]) if count(text) > size else [text]):
                add("text", group, part, n)
        group = []

    if p["values"] and values:
        text = "\n".join(f"{k}: {v}" for k, v in values)
        for n, part in enumerate(split_text(text, size, 0)):
            add("values", [], part, n, ["Extracted values"])
    for c in chunks:
        if c["kind"] == "table" and c.get("rows"):
            flush()
            for n, part in enumerate(split_table(c, size)):
                add("table", [c], part, n)
        elif c["kind"] == "text" or c["kind"] == "heading" and count(c["text"]) >= 8:
            # Shorter headings are already part of the path of what follows them.
            total = sum(count(g["text"]) for g in group)
            if group and (group[-1]["path"] != c["path"] or total + count(c["text"]) > size):
                # A short neighbour from a sibling section stays with this one.
                short = min(total, count(c["text"])) < p["min_words"] and total + count(c["text"]) <= size
                if not (short and group[-1]["path"][:-1] == c["path"][:-1] and len(c["path"]) > 1):
                    flush()
                else:
                    c = {**c, "text": f"{c['path'][-1]}\n{c['text']}"}
            group.append(c)
    flush()
    return out


def from_text(text, profile, title=""):
    """Passages for any text a caller has, with no document stored here."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    chunks = [{"id": f"block_{i}", "stable_id": f"block_{i}", "kind": "text", "path": [], "text": b, "rows": None}
              for i, b in enumerate(blocks, 1)]
    return build(chunks, profile, title)
