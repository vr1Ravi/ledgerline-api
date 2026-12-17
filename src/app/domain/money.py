"""Rupee amounts as integer paise. Floats never touch money."""

import re

_SIGN_SUFFIX = re.compile(r"\s*(DR|CR)$", re.IGNORECASE)
_CURRENCY = re.compile(r"^(?:₹|RS\.?|INR)\s*", re.IGNORECASE)
_NUMBER = re.compile(
    r"(?P<rupees>"
    r"\d{1,2}(?:,\d{2})*,\d{3}"  # Indian: 4,12,880 / 1,00,00,000
    r"|\d{1,3}(?:,\d{3})+"  # Western: 412,880
    r"|\d+"  # no grouping: 412880
    r")"
    r"(?:\.(?P<paise>\d{1,2}))?",
    re.ASCII,  # \d means 0-9 only
)
_BLANK_CELLS = {"", "-", "\u2014", "\u2013"}  # em dash, en dash


def parse_inr(text: str) -> int:
    if not isinstance(text, str):
        raise TypeError(f"expected str, got {type(text).__name__}")

    s = text.strip()
    negatives = 0
    positive = False

    suffix = _SIGN_SUFFIX.search(s)
    if suffix:
        if suffix.group(1).upper() == "DR":
            negatives += 1
        else:
            positive = True
        s = s[: suffix.start()].strip()

    if s.startswith("(") and s.endswith(")"):
        negatives += 1
        s = s[1:-1].strip()

    if s.startswith("-"):
        negatives += 1
        s = s[1:].strip()

    s = _CURRENCY.sub("", s, count=1)

    if negatives > 1 or (negatives and positive):
        raise ValueError(f"conflicting sign markers: {text!r}")

    m = _NUMBER.fullmatch(s)
    if m is None:
        raise ValueError(f"not an amount: {text!r}")

    rupees = int(m.group("rupees").replace(",", ""))
    paise = int((m.group("paise") or "0").ljust(2, "0"))
    amount = rupees * 100 + paise
    return -amount if negatives else amount


def parse_inr_optional(text: str | None) -> int | None:
    if text is None:
        return None
    if isinstance(text, str) and text.strip() in _BLANK_CELLS:
        return None
    return parse_inr(text)


def format_inr(paise: int) -> str:
    if type(paise) is not int:  # also rejects bool
        raise TypeError(f"expected int paise, got {type(paise).__name__}")

    sign = "-" if paise < 0 else ""
    rupees, rem = divmod(abs(paise), 100)

    digits = str(rupees)
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    groups.append(tail)

    return f"{sign}{','.join(groups)}.{rem:02d}"
