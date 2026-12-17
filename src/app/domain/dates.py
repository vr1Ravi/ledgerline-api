"""Dates as printed on Indian statements and invoices. Always day-first."""

import datetime as dt
import re

_MONTHS = {
    name: number
    for number, name in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}

# \2 makes both separators the same: 18/11/2026 yes, 18/11-2026 no.
_NUMERIC = re.compile(r"(\d{1,2})([/.\-])(\d{1,2})\2(\d{4}|\d{2})", re.ASCII)
_NAMED = re.compile(r"(\d{1,2})[ /\-]([A-Za-z]{3}),?[ /\-](\d{4}|\d{2})", re.ASCII)
_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})", re.ASCII)


def _year(text: str) -> int:
    year = int(text)
    return 2000 + year if len(text) == 2 else year


def parse_statement_date(text: str) -> dt.date:
    if not isinstance(text, str):
        raise TypeError(f"expected str, got {type(text).__name__}")

    s = text.strip()

    if m := _ISO.fullmatch(s):
        year, month, day = (int(g) for g in m.groups())
        return dt.date(year, month, day)  # raises ValueError if impossible

    if m := _NUMERIC.fullmatch(s):
        day, _sep, month, year = m.groups()
        return dt.date(_year(year), int(month), int(day))

    if m := _NAMED.fullmatch(s):
        day, month_name, year = m.groups()
        month = _MONTHS.get(month_name.lower())
        if month is None:
            raise ValueError(f"unknown month: {month_name!r}")
        return dt.date(_year(year), month, int(day))

    raise ValueError(f"not a date: {text!r}")
