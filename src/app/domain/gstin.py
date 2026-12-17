"""GSTIN validation, including the mod-36 check character."""

import re

_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_LAYOUT = re.compile(r"(\d{2})[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", re.ASCII)

STATES = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman and Diu",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "28": "Andhra Pradesh (before 2014)",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
    "99": "Centre Jurisdiction",
}


def normalize_gstin(text: str) -> str:
    return "".join(text.split()).upper()


def gstin_check_char(first14: str) -> str:
    if len(first14) != 14 or any(ch not in _CHARSET for ch in first14):
        raise ValueError("need exactly 14 characters from 0-9 and A-Z")

    total = 0
    for i, ch in enumerate(first14):
        factor = 1 if i % 2 == 0 else 2
        product = _CHARSET.index(ch) * factor
        total += product // 36 + product % 36

    return _CHARSET[(36 - total % 36) % 36]


def is_valid_gstin(text: str) -> bool:
    if not isinstance(text, str):
        return False
    g = normalize_gstin(text)
    m = _LAYOUT.fullmatch(g)
    if m is None or m.group(1) not in STATES:
        return False
    return gstin_check_char(g[:14]) == g[14]


def gstin_state_code(text: str) -> str:
    if not is_valid_gstin(text):
        raise ValueError(f"invalid GSTIN: {text!r}")
    return normalize_gstin(text)[:2]


def state_name(code: str) -> str:
    try:
        return STATES[code]
    except KeyError:
        raise ValueError(f"unknown state code: {code!r}") from None


def same_state(a: str, b: str) -> bool:
    """True -> CGST + SGST. False -> IGST."""
    return gstin_state_code(a) == gstin_state_code(b)
