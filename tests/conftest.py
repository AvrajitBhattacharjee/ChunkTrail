import os
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "samples")]

os.environ["CHUNKTRAIL_ENV_FILE"] = str(ROOT / "tests" / "no.env")    # never the settings of this computer

from chunktrail.config import Settings  # noqa: E402
from chunktrail.main import create_app  # noqa: E402

KEYS = "vic:viewer:kv,rita:reviewer:kr,ada:admin:ka"


class Api:
    def __init__(self, client):
        self.client = client

    def __call__(self, method, path, role="r", **kw):
        return self.client.request(method, f"/api/v1{path}", headers={"X-API-Key": f"k{role}"}, **kw)

    def submit(self, name, data, wait=True, **form):
        r = self("POST", "/documents", files={"file": (name, data)}, data=form)
        assert r.status_code == 202, r.text
        docs = r.json()["documents"]
        return [self.wait(d["id"]) for d in docs] if wait else docs

    def wait(self, doc_id):
        for _ in range(600):
            d = self("GET", f"/documents/{doc_id}").json()
            if d["status"] not in ("queued", "processing"):
                return d
            time.sleep(0.05)
        raise AssertionError("processing did not finish")

    def approve(self, doc_id):
        for c in self("GET", f"/documents/{doc_id}").json()["checks"]:
            if c["status"] != "pass" and c["severity"] == "error" and not c["accepted_by"]:
                r = self("POST", f"/documents/{doc_id}/checks/{c['id']}/accept", json={"reason": "seen on page"})
                assert r.status_code == 200, r.text
        r = self("POST", f"/documents/{doc_id}/decision", json={"approve": True, "comment": "checked"})
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def api(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path, keys=KEYS, review="always"))) as client:
        yield Api(client)


@pytest.fixture
def auto(tmp_path):
    """The default: documents that pass every check are approved by rule."""
    with TestClient(create_app(Settings(data_dir=tmp_path / "server", keys=KEYS, review="exceptions"))) as client:
        yield Api(client)
