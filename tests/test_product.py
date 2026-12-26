"""Approval by rule, and a calling app that lives on the ZIP package."""

import array
import importlib.util
import io
import time

import make_samples as make
import pytest
from conftest import ROOT


@pytest.fixture
def rag(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_STORE", str(tmp_path / "rag"))
    for name in ("AZURE_OPENAI_EMBEDDING_MODEL", "AZURE_OPENAI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    spec = importlib.util.spec_from_file_location("rag", ROOT / "examples" / "rag.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def settled(api, doc_id):
    """Approval by rule follows a moment after processing."""
    for _ in range(40):
        doc = api("GET", f"/documents/{doc_id}").json()
        if doc["status"] == "approved":
            break
        time.sleep(0.05)
    return doc


def test_clean_documents_need_no_person_and_exceptions_do(auto):
    clean = settled(auto, auto.submit("sop.pdf", make.sop(2))[0]["id"])
    assert (clean["status"], clean["decided_by"]) == ("approved", "automatic rule")
    failing = settled(auto, auto.submit("coa.pdf", make.coa())[0]["id"])
    assert failing["status"] == "needs_review" and failing["decided_by"] is None
    types = [e["type"] for e in auto("GET", "/events").json()["events"] if e["document_id"] == clean["id"]]
    assert types == ["document.processed", "document.approved"]
    entry = next(e for e in auto("GET", "/audit", role="a").json()["entries"] if e["action"] == "approved")
    assert entry["actor"] == "automatic rule"


def test_an_automatic_approval_can_be_reopened(auto):
    doc = settled(auto, auto.submit("n.txt", b"CLEANING NOTE\n\nRinse at 20 degrees.\n")[0]["id"])
    path = f"/documents/{doc['id']}/reopen"
    assert auto("POST", path, role="v", json={"reason": "x"}).status_code == 403
    again = auto("POST", path, json={"reason": "wrong value"}).json()
    assert again["status"] == "needs_review" and again["decided_by"] is None
    assert auto("POST", path, json={"reason": "twice"}).status_code == 409
    assert auto.approve(doc["id"])["decided_by"] == "rita"
    types = [e["type"] for e in auto("GET", "/events").json()["events"]]
    assert types[-2:] == ["document.reopened", "document.approved"]


def test_a_type_can_always_ask_for_a_person(auto):
    spec = next(t for t in auto("GET", "/doctypes").json()["types"] if t["name"] == "sop")["yaml"]
    bad = auto("PUT", "/doctypes/sop", role="a", json={"yaml": "review: sometimes\n" + spec})
    assert bad.status_code == 422 and "review" in bad.json()["detail"]
    assert auto("PUT", "/doctypes/sop", role="a", json={"yaml": "review: always\n" + spec}).status_code == 200
    assert settled(auto, auto.submit("sop.pdf", make.sop(2))[0]["id"])["status"] == "needs_review"


def test_new_version_approved_by_rule_replaces_the_old_one(auto):
    first = settled(auto, auto.submit("a.txt", b"CLEANING NOTE\n\nRinse at 20 degrees.\n", external_id="N1")[0]["id"])
    second = settled(auto, auto.submit("a.txt", b"CLEANING NOTE\n\nRinse at 30 degrees.\n", external_id="N1")[0]["id"])
    assert second["status"] == "approved"
    assert auto("GET", f"/documents/{first['id']}").json()["status"] == "superseded"


def test_package_feeds_a_retrieval_store(auto, rag, monkeypatch, capsys):
    monkeypatch.setattr(rag, "get", lambda path: io.BytesIO(auto.client.get(path, headers={"X-API-Key": "kv"}).content))
    calls = []
    monkeypatch.setenv("AZURE_OPENAI_EMBEDDING_MODEL", "model-1")

    def embed(texts):                           # counts passages; a question gets no vector
        if len(texts) == 1 and "\n" not in texts[0]:
            return [None]
        calls.append(len(texts))
        return [array.array("f", [1, 0]).tobytes()] * len(texts)
    monkeypatch.setattr(rag, "embed", embed)
    db = rag.store()
    settled(auto, auto.submit("sop.pdf", make.sop(1), external_id="SOP-142")[0]["id"])
    first = auto("GET", "/documents").json()["documents"][0]
    if first["status"] != "approved":           # its review date can lie in the past
        auto.approve(first["id"])
    rag.sync(db)
    rag.add_vectors(db)
    best = rag.find(db, "How warm must the rinse water be?")[0]
    assert "between 20 °C and 25 °C" in best["text"] and best["page"] == 1 and best["bbox"]
    table = next(p for p in rag.find(db, "contact time of CleanPro B") if p["kind"] == "table")
    assert "Agent: CleanPro B; Concentration: 1.0 %" in table["text"]
    assert open(table["picture"], "rb").read(4) == b"\x89PNG"
    values = db.execute("SELECT text FROM passages WHERE kind='values'").fetchone()["text"]
    assert "DocumentNumber: QA-SOP-0142" in values
    count = calls[0]
    calls.clear()
    rag.add_vectors(db)
    assert not calls                            # nothing is embedded twice
    monkeypatch.setenv("AZURE_OPENAI_EMBEDDING_MODEL", "model-2")
    rag.add_vectors(db)
    assert sum(calls) == count                  # another model: every passage again

    second = settled(auto, auto.submit("sop.pdf", make.sop(2), external_id="SOP-142")[0]["id"])
    assert second["status"] == "approved"
    calls.clear()
    rag.sync(db)
    rag.add_vectors(db)
    assert 0 < sum(calls) < count                     # only changed passages are processed again
    found = " ".join(p["text"] for p in rag.find(db, "rinse water temperature"))
    assert "between 30 °C and 35 °C" in found and "25 °C" not in found
    answer, used = rag.ask(db, "rinse water temperature")
    message = rag.prompt("rinse water temperature", used)[1]["content"]
    assert answer.startswith("No AI service") and "[1] sop.pdf, version 2, page 1" in message

    auto("POST", f"/documents/{second['id']}/withdraw", role="a", json={"reason": "obsolete"})
    rag.sync(db)
    assert rag.find(db, "rinse water temperature") == []


def test_app_starts_without_any_settings(tmp_path, monkeypatch):
    """The way uvicorn starts it: everything comes from the environment."""
    from fastapi.testclient import TestClient

    from chunktrail.main import create_app
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CHUNKTRAIL_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CHUNKTRAIL_KEYS", "a:admin:k")
    monkeypatch.delenv("CHUNKTRAIL_REVIEW", raising=False)
    with TestClient(create_app()) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/v1/session").json()["review"] == "exceptions"
    assert (tmp_path / "data").exists()         # not the user's own data folder


def test_figures_are_sent_small_and_drawings_exact(tmp_path):
    import random

    from PIL import Image, ImageChops, ImageDraw

    from chunktrail.export import _smaller
    rng = random.Random(1)
    photo = Image.effect_noise((400, 300), 60).convert("RGB")
    photo.putpixel((0, 0), (rng.randrange(255), 3, 9))
    photo = Image.merge("RGB", (photo.getchannel(0), photo.getchannel(1).rotate(90), photo.getchannel(2).rotate(180)))
    drawing = Image.new("RGB", (1500, 1500), "white")
    pen = ImageDraw.Draw(drawing)
    for _ in range(900):
        pen.line([rng.randrange(1500) for _ in range(4)], fill=rng.choice(["#123456", "#aa0000", "black"]))
    for name, image in (("photo", photo), ("drawing", drawing)):
        path = tmp_path / f"{name}.png"
        image.save(path)
        kind, data = _smaller(path)
        assert len(data) <= path.stat().st_size
        if name == "photo":
            assert kind == "jpg"
        else:
            assert kind == "png"
            assert ImageChops.difference(Image.open(io.BytesIO(data)).convert("RGB"), image).getbbox() is None
