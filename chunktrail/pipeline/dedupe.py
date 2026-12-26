"""Find repeated and nearly repeated chunks with MinHash.

Candidates from the hash bands are confirmed with an exact comparison, so the
reported similarity is real, not an estimate.
"""

import difflib
import hashlib
import random

from ..parsing.model import words

BANDS, ROWS = 21, 3
THRESHOLD = 0.65                # two changed numbers in a short paragraph still match
MIN_WORDS = 8
_PRIME = (1 << 61) - 1
_rng = random.Random(20260101)
_COEF = [(_rng.randrange(1, _PRIME), _rng.randrange(_PRIME)) for _ in range(BANDS * ROWS)]


def shingles(text):
    w = words(text)
    return {" ".join(w[i:i + 3]) for i in range(max(1, len(w) - 2))}


def bands(text):
    if len(words(text)) < MIN_WORDS:
        return []
    base = [int.from_bytes(hashlib.blake2b(s.encode(), digest_size=7).digest(), "big")
            for s in shingles(text)]
    sig = [min((a * h + b) % _PRIME for h in base) for a, b in _COEF]
    return [hashlib.blake2b(repr((i, sig[i * ROWS:(i + 1) * ROWS])).encode(),
                            digest_size=8).hexdigest() for i in range(BANDS)]


def similarity(a, b):
    x, y = shingles(a), shingles(b)
    return len(x & y) / len(x | y) if x or y else 1.0


def word_diff(old, new):
    """[(op, text)] where op is same, removed or added."""
    a, b, out = old.split(), new.split(), []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, False).get_opcodes():
        if op == "equal":
            out.append(["same", " ".join(a[i1:i2])])
        else:
            if i2 > i1:
                out.append(["removed", " ".join(a[i1:i2])])
            if j2 > j1:
                out.append(["added", " ".join(b[j1:j2])])
    return out


def match_versions(old, new):
    """Carry chunk IDs from the previous version so callers can update in place.

    Returns {seq: (stable_id, change)} for new chunks and the removed old ones.
    """
    result, free = {}, {c["stable_id"]: c for c in old}
    # Unchanged text first; a match in the same section wins.
    for same_section in (True, False):
        for c in new:
            if c["seq"] in result:
                continue
            for sid, o in list(free.items()):
                if o["hash"] == c["hash"] and o["kind"] == c["kind"] and (
                        not same_section or o["path"] == c["path"]):
                    moved = o["path"] != c["path"]
                    result[c["seq"]] = (sid, "changed" if moved else "unchanged")
                    del free[sid]
                    break
    scored = []
    for c in new:
        if c["seq"] in result or c["kind"] == "image":
            continue
        for sid, o in free.items():
            if o["kind"] == c["kind"]:
                s = similarity(o["text"], c["text"]) + (0.3 if o["path"] == c["path"] else 0)
                if s >= 0.4:
                    scored.append((s, c["seq"], sid))
    for _, seq, sid in sorted(scored, key=lambda t: (-t[0], t[1])):
        if seq not in result and sid in free:
            result[seq] = (sid, "changed")
            del free[sid]
    return result, list(free.values())
