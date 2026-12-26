"""Run the checks of a document type. Pure functions over extracted data."""

from datetime import date

from .extract import key
from .limits import check_limit

LOW_CONFIDENCE = 0.8
LOW_TEXT = 0.6                      # recognition confidence of scanned text
CLEAR_TYPE = 0.55                   # share of the best type against the next one
MIN_COVERAGE = 0.995


def column(header, names):
    keys = [key(h) for h in header]
    for name in names or []:
        if key(name) in keys:
            return keys.index(key(name))
    for name in names or []:
        for i, k in enumerate(keys):
            if k.startswith(key(name)):
                return i
    return None


def _cell(row, i):
    return row[i].strip() if i is not None and i < len(row) else ""


def validate(doc_type, config, fields, chunks, parse_info, today=None):
    spec = config["types"].get(doc_type) or {}
    by_name = {f["name"]: f for f in fields}
    today = (today or date.today()).isoformat()
    out = []

    def add(rule, label, status, message, severity="error", page=None, chunk=None,
            field=None, box=None):
        out.append({"rule": rule, "label": label, "status": status,
                    "severity": severity, "message": message, "page": page,
                    "chunk": chunk, "field": field, "box": box})

    share = parse_info["coverage"]
    missing = ", ".join(parse_info["missing"][:8])
    add("coverage", "All text captured", "pass" if share >= MIN_COVERAGE else "fail",
        f"{share:.1%} of the words in the file are in the output."
        + (f" Missing: {missing}." if missing else ""))
    if parse_info["unread_pages"]:
        pages = ", ".join(map(str, parse_info["unread_pages"]))
        add("unread", "All pages read", "fail",
            f"Scanned pages {pages} could not be read. Install the OCR add-on.")

    if 0 < parse_info.get("type_conf", 0) < CLEAR_TYPE:
        add("type", "Document type is clear", "unclear", "Another document type fits about as well.")
    poor = [c for c in chunks if c["kind"] != "image" and c["conf"] < LOW_TEXT]
    if parse_info.get("ocr_pages"):
        pages = ", ".join(map(str, sorted({c["page_start"] for c in poor if c["page_start"]})[:12]))
        add("ocr", "Scanned text is readable", "unclear" if poor else "pass",
            f"Some text on page(s) {pages} was hard to read. Compare it with the page." if poor
            else "All scanned text was read with fair confidence.",
            page=poor[0]["page_start"] if poor else None, chunk=poor[0]["seq"] if poor else None)

    for f in fields:
        name, where = f["name"], {"page": f["page"], "box": f["box"], "field": f["name"]}
        rule = f"field:{name}"
        if f["raw"] is None:
            if f["required"]:
                add(rule, name, "fail", "This required value was not found.", **where)
        elif f["problem"]:
            add(rule, name, "fail", f"'{f['raw']}' {f['problem']}.", **where)
        elif f["conflict"]:
            add(rule, name, "fail", "The document gives different values: "
                + "; ".join(v[:120] for v in f["conflict"][:4]) + ".",
                "error" if f["required"] or f["type"] != "text" else "warning", **where)
        elif f["conf"] < LOW_CONFIDENCE:
            add(rule, name, "unclear", f"Read with low confidence ({f['conf']:.0%}). "
                "Compare with the page.", **where)
        else:
            add(rule, name, "pass", f"Found: {f['value']}", **where)

    for n, check in enumerate(spec.get("checks") or []):
        kind = check["type"]
        if kind == "date_order":
            a, b = by_name.get(check["before"]), by_name.get(check["after"])
            if a and b and a["type"] == b["type"] == "date" and a["value"] and b["value"]:
                size = min(len(a["value"]), len(b["value"]))    # "2027-03" has no day
                ok = a["value"][:size] <= b["value"][:size]
                add(f"{n}:order", f"{a['name']} before {b['name']}",
                    "pass" if ok else "fail", f"{a['value']} and {b['value']}",
                    page=b["page"], box=b["box"], field=b["name"])
        elif kind == "not_past":
            f = by_name.get(check["field"])
            if f and f["value"]:
                ok = f["value"] >= today[:len(f["value"])]
                add(f"{n}:past", f"{f['name']} not passed", "pass" if ok else "fail",
                    f"{f['value']}" + ("" if ok else " is in the past"), "warning",
                    page=f["page"], box=f["box"], field=f["name"])
        elif kind == "sections":
            heads = " | ".join(h.lower() for c in chunks for h in c["path"])
            for label, terms in check["required"].items():
                ok = any(t.lower() in heads for t in terms)
                add(f"{n}:section:{label}", f"Section: {label}", "pass" if ok else "fail",
                    "Present" if ok else "This required section is missing.")
        else:
            _tables(n, check, chunks, add)
    return out


def _place(chunk, row, col):
    boxes = chunk.get("cell_boxes")
    at = boxes[row][col] if boxes and row < len(boxes) and col < len(boxes[row]) else None
    return {"chunk": chunk["seq"], "page": at[0] if at else chunk["page_start"],
            "box": at and at[1:]}


def _tables(n, check, chunks, add):
    kind, matched = check["type"], False
    for c in chunks:
        rows = c["rows"]
        if not rows or len(rows) < 2:
            continue
        head = rows[0]
        if kind == "limits":
            limit, result = column(head, check["limit"]), column(head, check["result"])
            if limit is None or result is None or limit == result:
                continue
            matched = True
            name = column(head, check.get("name")) or 0
            status = column(head, check.get("status"))
            for i, row in enumerate(rows[1:], 1):
                label = _cell(row, name) or f"Row {i}"
                if not _cell(row, limit) and not _cell(row, result):
                    continue
                ok, why = check_limit(_cell(row, limit), _cell(row, result))
                said = _cell(row, status).lower()
                if ok is False and said.startswith(("pass", "compl", "conf")):
                    why += f" The document marks it '{_cell(row, status)}'."
                elif ok and said.startswith(("fail", "non", "not")):
                    ok, why = None, why + f" The document marks it '{_cell(row, status)}'."
                add(f"{n}:limit:{c['seq']}:{i}", label,
                    {True: "pass", False: "fail", None: "unclear"}[ok], why, **_place(c, i, result))
        elif kind == "filled":
            for names in check["columns"]:
                col = column(head, names)
                if col is None:
                    continue
                matched = True
                for i, row in enumerate(rows[1:], 1):
                    if not _cell(row, col).strip("-–—_ ."):
                        add(f"{n}:filled:{c['seq']}:{i}:{col}",
                            f"{head[col]}, {head[0].lower()} {row[0] or i}", "fail",
                            f"'{head[col]}' is empty.", **_place(c, i, col))
        elif kind == "different":
            a, b = column(head, check["a"]), column(head, check["b"])
            if a is None or b is None:
                continue
            matched = True
            for i, row in enumerate(rows[1:], 1):
                if _cell(row, a) and key(_cell(row, a)) == key(_cell(row, b)):
                    add(f"{n}:different:{c['seq']}:{i}", f"Second person, {head[0].lower()} {row[0]}", "fail",
                        f"'{head[a]}' and '{head[b]}' are both {_cell(row, a)}.", **_place(c, i, b))
    if not matched:
        add(f"{n}:{kind}:none", {"limits": "Results table", "filled": "Signature columns",
                                 "different": "Signature columns"}[kind], "unclear",
            "No table with the expected columns was found.")
