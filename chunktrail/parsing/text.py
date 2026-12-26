"""Read plain text files: notes, memos, exported emails and other free text."""

import re
from collections import Counter

from .layout import BULLET, CAPTION, LABELLED, NUMBERED
from .model import Element, Line, ParsedDocument, ParseError, words

UNDERLINE = re.compile(r"^\s*(={3,}|-{3,}|~{3,})\s*$")


def decode(data):
    """Return the text, or None when the bytes are not text."""
    for name in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252"):
        try:
            text = data.decode(name)
        except UnicodeDecodeError:
            continue
        odd = sum(ord(c) < 32 and c not in "\t\r\n\f" for c in text)
        return text if odd <= len(text) * 0.001 else None
    return None


def _level(line, before, after):
    """A heading is a short line on its own: numbered, in capitals or underlined."""
    text = line.strip()
    if len(text) > 100 or not re.search(r"[^\W\d_]{2}", text) or LABELLED.match(text):
        return 0
    if UNDERLINE.match(after):
        return 1
    if before.strip() or text.endswith((".", ",", ";", ":")):
        return 0
    num = NUMBERED.match(text)
    if num and (not after.strip() or text.upper() == text):
        return min(num.group(1).count(".") + 1, 6)
    return 1 if text.upper() == text and len(words(text)) <= 12 else 0


def parse_text(data):
    text = decode(data)
    if text is None or not text.strip():
        raise ParseError("This text file is empty or is not text.")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n").expandtabs(4).split("\n")
    out, open_paragraph = [], False
    for i, line in enumerate(lines):
        clean = line.strip()
        if not clean or UNDERLINE.match(line):
            open_paragraph = False
            continue
        before = lines[i - 1] if i else ""
        after = lines[i + 1] if i + 1 < len(lines) else ""
        level = _level(line, before, after)
        if level:
            out.append(Element("heading", clean, level, [Line(clean)]))
            open_paragraph = False
        elif BULLET.match(clean) or NUMBERED.match(clean):
            out.append(Element("list", clean, lines=[Line(clean)]))
            open_paragraph = True
        elif open_paragraph and not LABELLED.match(clean) and not CAPTION.match(clean) \
                and not re.search(r"\S {3,}\S", line):
            out[-1].text += " " + clean
            out[-1].lines.append(Line(clean))
        else:
            out.append(Element("text", clean, lines=[Line(clean)]))
            # A long labelled line is a paragraph that goes on; a short one is a form.
            open_paragraph = (not LABELLED.match(clean) or len(clean) >= 60) and not re.search(r"\S {3,}\S", line)
    if out and out[0].kind == "heading":
        out[0].kind, out[0].level = "title", 0
    return ParsedDocument(out, [], 0, Counter(words(text)))
