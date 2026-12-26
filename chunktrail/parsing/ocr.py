"""Optional OCR for scanned pages.

Uses RapidOCR (Apache-2.0), which runs small neural networks locally. No data
leaves the machine. Without the add-on installed, scanned pages are reported
as unread instead of being silently skipped.
"""

import importlib.util
import os
import threading

from .layout import Word

THREADS = int(os.getenv("CHUNKTRAIL_OCR_THREADS", max(1, min(4, (os.cpu_count() or 2) // 3))))
_engine = None
_lock = threading.Lock()


def available() -> bool:
    return (os.getenv("CHUNKTRAIL_OCR", "on") != "off"
            and importlib.util.find_spec("rapidocr") is not None
            and importlib.util.find_spec("onnxruntime") is not None)


def _run(image):
    global _engine
    with _lock:
        if _engine is None:
            from rapidocr import RapidOCR
            # The rotation step turns short values upside down (99.6 -> 9.66).
            _engine = RapidOCR(params={
                "Global.use_cls": False,
                "EngineConfig.onnxruntime.intra_op_num_threads": THREADS})
        return _engine(image)


def _cells(gray):
    """Find the cells of ruled tables from the lines in the page image."""
    import cv2
    cv2.setNumThreads(THREADS)
    h, w = gray.shape
    ink = cv2.adaptiveThreshold(255 - gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                cv2.THRESH_BINARY, 25, -10)
    horizontal = cv2.morphologyEx(
        ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (w // 25, 1)))
    vertical = cv2.morphologyEx(
        ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, h // 90)))
    grid = cv2.dilate(cv2.bitwise_or(horizontal, vertical),
                      cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    # Each table is one connected set of lines; its holes are the cells.
    contours, tree = cv2.findContours(grid, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    tables = {}
    for i, contour in enumerate(contours):
        parent = tree[0][i][3]
        if parent < 0:
            continue
        x, y, cw, ch = cv2.boundingRect(contour)
        if cw > w * 0.015 and ch > h * 0.006:
            tables.setdefault(parent, []).append((x, y, x + cw, y + ch))
    return [c for c in tables.values() if len(c) >= 4]


def _starts(values, tolerance):
    out = []
    for v in sorted(values):
        if not out or v - out[-1] > tolerance:
            out.append(v)
    return out


def read_page(image, scale):
    """Return (words, tables) in points; a table is (rows, box, confidences, cell boxes)."""
    import numpy as np
    array = np.array(image)
    result = _run(array[:, :, ::-1].copy())
    found = []
    if result.boxes is not None:
        for box, text, score in zip(result.boxes, result.txts, result.scores):
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            height = max(ys) - min(ys)
            found.append(Word(text.strip(), float(min(xs)), float(min(ys)),
                              float(max(xs)), float(max(ys)), float(height) * 0.75,
                              conf=min(float(score), 0.999)))
    found = [w for w in found if w.text]
    gray = np.array(image.convert("L"))
    tables = []
    for cells in _cells(gray):
        columns = _starts([c[0] for c in cells], 12)
        rows = _starts([c[1] for c in cells], 12)
        if len(columns) < 2 or len(rows) < 2:
            continue
        texts = [[[] for _ in columns] for _ in rows]
        places = [[None] * len(columns) for _ in rows]
        for c in cells:
            col = max(i for i, v in enumerate(columns) if v <= c[0] + 12)
            row = max(i for i, v in enumerate(rows) if v <= c[1] + 12)
            places[row][col] = tuple(v / scale for v in c)
        for w in found:
            x, y = (w.x0 + w.x1) / 2, (w.top + w.bottom) / 2
            for c in cells:
                if c[0] <= x <= c[2] and c[1] <= y <= c[3]:
                    col = max(i for i, v in enumerate(columns) if v <= c[0] + 12)
                    row = max(i for i, v in enumerate(rows) if v <= c[1] + 12)
                    texts[row][col].append(w)
                    break
        out = [[" ".join(w.text for w in sorted(
            cell, key=lambda w: (round(w.top / 14), w.x0))) for cell in row]
            for row in texts]
        conf = [[min((w.conf for w in cell), default=0.999) for cell in row]
                for row in texts]
        conf = [c for c, r in zip(conf, out) if any(r)]
        places = [p for p, r in zip(places, out) if any(r)]
        out = [r for r in out if any(r)]
        if len(out) >= 2:
            box = (min(c[0] for c in cells), min(c[1] for c in cells),
                   max(c[2] for c in cells), max(c[3] for c in cells))
            tables.append((out, tuple(v / scale for v in box), conf, places))
    for w in found:
        w.x0, w.top, w.x1, w.bottom, w.size = (
            v / scale for v in (w.x0, w.top, w.x1, w.bottom, w.size))
    return found, tables
