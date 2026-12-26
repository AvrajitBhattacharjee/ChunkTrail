"""Compare a recorded result with a written limit.

Returns (True, False or None, explanation). None means a person must decide;
the code never guesses.
"""

import re

NUM = r"-?\d+(?:[.,]\d+)?"
UNIT = r"\s*([%°µμA-Za-z][A-Za-z/%²³·.]*)?"
MAX = r"(?:nmt|not\s*more\s*than|maximum|max\.?|≤|<=|=<|up\s*to)"
MIN = r"(?:nlt|not\s*less\s*than|minimum|min\.?|≥|>=|at\s*least)"
GOOD = re.compile(r"^(?:complies|conforms|passes|passed|pass|meets(?: \w+)*|absent|"
                  r"not detected|yes|ok|done)\.?$", re.I)
BAD = re.compile(r"\b(?:does not|do not|fail(?:s|ed)?|not? conform\w*|non-?conform\w*|"
                 r"not compl\w*|non-?compl\w*|present)\b|^no\.?$", re.I)


def _num(text):
    m = re.fullmatch(r"(-?\d+),(\d+)", text)
    if m:
        # "1,000" is a thousand; "0,5" is a decimal comma.
        text = m.group(1) + ("" if len(m.group(2)) == 3 and m.group(1) != "0" else ".") + m.group(2)
    return float(text)


def _unit(u):
    u = (u or "").lower().rstrip(".").replace("μ", "µ").replace(" ", "")
    return u if u not in ("w", "to", "and") else ""


def _bounds(spec):
    """Return [(operator, number, unit)] or None when the limit is not clear."""
    m = re.search(rf"({NUM}){UNIT}\s*(?:±|\+/-|\+-)\s*({NUM}){UNIT}", spec, re.I)
    if m:
        mid, tol, unit = _num(m[1]), _num(m[3]), _unit(m[4]) or _unit(m[2])
        if _unit(m[4]) == "%" and _unit(m[2]) not in ("", "%"):
            return None               # a tolerance in percent of the value
        return [(">=", round(mid - tol, 9), unit), ("<=", round(mid + tol, 9), unit)]
    m = re.search(rf"({NUM}){UNIT}\s*(?:-|–|—|to|~)\s*({NUM}){UNIT}", spec, re.I)
    if m:
        unit = _unit(m[4]) or _unit(m[2])
        low, high = _num(m[1]), _num(m[3])
        return [(">=", low, unit), ("<=", high, unit)] if low <= high else None
    out = []
    for word, op in ((MIN, ">="), (MAX, "<="), (r"(?:<|less\s*than|below)(?!=)", "<"),
                     (r"(?:>|more\s*than|above)(?!=)", ">")):
        for m in re.finditer(rf"(?:^|(?<=[\s,;(])|(?<![A-Za-z])){word}\s*({NUM}){UNIT}", spec, re.I):
            before = spec[:m.start()].lower().rstrip()
            if op in "<>" and before.endswith("not"):
                continue
            out.append((op, _num(m[1]), _unit(m[2])))
    return out or None


def check_limit(spec, result):
    spec, result = spec.strip(), result.strip()
    if not result or re.fullmatch(r"[-–—_.]+|n/?a", result, re.I):
        return False, "No result is recorded."
    if not spec or re.fullmatch(r"[-–—]+|n/?a|report(?: result)?", spec, re.I):
        return True, "No limit applies."
    if re.search(r"\^|[⁰¹⁴⁵⁶⁷⁸⁹]|\b10[²³]|[x×]\s*10|\de[+-]?\d", spec + " " + result, re.I):
        return None, "Powers of ten need a manual check."
    bounds = _bounds(spec)
    found = re.findall(rf"(?<![\w.])([<>≤≥]?)\s*({NUM}){UNIT}", result)
    if bounds and found:
        if len(found) > 1:
            return None, "The result holds more than one number."
        sign, raw, unit = found[0]
        value, unit = _num(raw), _unit(unit)
        for op, limit, limit_unit in bounds:
            if unit and limit_unit and unit != limit_unit:
                return None, f"Units differ: limit in {limit_unit}, result in {unit}."
            upper = op in ("<=", "<")
            if (sign in ("<", "≤") and not upper) or (sign in (">", "≥") and upper):
                return None, f"'{result}' cannot be compared with '{spec}'."
            ok = {"<=": value <= limit, ">=": value >= limit,
                  "<": value < limit or (sign == "<" and value <= limit),
                  ">": value > limit or (sign == ">" and value >= limit)}[op]
            if not ok and sign:
                return None, f"'{result}' is not precise enough for '{spec}'."
            if not ok:
                return False, f"{result} is outside the limit ({spec})."
        return True, f"{result} is within the limit ({spec})."
    if bounds:
        if BAD.search(result):
            return False, f"Result reads '{result}'."
        return None, "The limit is a number but the result is text."
    same = re.sub(r"\W", "", spec.lower()) == re.sub(r"\W", "", result.lower())
    if same or GOOD.match(result):
        return True, f"Result reads '{result}'."
    if BAD.search(result):
        return False, f"Result reads '{result}'."
    return None, f"Compare '{result}' with '{spec}' by eye."
