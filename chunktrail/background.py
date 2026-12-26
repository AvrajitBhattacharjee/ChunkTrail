"""Folder import and webhook delivery."""

import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.request
from pathlib import Path

from .service import ServiceError
from .store import now

log = logging.getLogger("chunktrail")


class Loop:
    def __init__(self, seconds):
        self.seconds, self.stopping = seconds, threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopping.set()

    def _run(self):
        while not self.stopping.wait(self.seconds):
            try:
                self.tick()
            except Exception:
                log.exception("%s failed", type(self).__name__)


class Inbox(Loop):
    """Import files dropped into a folder, once their size has stopped changing."""

    def __init__(self, service, folder, seconds=3):
        super().__init__(seconds)
        self.svc, self.folder, self.sizes = service, Path(folder), {}
        for sub in ("done", "rejected"):
            (self.folder / sub).mkdir(parents=True, exist_ok=True)

    def tick(self):
        files = [p for p in self.folder.iterdir() if p.is_file() and not p.name.startswith((".", "~"))]
        sizes = {p: p.stat().st_size for p in files}
        for path, size in sizes.items():
            if self.sizes.get(path) != size:
                continue
            target = "done"
            try:
                self.svc.submit(path.name, path.read_bytes(), "folder import", channel="folder")
            except PermissionError:
                continue                # still open in another program
            except ServiceError as exc:
                target = "rejected"
                log.warning("%s rejected: %s", path.name, exc.message)
            path.replace(self.folder / target / f"{int(time.time() * 1000)}_{path.name}")
        self.sizes = sizes


class Webhook(Loop):
    """Send events in order of age, signed, with growing delays between retries."""

    def __init__(self, service, settings, seconds=2):
        super().__init__(seconds)
        self.svc, self.cfg = service, settings

    def tick(self):
        due = self.svc.store.all(
            "SELECT * FROM events WHERE delivered_at IS NULL AND attempts<? AND next_try<=? "
            "ORDER BY seq LIMIT 20", self.cfg.webhook_attempts, time.time())
        for e in due:
            body = json.dumps(public_event(e), ensure_ascii=False).encode()
            sign = hmac.new(self.cfg.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
            request = urllib.request.Request(self.cfg.webhook_url, body, {
                "Content-Type": "application/json", "X-ChunkTrail-Signature": f"sha256={sign}",
                "X-ChunkTrail-Event": str(e["seq"])})
            try:
                with urllib.request.urlopen(request, timeout=10):
                    ok = True
            except OSError as exc:
                ok = False
                log.warning("webhook event %s failed: %s", e["seq"], exc)
            with self.svc.store.tx() as db:
                if ok:
                    db.execute("UPDATE events SET delivered_at=?, attempts=attempts+1 WHERE seq=?",
                               (now(), e["seq"]))
                else:
                    db.execute("UPDATE events SET attempts=attempts+1, next_try=? WHERE seq=?",
                               (time.time() + 5 * 3 ** e["attempts"], e["seq"]))


def public_event(e):
    return {"seq": e["seq"], "type": e["type"], "at": e["at"], "document_id": e["doc_id"],
            **e["payload"]}
