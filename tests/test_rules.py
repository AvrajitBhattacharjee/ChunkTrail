import re
from collections import Counter

import docx
import make_samples as make
import pytest

from chunktrail import parsing
from chunktrail.config import ConfigError, check_type, load_doctypes
from chunktrail.pipeline.chunk import build_chunks, coverage
from chunktrail.pipeline.dedupe import THRESHOLD, bands, match_versions, similarity, word_diff
from chunktrail.pipeline.extract import extract, parse_date
from chunktrail.pipeline.limits import check_limit

CONFIG = load_doctypes()


@pytest.mark.parametrize("spec,result,expected", [
    ("98.0 % - 102.0 %", "99.6 %", True), ("98.0–102.0%", "97.9%", False), ("5.0 to 7.0", "7.0", True),
    ("NMT 0.5 %", "0.7 %", False), ("NMT 0.5%", "0.5%", True), ("not more than 10 ppm", "11 ppm", False),
    ("NLT 80 %", "79.9 %", False), ("≥ 95", "95", True), ("< 5", "5", False), ("> 5", "5.1", True),
    ("15 ± 2 min", "18 min", False), ("15 ± 2 min", "17 min", True), ("NMT 0.10 %", "< 0.05 %", True),
    ("NLT 95.0 % and NMT 105.0 %", "106 %", False), ("-20 to -10 °C", "-15 °C", True),
    ("-20 to -10 °C", "-25 °C", False), ("NMT 1,000 CFU/g", "900 CFU/g", True), ("NMT 0,5 %", "0,6 %", False),
    ("Complies", "Complies", True), ("Complies with reference", "Does not comply", False),
    ("Absent", "Present", False), ("Sterile", "Pass", True), ("NMT 0.5 %", "", False), ("NMT 0.5 %", "N/A", False),
    # A person has to decide these.
    ("White to off-white powder", "White powder", None), ("NMT 0.5 %", "5 mg", None),
    ("NMT 10^3 CFU/g", "200 CFU/g", None), ("NLT 80 %", "< 90 %", None), ("NMT 0.5 %", "0.3 % / 0.6 %", None),
    ("NMT 0.10 %", "< 0.5 %", None), ("100 mg ± 5 %", "104 mg", None), ("Sterile", "No growth", None),
])
def test_limits(spec, result, expected):
    assert check_limit(spec, result)[0] is expected


@pytest.mark.parametrize("text,expected", [
    ("2026-11-10", "2026-11-10"), ("10 November 2026", "2026-11-10"), ("10-Nov-2026", "2026-11-10"),
    ("November 10, 2026", "2026-11-10"), ("10November2026", "2026-11-10"), ("25/12/2026", "2026-12-25"),
    ("03/04/2026", None), ("31 February 2026", None), ("soon", None)])
def test_dates(text, expected):
    assert parse_date(text)[0] == expected


def run(data, kind, doc_type):
    parsed = parsing.parse(data, kind)
    title, chunks = build_chunks(parsed, CONFIG)
    fields, extra = extract(parsed, doc_type, CONFIG)
    return parsed, title, chunks, {f["name"]: f for f in fields}, extra


def test_pdf_structure_is_kept():
    parsed, title, chunks, fields, _ = run(make.sop(1), "pdf", "sop")
    assert title == "Cleaning of Manufacturing Vessels"
    paths = [c["path"][-1] for c in chunks if c["path"]]
    assert "4.2 Pre-rinse" in paths and "8. Revision history" in paths
    agents = next(c for c in chunks if c["caption"].startswith("Table 1"))
    assert agents["rows"][2] == ["CleanPro B", "1.0 %", "15 min", "Stainless steel vessels"]
    assert agents["notes"] == ["* Prepare fresh solution every 24 hours."]
    # A table over two pages becomes one table with one header.
    log = next(c for c in chunks if c["caption"].startswith("Table 2"))
    assert (log["page_start"], log["page_end"], len(log["rows"])) == (2, 3, 47)
    assert [r[0] for r in log["rows"][1:]] == [str(i) for i in range(1, 47)]
    assert coverage(parsed, title, chunks) == (1.0, [])
    assert any(c["kind"] == "image" for c in chunks)
    assert not any("Confidential" in c["text"] for c in chunks)


def test_coverage_reports_lost_text():
    parsed, title, chunks, *_ = run(make.sop(1), "pdf", "sop")
    share, missing = coverage(parsed, title, [c for c in chunks if "gloves" not in c["text"]])
    assert share < 1 and "gloves" in missing


def test_unknown_labels_are_returned():
    *_, extra = run(make.coa(), "pdf", "coa")
    assert {"Storage": "Store at 15 °C to 25 °C, protected from light"}.items() <= {
        e["label"]: e["value"] for e in extra}.items()


def test_conflicting_values_are_reported():
    d = docx.Document()
    for line in ("Certificate of Analysis", "Batch No: A-100", "Some text.", "Batch No: A-101"):
        d.add_paragraph(line)
    *_, fields, _ = run(make._docx(d), "docx", "coa")
    assert fields["BatchNumber"]["conflict"] == ["A-100", "A-101"]


def test_word_hidden_corners():
    d = docx.Document()
    d.add_heading("Report", 0)
    p = d.add_paragraph("Kept text ")
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    from docx.oxml import parse_xml
    p._p.append(parse_xml(f'<w:ins {ns} w:id="1" w:author="a"><w:r><w:t>inserted</w:t></w:r></w:ins>'))
    p._p.append(parse_xml(f'<w:del {ns} w:id="2" w:author="a"><w:r><w:delText>deleted</w:delText></w:r></w:del>'))
    d.element.body.insert(2, parse_xml(
        f"<w:sdt {ns}><w:sdtContent><w:p><w:r><w:t>control</w:t></w:r></w:p></w:sdtContent></w:sdt>"))
    t = d.add_table(3, 2, style="Table Grid")
    t.cell(0, 0).text, t.cell(0, 1).text = "Name", "Value"
    t.cell(1, 0).merge(t.cell(2, 0)).text = "Merged"
    t.cell(1, 1).text, t.cell(2, 1).text = "one", "two"
    parsed, title, chunks, *_ = run(make._docx(d), "docx", "sop")
    text = " ".join(c["text"] for c in chunks)
    assert "inserted" in text and "control" in text and "deleted" not in text
    rows = next(c["rows"] for c in chunks if c["rows"])
    assert rows[1:] == [["Merged", "one"], ["Merged", "two"]]
    assert coverage(parsed, title, chunks)[0] == 1.0


def test_long_sections_are_split_without_loss():
    d = docx.Document()
    d.add_heading("Long", 1)
    text = " ".join(f"Sentence number {i} explains one more detail." for i in range(200))
    d.add_paragraph(text)
    _, _, chunks, *_ = run(make._docx(d), "docx", "sop")
    assert len(chunks) > 3 and max(c["words"] for c in chunks) <= 300
    assert Counter(" ".join(c["text"] for c in chunks).split()) == Counter(text.split())


def test_near_duplicates_show_the_difference():
    a, b = make.RINSE.format(t="20 °C and 25 °C"), make.RINSE.format(t="40 °C and 45 °C")
    assert set(bands(a)) & set(bands(b)) and THRESHOLD <= similarity(a, b) < 1
    assert [t for op, t in word_diff(a, b) if op != "same"] == ["20", "40", "25", "45"]


def test_versions_keep_ids():
    def c(i, text, path):
        import hashlib
        return {"seq": i, "stable_id": f"s{i}", "kind": "text", "text": text, "path": path,
                "hash": hashlib.sha256(text.encode()).hexdigest()}
    old = [c(1, "alpha beta gamma delta", ["A"]), c(2, "rinse at 20 degrees for five minutes", ["B"]),
           c(3, "this one goes away entirely", ["C"])]
    new = [c(1, "a brand new opening paragraph here", ["X"]), c(2, "alpha beta gamma delta", ["A"]),
           c(3, "rinse at 30 degrees for five minutes", ["B"])]
    found, gone = match_versions(old, new)
    assert found == {2: ("s1", "unchanged"), 3: ("s2", "changed")}
    assert [g["stable_id"] for g in gone] == ["s3"]


@pytest.mark.parametrize("spec", [
    {}, {"match": {"x": "high"}}, {"match": {"x": 1}, "fields": {"A": {"labels": []}}},
    {"match": {"x": 1}, "fields": {"A": {"labels": ["a"], "pattern": "("}}},
    {"match": {"x": 1}, "checks": [{"type": "not_past", "field": "Nope"}]}])
def test_bad_document_types_are_refused(spec):
    with pytest.raises(ConfigError):
        check_type("thing", spec)


def test_scan_without_ocr_is_reported(monkeypatch):
    monkeypatch.setenv("CHUNKTRAIL_OCR", "off")
    parsed = parsing.parse(make.scan(make.coa()), "pdf")
    assert parsed.unread_pages == [1] and re.search("not read", parsed.warnings[0])


def test_damaged_files():
    for data, kind in ((b"%PDF-1.4 nonsense", "pdf"), (b"PK\x03\x04word/", "docx")):
        with pytest.raises(parsing.ParseError):
            parsing.parse(data, kind)
