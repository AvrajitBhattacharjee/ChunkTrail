"""Turn a file into an ordered list of elements with source positions."""

from .docx import parse_docx
from .model import Element, ParsedDocument, ParseError
from .pdf import parse_pdf
from .text import parse_text


def parse(data: bytes, kind: str, max_pages: int = 0) -> ParsedDocument:
    if kind == "pdf":
        return parse_pdf(data, max_pages)
    if kind == "docx":
        return parse_docx(data)
    if kind == "txt":
        return parse_text(data)
    raise ParseError(f"Unsupported file type: {kind}")


__all__ = ["parse", "Element", "ParsedDocument", "ParseError"]
