"""Score each document type by the phrases it is known for."""

import re

STRONG = 4          # phrases of this weight name the type, so they belong at the start
HEAD = 1500         # characters that count as the start of a document
SHORT = 60          # headings, labels and column names are at most this long


def _start(parsed, title):
    parts, size = [title], 0
    for e in parsed.elements:
        text = e.text + " " + " ".join(c for r in e.rows or [] for c in r)
        parts.append(text)
        size += len(text)
        if size > HEAD or (e.pages and e.pages[0] > 2):
            break
    parts = [" ".join(parts)[:HEAD + len(title)]] + [f.text for f in parsed.furniture[:12]]
    return " ".join(parts).lower()


def _outline(parsed):
    """Headings, labels and column names. Running text is left out: a long
    report mentions many other kinds of document."""
    out = []
    for e in parsed.elements:
        if e.kind == "heading":
            out.append(e.text)
        elif e.kind == "table":
            out += e.rows[0] + [r[0] for r in e.rows]
        out += [ln.text.split(":")[0] for ln in e.lines if e.kind in ("text", "list")
                and len(ln.text.split(":")[0]) <= SHORT]
    return " | ".join(t[:SHORT * 2] for t in out).lower()


def classify(parsed, title, config):
    head, body = _start(parsed, title), _outline(parsed)
    scores = []
    for name, spec in config["types"].items():
        score, hits = 0.0, []
        for phrase, weight in spec["match"].items():
            # Letters only, so OCR that drops spaces still matches long phrases.
            pattern = r"(?<!\w)" + r"\s*".join(map(re.escape, phrase.lower().split())) + r"(?!\w)"
            if re.search(pattern, title.lower()):
                score += weight * 2
                hits.append(phrase)
            elif re.search(pattern, head):
                score += weight * 1.5
                hits.append(phrase)
            elif weight < STRONG and re.search(pattern, body):
                score += weight
                hits.append(phrase)
        strong = [p for p, w in spec["match"].items() if w >= STRONG]
        if strong and not set(strong) & set(hits):
            score = min(score, 1.0)     # common words alone do not make a type
        scores.append({"type": name, "label": spec.get("label", name),
                       "score": round(score, 1), "matched": hits})
    scores.sort(key=lambda s: -s["score"])
    best = scores[0] if scores else {"score": 0}
    if best["score"] < config["settings"].get("min_type_score", 4):
        return "general", 0.0, scores
    rest = scores[1]["score"] if len(scores) > 1 else 0
    return best["type"], round(best["score"] / (best["score"] + rest), 3), scores
