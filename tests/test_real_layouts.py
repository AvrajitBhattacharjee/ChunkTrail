"""Layouts that real public documents brought up."""

import io

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from chunktrail import parsing
from chunktrail.config import load_doctypes
from chunktrail.parsing.layout import Word
from chunktrail.parsing.pdf import _glue, _glyph
from chunktrail.parsing.tables import Cell, settle
from chunktrail.parsing.text import parse_text
from chunktrail.pipeline.chunk import build_chunks, coverage
from chunktrail.pipeline.classify import classify
from chunktrail.pipeline.extract import extract, parse_date

W, H = A4
CONFIG = load_doctypes()


def draw(*pages):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for page in pages:
        page(c)
        c.showPage()
    c.save()
    return buf.getvalue()


def read(data, kind="pdf"):
    parsed = parsing.parse(data, kind)
    title, chunks = build_chunks(parsed, CONFIG)
    assert coverage(parsed, title, chunks)[0] == 1
    return parsed, title, chunks


def lines(c, texts, x=60, y=H - 120, step=14, font="Helvetica", size=10):
    c.setFont(font, size)
    for i, t in enumerate(texts):
        c.drawString(x, y - i * step, t)


def test_two_columns_are_read_one_after_the_other():
    left = [f"left line {i} talks about dosage and use" for i in range(20)]
    right = [f"right line {i} talks about safety" for i in range(20)]

    def page(c):
        lines(c, ["A line across the whole page comes first and is quite long, so it crosses the gutter easily."], y=H - 90)
        lines(c, left)
        lines(c, right, x=320, y=H - 124)       # not on the same baseline
    text = " ".join(e.text for e in read(draw(page))[0].elements)
    assert text.index("whole page") < text.index("left line 0")
    assert text.index("left line 19") < text.index("right line 0") < text.index("right line 19")


def test_table_without_lines_is_not_taken_for_columns():
    def page(c):
        for i in range(14):
            lines(c, [f"Impurity {i}"], y=H - 100 - 14 * i)
            lines(c, ["NMT 0.5 %"], x=240, y=H - 100 - 14 * i)
            lines(c, [f"0.{i} %"], x=400, y=H - 100 - 14 * i)
    tables = [e for e in read(draw(page))[0].elements if e.kind == "table"]
    assert len(tables) == 1 and tables[0].rows[3] == ["Impurity 3", "NMT 0.5 %", "0.3 %"]


@pytest.mark.parametrize("up", [True, False])
def test_sideways_page(up):
    def page(c):
        if up:
            c.translate(W, 0)
            c.rotate(90)
        else:
            c.translate(0, H)
            c.rotate(-90)
        lines(c, ["First sentence of the sideways page", "Second sentence of the sideways page"], y=W - 100, step=30)
    parsed, _, chunks = read(draw(page))
    assert "First sentence of the sideways page" in chunks[0]["text"]
    x0, y0, x1, y1 = parsed.elements[0].lines[0].box
    assert y1 - y0 > 3 * (x1 - x0)                 # the box is upright on the page as shown
    assert (x0 < 0.3 and y1 > 0.9) if up else (x0 > 0.7 and y0 < 0.1)


def test_text_beside_a_figure_is_kept_in_one_piece():
    def page(c):
        lines(c, ["Normal text on the page runs from left to right as usual here."] * 8)
        c.translate(40, 200)
        c.rotate(90)
        c.drawString(0, 0, "Percent of patients")
    assert any(e.text == "Percent of patients" for e in read(draw(page))[0].elements)


def test_printed_contents_reveal_plain_headings():
    names = ["1.1 Purpose of the study", "1.2 Selection of doses", "1.3 Study design and plan",
             "1.4 Schedule of visits", "1.5 Safety follow-up"]

    def contents(c):
        lines(c, ["Table of Contents"], font="Helvetica-Bold", size=14, y=H - 90)
        lines(c, [f"{n} {'.' * 60} 2" for n in names])

    def body(c):
        y = H - 100
        for n in names:
            lines(c, [n, "The text of this section is plain and has the same size as its heading."], y=y, step=20)
            y -= 60
    parsed, _, chunks = read(draw(contents, body))
    assert [e.text for e in parsed.elements if e.kind == "heading"][-5:] == names
    first = chunks[0]["text"]
    assert "...." not in first and "1.2 Selection of doses … 2" in first


def test_heading_over_two_lines_and_gap_after_number():
    def page(c):
        lines(c, ["1."], font="Helvetica-Bold")
        lines(c, ["NAME OF THE", ], x=90, font="Helvetica-Bold")
        lines(c, ["MEDICINAL PRODUCT"], x=90, y=H - 132, font="Helvetica-Bold")
        lines(c, ["Examplamine 50 mg tablets are described in this section of the text."] * 3, y=H - 170)
    heads = [e.text for e in read(draw(page))[0].elements if e.kind == "heading"]
    assert heads == ["1. NAME OF THE MEDICINAL PRODUCT"]


def test_title_repeated_at_other_places_is_not_a_page_header():
    def page(n):
        def make(c):
            lines(c, ["Company header"], y=H - 40)
            lines(c, ["1. Name of the product"], y=H - 70 - 12 * (n % 5), font="Helvetica-Bold")
            lines(c, [f"Body text number {n} that differs on every page of this file."], y=H - 300)
        return make
    parsed = read(draw(*[page(n) for n in range(12)]))[0]
    assert sum(e.kind == "heading" for e in parsed.elements) >= 5
    assert {f.text for f in parsed.furniture} >= {"Company header"}


def test_long_file_is_read_in_parallel_with_the_same_result(monkeypatch):
    data = draw(*[lambda c, n=n: lines(c, [f"Page {n} says something of its own."], y=H - 300) for n in range(45)])
    monkeypatch.setenv("CHUNKTRAIL_WORKERS", "2")
    fast = parsing.parse(data, "pdf")
    monkeypatch.setenv("CHUNKTRAIL_WORKERS", "1")
    assert fast == parsing.parse(data, "pdf") and fast.page_count == 45


def test_type_named_deep_in_the_text_does_not_count():
    text = ("Memo to all staff\n\nPlease read the notes below.\n\n" + "Ordinary words fill this memo. " * 100
            + "\n\nThe certificate of analysis and the batch manufacturing record were attached.\n")
    parsed, title, _ = read(text.encode(), "txt")
    assert classify(parsed, title, CONFIG)[0] == "general"


def test_free_text():
    text = ("SITE VISIT NOTES\n\nSpoke with the night shift about the cold room.\nThe alarm went off twice.\n\n"
            "Follow-up\n---------\n- call the vendor\n- check the probe\n\nContact: J. Doe\nNo further actions.\n")
    parsed, title, chunks = read(text.encode("cp1252"), "txt")
    assert title == "SITE VISIT NOTES"
    assert chunks[0]["text"].startswith("Spoke with the night shift about the cold room. The alarm")
    assert chunks[1]["path"] == ["Follow-up"] and "- check the probe" in chunks[1]["text"]


# ---- how a drawn table is built ----

def _grid(rows, bold=()):
    """rows of texts; None is covered by the cell to its left."""
    out = []
    for y, row in enumerate(rows):
        cells = []
        for x, text in enumerate(row):
            if text is None:
                cells.append(None)
                continue
            end = x + 1
            while end < len(row) and row[end] is None:
                end += 1
            lines = [(y * 20 + n * 9, t) for n, t in enumerate(text.split("\n"))] if text else []
            cells.append(Cell(text.replace("\n", " "), (x * 100, y * 20, end * 100, y * 20 + 20), lines, y in bold))
        out.append(cells)
    return out


def test_stacked_headings_become_one_row_and_the_caption_moves_out():
    t, = settle(_grid([["Table 4: Response", None, None, None], ["Endpoint", "Study 1", None, "Study 2"],
                       ["", "Active", "Placebo", "Active"], ["Cure", "12", "7", "14"], ["Death", "0", "1", "0"],
                       ["Abbreviations: n = number", None, None, None]], bold=(0, 1, 2)))
    assert t.caption == "Table 4: Response" and t.notes == ["Abbreviations: n = number"] and t.headed
    assert t.rows[0] == ["Endpoint", "Study 1 Active", "Study 1 Placebo", "Study 2 Active"]
    assert t.rows[1:] == [["Cure", "12", "7", "14"], ["Death", "0", "1", "0"]]


def test_a_form_has_an_empty_heading_row():
    form, team = settle(_grid([["Applicant", "Vertex", None, None], ["Dose", "150 mg", None, None],
                               ["Team", "Discipline", "Primary", "Second"], ["", "Quality", "A. Lee", "B. Roy"]], bold=(2,)))
    assert form.rows == [["", ""], ["Applicant", "Vertex"], ["Dose", "150 mg"]]
    assert team.rows[0] == ["Team", "Discipline", "Primary", "Second"]


def test_values_stacked_between_two_rules_are_rows():
    t, = settle(_grid([["Endpoint", "80 mg", "100 mg"], ["Resolution\n% difference\np-value", "26\n16 (11, 22)\n0.01", "30\n21 (15, 26)\n0.02"]], bold=(0,)))
    assert t.rows[2] == ["% difference", "16 (11, 22)", "21 (15, 26)"]
    # A value with its range below it stays whole.
    t, = settle(_grid([["Endpoint", "Ratio", "Risk"], ["Mortality\nevent", "0.60\n(0.46; 0.78)", "40%\n(22%; 54%)"]], bold=(0,)))
    assert t.rows[1] == ["Mortality event", "0.60 (0.46; 0.78)", "40% (22%; 54%)"]


def test_word_parts_in_another_size_are_joined():
    def w(text, x0, x1, top, size):
        return Word(text, x0, top, x1, top + size, size)
    out = _glue([w("C", 10, 17, 100, 10), w("max", 17, 29, 105, 6), w("10", 50, 60, 100, 10), w("3", 60, 63, 98, 6),
                 w("next", 66, 86, 100, 10)])
    assert sorted(x.text for x in out) == ["10^3", "Cmax", "next"]


def test_values_from_forms_paragraphs_and_sentences():
    config = load_doctypes()
    parsed = parse_text("""Assessment report

The applicant Example Pharma B.V. submitted on 2 May 2025 an application.
International non-proprietary name: examplumab
""".encode())
    fields = {f["name"]: f["value"] for f in extract(parsed, "assessment_report", config)[0]}
    assert fields["Applicant"] == "Example Pharma B.V." and fields["ActiveSubstance"] == "examplumab"
    assert parse_date("October 2025") == parse_date("10/2025") == ("2025-10", None)


def test_symbol_font_without_letter_table():
    def sign(text):
        return _glyph({"text": text, "fontname": "ABCDEF+SymbolMT"})
    assert [sign("(cid:116)"), sign("(cid:120)"), sign("³"), sign("a")] == ["≥", "•", "≥", "α"]
    assert _glyph({"text": "(cid:9)", "fontname": "ABCDEF+Garamond"}) == "\ufffd"


def test_lettered_parts_hold_the_headings_below_them():
    def page(c):
        y = 780
        for text, bold in (("A. BLOOD COLLECTIONS", 1), ("Part 1", 1), ("Less than 2 cups of blood will be taken from you.", 0),
                           ("Part 2", 1), ("Less than 3 cups of blood will be taken from you.", 0),
                           ("B. FUTURE RESEARCH", 1), ("Any residual plasma will be stored for five years.", 0)):
            c.setFont("Helvetica-Bold" if bold else "Helvetica", 11)
            c.drawString(60, y, text)
            y -= 30
    chunks = build_chunks(parsing.parse(draw(page), "pdf"), CONFIG)[1]
    assert [c["path"] for c in chunks] == [["A. BLOOD COLLECTIONS", "Part 1"], ["A. BLOOD COLLECTIONS", "Part 2"], ["B. FUTURE RESEARCH"]]


def test_table_with_horizontal_rules_only():
    def page(c):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(70, 760, "Table 3. Visit windows")
        for y in (752, 700, 560):
            c.line(70, y, 520, y)
        c.line(230, 730, 520, 730)              # spans the last three columns
        c.drawString(340, 735, "Time windows")
        for x, t in ((70, "Visit"), (250, "Lung"), (350, "Score A"), (450, "Score B")):
            c.drawString(x, 705, t)
        c.setFont("Helvetica", 10)
        y = 680
        for row in (("Week 2", "2-21", "", "2-30"), ("Week 4", "22-42", "3-44", ""), ("Week 8", "43-70", "", "31-70"),
                    ("Baseline value carried", "71-98", "45-99", "71-126"), ("forward", "", "", "")):
            for x, t in zip((70, 250, 350, 450), row):
                c.drawString(x, y, t)
            y -= 22 if row[0] != "Baseline value carried" else 12
    table = next(e for e in parsing.parse(draw(page), "pdf").elements if e.kind == "table")
    assert table.caption == "Table 3. Visit windows"
    assert table.rows[0] == ["Visit", "Time windows Lung", "Time windows Score A", "Time windows Score B"]
    assert table.rows[1] == ["Week 2", "2-21", "", "2-30"]      # a blank stays in its own column
    assert table.rows[4] == ["Baseline value carried forward", "71-98", "45-99", "71-126"]


def test_one_tall_name_cell_beside_several_rows():
    name = Cell("Relapse rate Relative reduction", (0, 20, 100, 60), [(22, "Relapse rate"), (42, "Relative reduction")], True)
    def cell(x, y, text, bold=False):
        return Cell(text, (x, y, x + 100, y + 20), [(y + 2, text)], bold)
    t, = settle([[cell(0, 0, "Endpoint", True), cell(100, 0, "Drug", True), cell(200, 0, "Placebo", True)],
                 [name, cell(100, 20, "0.156"), cell(200, 20, "0.292")], [None, cell(100, 40, "46%"), cell(200, 40, "-")]])
    assert t.rows[1:] == [["Relapse rate", "0.156", "0.292"], ["Relative reduction", "46%", "-"]]


def test_labels_beside_values_are_not_columns_of_text():
    def page(c):
        c.setFont("Helvetica", 10)
        for i in range(12):
            c.drawString(60, 760 - i * 20, f"Name of the printed label {i}:")
            c.drawString(320, 760 - i * 20, f"the value that belongs to it, number {i}")
    text = [e.text for e in parsing.parse(draw(page), "pdf").elements]
    assert "label 3:" in text[3] and "number 3" in text[3]


def test_common_words_do_not_make_a_type():
    parsed = parse_text(b"Our procedure for visitors\n\nPurpose\n\nScope\n\nProcedure\n\nPlease sign in at the desk.\n")
    assert classify(parsed, "Our procedure for visitors", CONFIG)[0] == "general"


def test_a_first_cell_beside_the_whole_table_is_not_a_heading():
    def cell(x, y, text, h=20):
        return Cell(text, (x, y, x + 100, y + h), [(y + 2, text)], False)
    t, = settle([[cell(0, 0, "Team", 80), cell(100, 0, "Discipline"), cell(200, 0, "Primary")],
                 [None, cell(100, 20, "Substance"), cell(200, 20, "A. Smith")],
                 [None, cell(100, 40, "Product"), cell(200, 40, "B. Jones")],
                 [None, cell(100, 60, "Manufacture"), cell(200, 60, "C. Lee")]])
    assert t.rows[0] == ["Team", "Discipline", "Primary"]
    assert [r[1:] for r in t.rows[1:]] == [["Substance", "A. Smith"], ["Product", "B. Jones"], ["Manufacture", "C. Lee"]]


def test_shaded_words_are_text_and_not_a_table():
    def page(c):
        c.setFont("Helvetica", 10)
        for y, row in ((700, ("Example", "Pharma", "GmbH")), (687, ("Long-Street", "10", "A")), (674, ("90443", "Nuremberg", "City"))):
            x = 70
            for word in row:
                width = c.stringWidth(word, "Helvetica", 10)
                c.setFillGray(0.85)
                c.rect(x, y - 3, width, 13, stroke=0, fill=1)
                c.rect(x + width, y - 3, 3, 13, stroke=0, fill=1)
                c.setFillGray(0)
                c.drawString(x, y, word)
                x += width + 3
    found = parsing.parse(draw(page), "pdf").elements
    assert not any(e.kind == "table" for e in found)
    assert "Example Pharma GmbH" in " ".join(e.text for e in found)


def test_sentences_with_a_colon_are_not_labelled_values():
    parsed = parse_text(b"Results\n\nThe median exposure in the study\nwas 34.9 weeks (range: 0.4 to 269.6 weeks). Among\n"
                        b"patients the following convention: very common.\n\nStorage: Keep below 25 C\n\nSee https://example.org\n")
    fields, extra = extract(parsed, "general", CONFIG)
    assert [(e["label"], e["value"]) for e in extra] == [("Storage", "Keep below 25 C")]


def test_value_under_a_heading():
    parsed = parse_text(b"1. NAME OF THE MEDICINAL PRODUCT\n\nExampla 150 mg film-coated tablets\n\n"
                        b"2. QUALITATIVE AND QUANTITATIVE COMPOSITION\n\nEach tablet contains 150 mg.\n")
    fields, _ = extract(parsed, "product_information", CONFIG)
    assert next(f for f in fields if f["name"] == "ProductName")["value"] == "Exampla 150 mg film-coated tablets"


def test_additional_values_are_whole_and_not_page_counts():
    parsed = parse_text(b"Storage: The unopened vials of this material should always be kept\nat -60 C or lower in the dark.\n\nTable 2: Results\n\n"
                        b"Subjects are randomized 2:1 to treatment.\n")
    _, extra = extract(parsed, "general", CONFIG)
    assert [(e["label"], e["value"]) for e in extra] == [
        ("Storage", "The unopened vials of this material should always be kept at -60 C or lower in the dark.")]


def test_cell_lines_join_at_hyphens():
    from chunktrail.parsing.tables import join_lines
    assert join_lines(["macrocyclic gadolinium-", "based agents"]) == "macrocyclic gadolinium-based agents"
    assert join_lines(["127-", "210"]) == "127-210"
    assert join_lines(["Vessel -", "Part B"]) == "Vessel - Part B"


def test_first_row_of_words_is_not_taken_for_a_heading():
    """A table without lines whose first result is a word, not a number."""
    def page(c):
        for y, row in ((700, ("Test", "Specification", "Result")), (680, ("Identification", "Complies with reference", "Complies")),
                       (660, ("Assay", "98.0 % - 102.0 %", "97.1 %")), (640, ("pH", "5.0 to 7.0", "6.8"))):
            c.setFont("Helvetica-Bold" if y == 700 else "Helvetica", 10)
            for x, t in zip((70, 250, 430), row):
                c.drawString(x, y, t)
    table = next(e for e in parsing.parse(draw(page), "pdf").elements if e.kind == "table")
    assert table.rows[:3] == [["Test", "Specification", "Result"], ["Identification", "Complies with reference", "Complies"],
                              ["Assay", "98.0 % - 102.0 %", "97.1 %"]]
