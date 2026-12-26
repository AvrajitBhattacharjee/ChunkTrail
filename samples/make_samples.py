"""Create the sample documents. All companies, products and people are fictional."""

import io
import random
import sys
from pathlib import Path

import docx
import pypdfium2 as pdfium
from docx.shared import Pt
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate
from reportlab.platypus import Image as Picture
from reportlab.platypus import Spacer, Table, TableStyle

HERE = Path(__file__).parent
BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=14, spaceAfter=7)
H1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=12.5, leading=17, spaceBefore=10, spaceAfter=5)
H2 = ParagraphStyle("h2", parent=H1, fontSize=10.5, leading=14, spaceBefore=6)
TITLE = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=18, leading=23, spaceAfter=10)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8.5, leading=11)
CELL = ParagraphStyle("cell", parent=BODY, fontSize=9, leading=11.5, spaceAfter=0)
GRID = TableStyle([("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#444444")),
                   ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e4ebe8")),
                   ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                   ("FONTSIZE", (0, 0), (-1, -1), 9), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")])


def grid(rows, widths, repeat=1):
    body = [rows[0]] + [[Paragraph(c, CELL) for c in r] for r in rows[1:]]
    return Table(body, colWidths=[w * mm for w in widths], style=GRID, repeatRows=repeat)


def plain(rows, widths):
    """A table without any lines."""
    body = [rows[0]] + [[Paragraph(c, CELL) for c in r] for r in rows[1:]]
    return Table(body, colWidths=[w * mm for w in widths], style=TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 0)]))


class Signature(Flowable):
    width, height = 90 * mm, 14 * mm

    def __init__(self, label, signed=True):
        super().__init__()
        self.label, self.signed = label, signed

    def draw(self):
        c = self.canv
        c.setFont("Helvetica", 10)
        c.drawString(0, 4, self.label)
        c.line(40 * mm, 2, 88 * mm, 2)
        if self.signed:
            c.setStrokeColor(colors.HexColor("#1b2f7a"))
            c.setLineWidth(1.4)
            p = c.beginPath()
            p.moveTo(45 * mm, 6)
            for i in range(5):
                x = 45 * mm + i * 20
                p.curveTo(x + 5, 30, x + 9, -4, x + 20, 8 + i % 2 * 6)
            c.drawPath(p)


def pdf(story, header=None, footer=None):
    buf = io.BytesIO()

    def frame(canvas, doc):
        canvas.setFont("Helvetica", 8.5)
        if header:
            canvas.drawString(20 * mm, 284 * mm, header)
        canvas.drawString(20 * mm, 11 * mm, footer or "Fictional sample document")
        canvas.drawRightString(190 * mm, 11 * mm, f"Page {doc.page}")

    SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=22 * mm,
                      bottomMargin=20 * mm, invariant=1).build(story, onFirstPage=frame, onLaterPages=frame)
    return buf.getvalue()


def scan(data, angle=0.0, noise=6, seed=1, dpi=200):
    """Print and scan: a slightly tilted, noisy picture of each page."""
    rng, pages = random.Random(seed), []
    doc = pdfium.PdfDocument(data)
    for page in doc:
        img = page.render(scale=dpi / 72).to_pil().convert("L")
        img = img.rotate(angle, fillcolor=255, resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(0.6))
        grain = Image.frombytes("L", img.size, rng.randbytes(img.width * img.height))
        pages.append(Image.blend(img, grain, noise / 100))
    out = io.BytesIO()
    pages[0].save(out, "PDF", resolution=dpi, save_all=True, append_images=pages[1:], quality=80)
    return out.getvalue()


def flow_drawing():
    img = Image.new("RGB", (1260, 210), "white")
    pen, font = ImageDraw.Draw(img), ImageFont.load_default(28)
    for i, text in enumerate(("Pre-rinse", "Wash", "Final rinse", "Dry", "Inspect")):
        x = 10 + i * 250
        pen.rounded_rectangle((x, 55, x + 200, 150), 14, fill="#d9ebe4", outline="#00463c", width=4)
        pen.text((x + 100, 102), text, font=font, fill="#00463c", anchor="mm")
        if i < 4:
            pen.line((x + 200, 102, x + 250, 102), fill="#00463c", width=5)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return Picture(buf, 150 * mm, 25 * mm)


RINSE = ("Rinse the vessel with purified water for at least 5 minutes. The water temperature must be "
         "between {t} during the whole rinse. Collect a sample of the last rinse water and send it to "
         "the quality control laboratory.")
SPILL = ("Wear protective gloves, safety glasses and a laboratory coat at all times. In case of a spill, "
         "stop the work, warn colleagues in the area and inform the shift supervisor immediately.")


def sop(version=1):
    v2 = version == 2
    rows = [["Agent", "Concentration", "Contact time", "Use"],
            ["CleanPro A", "2.0 %", "10 min", "Product contact surfaces"],
            ["CleanPro B", "1.5 %" if v2 else "1.0 %", "15 min", "Stainless steel vessels"],
            ["Ethanol", "70 %", "5 min", "Final disinfection"]]
    log = [["Step", "Equipment", "Method", "Acceptance"]] + [
        [str(i), f"Vessel V-{100 + i}", "Swab" if i % 2 else "Rinse sample", f"NMT {i % 4 + 1} ppm"]
        for i in range(1, 47)]
    date = "14 September 2026" if v2 else "03 March 2025"
    story = [
        Paragraph("Standard Operating Procedure", H2), Paragraph("Cleaning of Manufacturing Vessels", TITLE),
        Table([["SOP No:", "QA-SOP-0142", "Version:", str(version)],
               ["Effective Date:", date, "Next Review Date:", "14 September 2028" if v2 else "03 March 2027"],
               ["Prepared By:", "Lena Fischer", "Approved By:", "Tomas Novak"],
               ["Department:", "Production", "", ""]], colWidths=[33 * mm, 52 * mm, 36 * mm, 49 * mm],
              style=TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 9.5)])),
        Paragraph("1. Purpose", H1),
        Paragraph("This procedure describes how manufacturing vessels are cleaned after use so that no residue "
                  "is carried over into the next batch.", BODY),
        Paragraph("2. Scope", H1),
        Paragraph("It applies to all stainless steel vessels in Building 4. Disposable equipment is excluded.", BODY),
        Paragraph("3. Responsibilities", H1),
        Paragraph("Operators carry out the cleaning and complete the logbook. The shift supervisor verifies each "
                  "entry. Quality assurance reviews deviations.", BODY),
        Paragraph("4. Procedure", H1), Paragraph("4.1 Safety", H2), Paragraph(SPILL, BODY),
        Paragraph("4.2 Pre-rinse", H2), Paragraph(RINSE.format(t="30 °C and 35 °C" if v2 else "20 °C and 25 °C"), BODY),
        Paragraph("4.3 Cleaning agents", H2), Paragraph("Table 1. Approved cleaning agents", BODY),
        grid(rows, [38, 34, 34, 64]), Spacer(1, 4),
        Paragraph("* Prepare fresh solution every 24 hours.", SMALL),
        Paragraph("4.4 Drying", H2),
        Paragraph("Dry the vessel with filtered air. Inspect all surfaces under white light.", BODY),
        flow_drawing()]
    if v2:
        story += [Paragraph("4.5 Labelling", H2),
                  Paragraph("Attach a green label with the cleaning date, the expiry of the clean status and the "
                            "operator's initials.", BODY)]
    story += [Paragraph("5. Acceptance criteria", H1), Paragraph("Table 2. Residue limits by vessel", BODY),
              grid(log, [18, 50, 50, 52])]
    if not v2:
        story += [Paragraph("6. Temporary measures", H1),
                  Paragraph("Until the new dryer is installed, vessels may be dried overnight at room temperature.", BODY)]
    n = 6 if v2 else 7
    story += [Paragraph(f"{n}. References", H1), Paragraph("QA-SOP-0009 Handling of deviations.", BODY),
              Paragraph(f"{n + 1}. Revision history", H1),
              grid([["Version", "Date", "Change"], ["1", "03 March 2025", "First issue"]]
                   + ([["2", "14 September 2026", "Warmer rinse, labelling added, agent B raised to 1.5 %"]] if v2 else []),
                   [24, 46, 100])]
    return pdf(story, f"Example Pharma Ltd     SOP No: QA-SOP-0142     Version: {version}", "Confidential. Fictional sample")


COA_ROWS = [["Appearance", "White to off-white powder", "White powder"],
            ["Identification (IR)", "Complies with reference", "Complies"],
            ["Assay (HPLC)", "98.0 % - 102.0 %", "99.6 %"],
            ["Water content", "NMT 0.5 %", "0.7 %"],
            ["Total impurities", "NMT 1.0 %", "0.3 %"],
            ["pH", "5.0 to 7.0", "6.2"],
            ["Dissolution (30 min)", "NLT 80 %", "94 %"]]


def coa(meta=None, rows=None, ruled=True, signed=True, status=True, split=False):
    meta = meta or [("Product", "Examplamine Hydrochloride"), ("Batch No", "LOT-4492A"),
                    ("Date of Manufacture", "10 November 2026"), ("Expiry Date", "09 November 2028"),
                    ("Manufacturer", "Example Pharma Ltd"), ("Storage", "Store at 15 °C to 25 °C, protected from light")]
    rows = rows or COA_ROWS
    head = ["Test Parameter", "Specification", "Result"] + (["Status"] if status else [])
    table = [head] + [r + (["PASS"] if status else []) for r in rows]
    if ruled:
        info = Table([[f"{a}:", b] for a, b in meta], colWidths=[46 * mm, 124 * mm], style=TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 10)]))
        results = grid(table, [46, 56, 42, 26] if status else [50, 66, 54])
    else:
        info = KeepTogether([Paragraph(f"{a}: {b}", BODY) for a, b in meta])
        results = plain(table, [46, 58, 40, 26] if status else [52, 66, 52])
    story = [Paragraph("Certificate of Analysis", TITLE), info, Spacer(1, 10),
             Paragraph("1. Analytical results", H1)] + ([PageBreak()] if split else []) + [results, Spacer(1, 10),
             Paragraph("2. Conclusion", H1),
             Paragraph("The batch was tested according to the current specification.", BODY), Spacer(1, 12),
             Signature("Reviewer Signature:", signed)]
    return pdf(story)


def _docx(document):
    document.core_properties.author = "Fictional sample"
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _table(d, rows):
    t = d.add_table(len(rows), len(rows[0]), style="Table Grid")
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            t.cell(i, j).text = value
            if i == 0:
                t.cell(i, j).paragraphs[0].runs[0].bold = True
    return t


def batch_record():
    d = docx.Document()
    d.styles["Normal"].font.size = Pt(10)
    d.sections[0].header.paragraphs[0].text = "Example Pharma Ltd - Batch Manufacturing Record"
    d.add_heading("Batch Manufacturing Record", 0)
    _table(d, [["Product:", "Examplamine Tablets 50 mg"], ["Batch No:", "BMR-2026-0311"],
               ["Batch Size:", "120 kg"], ["Start Date:", "02 December 2026"], ["End Date:", "03 December 2026"],
               ["Line:", "Granulation 2"]])
    d.add_heading("Process steps", 1)
    _table(d, [["Step", "Parameter", "Limit", "Actual", "Performed by", "Checked by"],
               ["1", "Mixing time", "15 ± 2 min", "16 min", "A. Rossi", "M. Weber"],
               ["2", "Granulation temperature", "40 - 50 °C", "47 °C", "A. Rossi", "M. Weber"],
               ["3", "Inlet air temperature", "55 - 65 °C", "71 °C", "A. Rossi", "M. Weber"],
               ["4", "Loss on drying", "NMT 2.5 %", "1.9 %", "A. Rossi", ""],
               ["5", "Blend uniformity (RSD)", "NMT 5.0 %", "2.1 %", "J. Silva", "J. Silva"]])
    d.add_heading("Observations", 1)
    d.add_paragraph("Inlet air temperature rose for four minutes. No deviation number was recorded.")
    d.add_heading("Safety", 1)
    d.add_paragraph(SPILL)
    return _docx(d)


def second_sop():
    d = docx.Document()
    d.add_heading("Cleaning of Mixing Tanks", 0)
    for line in ("Standard Operating Procedure", "SOP No: QA-SOP-0177", "Version: 1", "Effective Date: 20 October 2026",
                 "Next Review Date: 20 October 2028", "Prepared By: Lena Fischer", "Approved By: Tomas Novak"):
        d.add_paragraph(line)
    for heading, text in (("Purpose", "This procedure describes the cleaning of mixing tanks in Building 7."),
                          ("Scope", "It applies to all mixing tanks above 200 litres."),
                          ("Responsibilities", "Operators clean the tanks. Quality assurance reviews the records."),
                          ("Procedure", RINSE.format(t="40 °C and 45 °C")), ("Safety", SPILL),
                          ("References", "QA-SOP-0142 Cleaning of Manufacturing Vessels.")):
        d.add_heading(heading, 1)
        d.add_paragraph(text)
    return _docx(d)


def main(folder=HERE):
    files = {
        "1_SOP_Vessel_Cleaning.pdf": sop(1), "2_CoA_LOT-4492A.pdf": coa(split=True),
        "3_Batch_Record_0311.docx": batch_record(), "4_SOP_Tank_Cleaning.docx": second_sop(),
        "5_CoA_LOT-4510B_scan.pdf": scan(coa(
            [("Product", "Examplamine Hydrochloride"), ("Batch No", "LOT-4510B"),
             ("Date of Manufacture", "21 November 2026"), ("Expiry Date", "20 November 2028"),
             ("Manufacturer", "Example Pharma Ltd")], signed=False), 0.4),
        "6_SOP_Vessel_Cleaning.v2.pdf": sop(2)}
    for name, data in files.items():
        (Path(folder) / name).write_bytes(data)
        print(f"{name}  {len(data) / 1024:.0f} KB")


if __name__ == "__main__":
    main(*sys.argv[1:])
