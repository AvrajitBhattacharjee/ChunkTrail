import csv
import hashlib
import hmac
import io
import json
import sqlite3
import threading
import time
import zipfile
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, HTTPServer

import docx
import make_samples as make
import pytest
from conftest import KEYS, ROOT, Api
from fastapi.testclient import TestClient
from lxml import etree

from chunktrail.background import Inbox
from chunktrail.config import Settings
from chunktrail.main import create_app

SCHEMA = etree.XMLSchema(etree.parse(str(ROOT / "schema" / "document-export-1.0.xsd")))


def note(*lines, title="Memo"):
    d = docx.Document()
    d.add_heading(title, 0)
    for x in lines:
        d.add_paragraph(x)
    return make._docx(d)


def test_roles(api):
    [doc] = api.submit("a.docx", note("Hello world"))
    path = f"/documents/{doc['id']}"
    assert api.client.get("/api/v1/documents").status_code == 401
    assert api("GET", path, "x").status_code == 401
    assert api("GET", path, "v").status_code == 200
    assert api("POST", "/documents", "v", files={"file": ("a.pdf", b"%PDF-")}).status_code == 403
    assert api("POST", f"{path}/decision", "v", json={"approve": True, "comment": "yes"}).status_code == 403
    assert api("GET", "/audit", "r").status_code == 403
    assert api("PUT", "/doctypes/memo", "r", json={"yaml": "a: 1"}).status_code == 403
    assert api("GET", "/session").json()["users"] == []


def test_bad_uploads(api):
    def code(name, data, **form):
        return api("POST", "/documents", files={"file": (name, data)}, data=form).status_code
    assert code("old.doc", b"\xd0\xcf\x11\xe0abc") == 415
    assert code("x.exe", b"MZ...") == 415
    assert code("x.pdf", b"") == 422
    assert code("x.docx", note("a"), metadata="[1]") == 422
    assert code("x.docx", note("a"), doc_type="nope") == 422
    [doc] = api.submit("bad.pdf", b"%PDF-1.4 broken")
    assert doc["status"] == "failed" and "damaged" in doc["error"]
    assert api("GET", f"/documents/{doc['id']}/result").status_code == 409


def test_review_flow(api):
    [doc] = api.submit("coa.pdf", make.coa())
    path = f"/documents/{doc['id']}"
    assert doc["doc_type"] == "coa" and doc["status"] == "needs_review"
    fields = {f["name"]: f for f in doc["fields"]}
    assert fields["ReviewerSignaturePresent"]["value"] == "true"
    water = next(c for c in doc["checks"] if c["label"] == "Water content")
    assert water["status"] == "fail" and "marks it 'PASS'" in water["message"]
    refused = api("POST", f"{path}/decision", json={"approve": True, "comment": "fine"})
    assert refused.status_code == 409
    bad = api("PUT", f"{path}/fields/ExpiryDate", json={"value": "03/04/2027", "reason": "typo"})
    assert bad.status_code == 422
    # A correction re-runs the checks but keeps earlier acceptances.
    api("POST", f"{path}/checks/{water['id']}/accept", json={"reason": "deviation DEV-12"})
    fixed = api("PUT", f"{path}/fields/ExpiryDate", json={"value": "2020-01-01", "reason": "as printed"}).json()
    by_label = {c["label"]: c for c in fixed["checks"]}
    assert by_label["ManufactureDate before ExpiryDate"]["status"] == "fail"
    assert by_label["Water content"]["reason"] == "deviation DEV-12"
    done = api.approve(doc["id"])
    assert done["status"] == "approved"
    assert api("PUT", f"{path}/fields/ExpiryDate", json={"value": "2028-01-01", "reason": "late"}).status_code == 409


@pytest.mark.parametrize("signed", [True, False])
@pytest.mark.parametrize("angle", [None, 0.4, -0.5])
def test_signature(api, signed, angle):
    data = make.coa(signed=signed)
    if angle is not None:
        data = make.scan(data, angle)
    [doc] = api.submit("coa.pdf", data)
    assert {f["name"]: f["value"] for f in doc["fields"]}["ReviewerSignaturePresent"] == str(signed).lower()


def test_package(api):
    a = api.submit("sop.pdf", make.sop(2), metadata='{"ticket": "T-1 <&>"}')[0]
    b = api.submit("record.docx", make.batch_record())[0]
    r = api("POST", "/packages", "v", json={"document_ids": [a["id"], b["id"]], "include_source": True})
    assert r.status_code == 200 and "_batch01.zip" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    root = etree.fromstring(z.read("metadata.xml"))
    listed = {f.get("path"): f.get("sha256") for f in root.iter("File")}
    assert set(z.namelist()) == set(listed) | {"metadata.xml"}
    assert all(hashlib.sha256(z.read(p)).hexdigest() == h for p, h in listed.items())
    assert [e.get("action") for e in root.iter("Event")][0] == "imported"
    for doc in (a, b):
        folder = doc["id"]
        main = etree.fromstring(z.read(f"{folder}/{folder}_extracted.xml"))
        SCHEMA.assertValid(main)
        for attr in ("href", "assetRef"):       # every pointer leads to a file
            for ref in main.xpath(f"//@{attr}"):
                assert f"{folder}/{ref}" in listed
    assert z.read(f"{a['id']}/{a['id']}_source.pdf") == make.sop(2)
    names = [n for n in z.namelist() if n.endswith(".png")]
    assert f"{a['id']}/assets/table_p2_01.png" in names
    assert all(z.read(n).startswith(b"\x89PNG") for n in names)
    from PIL import Image
    picture = Image.open(io.BytesIO(z.read(f"{a['id']}/assets/table_p2_01.png")))
    assert picture.height > 842 * 2             # taller than one page: both parts are there
    # The original is left out unless it is asked for; without pictures no pointer may dangle.
    lean = zipfile.ZipFile(io.BytesIO(api("GET", f"/documents/{a['id']}/package", "v").content))
    assert not any("source" in n for n in lean.namelist()) and any(n.endswith(".png") for n in lean.namelist())
    text = zipfile.ZipFile(io.BytesIO(api("GET", f"/documents/{a['id']}/package?include_images=false", "v").content))
    main = etree.fromstring(text.read(f"{a['id']}/{a['id']}_extracted.xml"))
    SCHEMA.assertValid(main)
    assert not main.xpath("//@assetRef") and {n.rsplit(".", 1)[-1] for n in text.namelist()} == {"xml"}


def test_exports(api):
    [doc] = api.submit("coa.pdf", make.coa())
    path = f"/documents/{doc['id']}"
    got = {f: api("GET", f"{path}/export?format={f}", "v").content for f in ("json", "jsonl", "csv", "xml", "dita")}
    SCHEMA.assertValid(etree.fromstring(got["xml"]))
    result = json.loads(got["json"])
    batch = next(f for f in result["fields"] if f["name"] == "BatchNumber")
    assert batch["value"] == "LOT-4492A" and batch["page"] == 1
    # The box covers just this value: check it against the text in the PDF.
    import pdfplumber
    with pdfplumber.open(io.BytesIO(make.coa())) as pdf:
        box = tuple(map(float, batch["bbox"].split(",")))
        assert pdf.pages[0].crop(box).extract_text() == "LOT-4492A"
    water = next(c for c in doc["checks"] if c["label"] == "Water content")
    assert water["box"][3] - water["box"][1] < 0.05
    rows = list(csv.reader(io.StringIO(got["csv"].decode("utf-8-sig"))))
    assert ["Assay (HPLC)", "98.0 % - 102.0 %", "99.6 %", "PASS"] in rows
    dita = etree.fromstring(got["dita"])
    assert len(dita.findall(".//strow")) >= 7
    for topic in dita.iter("topic"):            # a body never follows a nested topic
        tags = [x.tag for x in topic]
        assert "body" not in tags or "topic" not in tags or tags.index("body") < tags.index("topic")
    assert api("GET", f"{path}/export?format=exe").status_code == 422


def test_csv_does_not_run_formulas(api):
    [doc] = api.submit("m.docx", note("Remark: =HYPERLINK(1)", "Shift: -5 %"))
    text = api("GET", f"/documents/{doc['id']}/export?format=csv").text
    assert "'=HYPERLINK(1)" in text and ",-5 %," in text


def test_update_changes_search_and_ids(api):
    [v1] = api.submit("sop.pdf", make.sop(1), external_id="SOP-142")
    api.approve(v1["id"])
    [v2] = api.submit("renamed.pdf", make.sop(2), external_id="SOP-142")
    assert v2["version"] == 2
    ch = api("GET", f"/documents/{v2['id']}/changes", "v").json()
    assert ch["previous_document_id"] == v1["id"] and ch["unchanged"] >= 5
    rinse = next(c for c in ch["upsert"] if "4.2 Pre-rinse" in c["path"])
    assert rinse["change"] == "changed" and rinse["stable_id"].startswith(v1["id"])
    assert ["removed", "20"] in rinse["diff"] and ["added", "30"] in rinse["diff"]
    assert any(c["change"] == "new" and "4.5 Labelling" in c["path"] for c in ch["upsert"])
    assert any("dryer" in c["text"] for c in ch["delete"])

    def versions(q, **kw):
        return [(r["external_id"], r["version"]) for r in api("GET", "/search", params={"q": q, **kw}).json()["results"]]
    assert versions("rinse water temperature")[0] == ("SOP-142", 2)
    assert versions("dryer overnight") == []                    # removed in version 2
    assert versions("dryer overnight", approved_only=True) == [("SOP-142", 1)]
    api.approve(v2["id"])
    assert versions("dryer overnight", approved_only=True) == []
    assert api("GET", f"/documents/{v1['id']}").json()["status"] == "superseded"
    # The same file again is not a new version.
    again = api.submit("sop.pdf", make.sop(2), external_id="SOP-142", wait=False)[0]
    assert again["id"] == v2["id"] and again["already_known"]
    assert api("POST", f"/documents/{v2['id']}/withdraw", "a", json={"reason": "obsolete"}).status_code == 200
    assert versions("rinse water") == []
    kinds = [e["type"] for e in api("GET", "/events").json()["events"]]
    assert kinds == ["document.processed", "document.approved", "document.processed", "document.superseded",
                     "document.approved", "document.withdrawn", "document.withdrawn"]


def test_duplicates_across_documents(api):
    [a] = api.submit("sop.pdf", make.sop(1))
    [b] = api.submit("tank.docx", make.second_sop())
    found = [c for c in api("GET", f"/documents/{b['id']}/chunks").json()["chunks"] if c["duplicate"]]
    assert {(c["duplicate"]["document_id"], c["duplicate"]["score"] == 1) for c in found} == {
        (a["id"], True), (a["id"], False)}


def test_search_input_is_safe(api):
    api.submit("m.docx", note("The quick \"brown\" fox"))
    for q in ('"', "fox OR", "NEAR(", "brown*", "-fox", "a:b"):
        assert api("GET", "/search", params={"q": q}).status_code in (200, 422)
    assert api("GET", "/search", params={"q": "brown fox"}).json()["results"]


def test_custom_type_for_other_data(api):
    spec = ("label: Calibration certificate\nmatch: {calibration certificate: 6}\n"
            "fields:\n  Instrument: {labels: [Instrument ID], required: true}\n"
            "  DueDate: {labels: [Next Due], type: date}\n"
            "checks:\n  - {type: limits, limit: [tolerance], result: [reading]}\n")
    assert api("PUT", "/doctypes/calibration", "a", json={"yaml": spec}).status_code == 200
    d = docx.Document()
    d.add_heading("Calibration Certificate", 0)
    for x in ("Instrument ID: BAL-07", "Next Due: 1 March 2027", "Room: 12"):
        d.add_paragraph(x)
    make._table(d, [["Point", "Tolerance", "Reading"], ["1", "10 ± 0.1 g", "10.05 g"], ["2", "50 ± 0.1 g", "50.3 g"]])
    [doc] = api.submit("cal.docx", make._docx(d))
    assert doc["doc_type"] == "calibration"
    assert {f["name"]: f["value"] for f in doc["fields"]} == {"Instrument": "BAL-07", "DueDate": "2027-03-01"}
    assert [e["label"] for e in doc["extra"]] == ["Room"]
    assert [c["label"] for c in doc["checks"] if c["status"] == "fail"] == ["2"]
    assert api("PUT", "/doctypes/calibration", "a", json={"yaml": "match: ["}).status_code == 422


def test_email_import(api):
    m = EmailMessage()
    m["Subject"], m["From"] = "CoA", "lab@example.com"
    m.set_content("attached")
    m.add_attachment(make.coa(), maintype="application", subtype="pdf", filename="../../coa.pdf")
    m.add_attachment(b"MZ", maintype="application", subtype="octet-stream", filename="run.exe")
    r = api("POST", "/documents", files={"file": ("mail.eml", m.as_bytes())}).json()
    assert [d["filename"] for d in r["documents"]] == ["coa.pdf"] and r["skipped"][0]["filename"] == "run.exe"
    assert api.wait(r["documents"][0]["id"])["meta"]["email_subject"] == "CoA"


def test_folder_import(api, tmp_path):
    box = Inbox(api.client.app.state.service, tmp_path / "in")
    (tmp_path / "in" / "coa.pdf").write_bytes(make.coa())
    (tmp_path / "in" / "junk.xlsx").write_text("x")
    box.tick()
    assert api("GET", "/documents").json()["documents"] == []    # may still be copying
    box.tick()
    assert [d["filename"] for d in api("GET", "/documents").json()["documents"]] == ["coa.pdf"]
    assert len(list((tmp_path / "in" / "done").iterdir())) == len(list((tmp_path / "in" / "rejected").iterdir())) == 1


def test_audit_detects_tampering(api, tmp_path):
    api.submit("m.docx", note("Hello"))
    assert api("GET", "/audit", "a").json()["verification"]["ok"]
    db = sqlite3.connect(tmp_path / "chunktrail.db")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE audit SET actor='x' WHERE seq=1")
    db.execute("DROP TRIGGER audit_no_update")
    db.execute("UPDATE audit SET actor='x' WHERE seq=1")
    db.commit()
    db.close()
    assert api("GET", "/audit", "a").json()["verification"] == {
        "ok": False, "entries": 1, "broken_at": 1, "head": None}


def test_webhook_retries_and_signs(tmp_path):
    got = []

    class Hook(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.headers["X-ChunkTrail-Signature"], body))
            self.send_response(500 if len(got) == 1 else 200)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cfg = Settings(data_dir=tmp_path, review="always", keys=KEYS, webhook_secret="s3",
                   webhook_url=f"http://127.0.0.1:{server.server_port}/")
    with TestClient(create_app(cfg)) as client:
        api = Api(client)
        api.submit("m.docx", note("Hello"))
        store = client.app.state.service.store
        for _ in range(100):
            if len(got) == 1:
                with store.tx() as db:              # do not wait for the real delay
                    db.execute("UPDATE events SET next_try=0")
            if store.one("SELECT 1 AS ok FROM events WHERE delivered_at IS NOT NULL"):
                break
            time.sleep(0.1)
    server.shutdown()
    assert len(got) == 2
    sign, body = got[1]
    assert sign == "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    assert json.loads(body)["type"] == "document.processed"


def test_restart_finishes_waiting_work(tmp_path):
    cfg = Settings(data_dir=tmp_path, review="always", keys=KEYS)
    app = create_app(cfg)                           # never started: work stays queued
    app.state.service.submit("m.docx", note("Hello"), "rita")
    with TestClient(create_app(cfg)) as client:
        assert Api(client).wait("DOC_00001")["status"] == "needs_review"


def test_rate_limit(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path, review="always", keys=KEYS, requests_per_minute=3))) as client:
        codes = [Api(client)("GET", "/me").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_changes_since_an_older_version(api):
    """An index of approved documents skips a version that was never approved."""
    texts = [("First paragraph stays the same always.", "Set the oven to 100 degrees for ten minutes."),
             ("First paragraph stays the same always.", "Set the oven to 120 degrees for ten minutes."),
             ("First paragraph stays the same always.", "Set the oven to 120 degrees for ten minutes.")]
    ids = []
    for n, (a, b) in enumerate(texts):
        d = docx.Document()
        for head, text in (("One", a), ("Two", b), ("Three", f"Note number {n} for the reader of this page.")):
            d.add_heading(head, 1)
            d.add_paragraph(text)
        ids.append(api.submit("m.docx", make._docx(d), external_id="M")[0]["id"])
    step = api("GET", f"/documents/{ids[2]}/changes").json()
    whole = api("GET", f"/documents/{ids[2]}/changes?since={ids[0]}").json()
    assert [c["path"] for c in step["upsert"]] == [["Three"]]
    assert [c["path"] for c in whole["upsert"]] == [["Two"], ["Three"]]
    assert {c["change"] for c in whole["upsert"]} == {"changed"} and whole["delete"] == []
    assert api("GET", f"/documents/{ids[0]}/changes?since={ids[2]}").status_code == 422


def test_rerun_is_announced(api):
    [doc] = api.submit("m.docx", note("Hello world"))
    assert api("POST", f"/documents/{doc['id']}/rerun", json={"doc_type": "sop"}).status_code == 202
    assert api.wait(doc["id"])["doc_type"] == "sop"
    assert [e["rerun"] for e in api("GET", "/events").json()["events"]] == [False, True]


def test_value_points_at_its_table_cell_not_the_page_header(api):
    doc = api.submit("sop.pdf", make.sop(1))[0]
    field = next(f for f in api("GET", f"/documents/{doc['id']}").json()["fields"] if f["name"] == "DocumentNumber")
    assert field["where"] == "table" and field["box"][1] > 0.1


def test_text_file_goes_through_the_whole_pipeline(api):
    doc = api.submit("notes.txt", b"SITE VISIT NOTES\n\nThe cold room alarm went off twice.\n\nContact: J. Doe\n")[0]
    full = api("GET", f"/documents/{doc['id']}").json()
    assert full["doc_type"] == "general" and full["title"] == "SITE VISIT NOTES" and full["pages"] in (0, None)
    assert api("GET", "/search?q=cold+room+alarm").json()["results"][0]["document_id"] == doc["id"]
    names = zipfile.ZipFile(io.BytesIO(api("GET", f"/documents/{doc['id']}/package?include_source=true").content)).namelist()
    assert f"{doc['id']}/{doc['id']}_source.txt" in names
