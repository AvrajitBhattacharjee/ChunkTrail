import re
from collections import Counter
from dataclasses import dataclass, field

WORD = re.compile(r"[^\W_]+")     # underscores are blanks to fill in, not words


class ParseError(Exception):
    """The file cannot be processed. The message is shown to the user."""


@dataclass
class Line:
    text: str
    page: int | None = None
    box: tuple | None = None        # x0, top, x1, bottom as page fractions
    conf: float = 1.0               # reading confidence, below 1 only for OCR
    starts: tuple = ()              # where each part of the line begins, as page fractions
    value_at: float | None = None   # where the text after "Label:" begins


@dataclass
class Element:
    kind: str                       # title, heading, text, list, table, image
    text: str = ""
    level: int = 0                  # headings only, 1 is the highest
    lines: list[Line] = field(default_factory=list)
    rows: list[list[str]] | None = None
    cell_conf: list[list[float]] | None = None
    cell_boxes: list[list] | None = None    # [page, x0, top, x1, bottom] or None
    repeated_header: list[str] = field(default_factory=list)
    caption: str = ""
    headed: bool = False            # tables: the heading row is certain
    notes: list[str] = field(default_factory=list)
    image: bytes | None = None      # PNG or original image bytes
    image_ext: str = "png"

    @property
    def pages(self):
        return [ln.page for ln in self.lines if ln.page]

    @property
    def boxes(self):
        """One rectangle per page."""
        out = {}
        for ln in self.lines:
            if ln.box is None:
                continue
            b = out.get(ln.page)
            out[ln.page] = ln.box if b is None else (
                min(b[0], ln.box[0]), min(b[1], ln.box[1]),
                max(b[2], ln.box[2]), max(b[3], ln.box[3]))
        return [[p, *(round(v, 4) for v in b)] for p, b in out.items()]


@dataclass
class ParsedDocument:
    elements: list[Element]
    furniture: list[Line]           # running headers and footers
    page_count: int
    source_words: Counter           # every word found in the file
    page_sizes: list = field(default_factory=list)      # points
    warnings: list[str] = field(default_factory=list)
    ocr_pages: list[int] = field(default_factory=list)
    unread_pages: list[int] = field(default_factory=list)


def words(text: str) -> list[str]:
    return WORD.findall(text.lower())
