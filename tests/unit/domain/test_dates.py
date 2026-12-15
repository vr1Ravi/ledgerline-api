"""Contract for app/domain/dates.py

parse_statement_date(text: str) -> datetime.date
    Dates as printed on Indian statements and invoices. ALWAYS day-first.
    Two-digit years mean 20YY. Month names are case-insensitive, 3 letters.
    Raises ValueError for blank, malformed or impossible dates.
"""

from datetime import date

import pytest

from app.domain.dates import parse_statement_date


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # numeric, slash
        ("18/11/26", date(2026, 11, 18)),
        ("18/11/2026", date(2026, 11, 18)),
        ("5/11/2026", date(2026, 11, 5)),
        ("05/1/2026", date(2026, 1, 5)),
        # numeric, dash and dot
        ("18-11-2026", date(2026, 11, 18)),
        ("18-11-26", date(2026, 11, 18)),
        ("18.11.2026", date(2026, 11, 18)),
        # month names
        ("05-Nov-2026", date(2026, 11, 5)),
        ("5-Nov-26", date(2026, 11, 5)),
        ("05 Nov 2026", date(2026, 11, 5)),
        ("05/NOV/2026", date(2026, 11, 5)),
        ("05-nov-2026", date(2026, 11, 5)),
        ("05 Nov, 2026", date(2026, 11, 5)),
        # ISO, which some exports use
        ("2026-11-18", date(2026, 11, 18)),
        # surrounding whitespace
        ("  18/11/2026 ", date(2026, 11, 18)),
    ],
)
def test_parses_common_formats(text, expected):
    assert parse_statement_date(text) == expected


def test_day_first_when_ambiguous():
    # India is day-first. 11/05/26 is 11 May, not 5 November.
    assert parse_statement_date("11/05/26") == date(2026, 5, 11)


def test_two_digit_year_is_this_century():
    assert parse_statement_date("01/04/99") == date(2099, 4, 1)
    assert parse_statement_date("01/04/00") == date(2000, 4, 1)


def test_leap_day_in_leap_year():
    assert parse_statement_date("29/02/2028") == date(2028, 2, 29)


@pytest.mark.parametrize(
    "text",
    [
        "31/11/2026",  # November has 30 days
        "29/02/2026",  # 2026 is not a leap year
        "00/11/2026",
        "18/13/2026",
        "18/00/2026",
        "32-Jan-2026",
        "05-Nvm-2026",  # not a month
        "2026-18-11",  # ISO must be year-month-day
    ],
)
def test_rejects_impossible_dates(text):
    with pytest.raises(ValueError):
        parse_statement_date(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "18/11",  # no year: refuse rather than guess
        "18112026",
        "Nov 2026",
        "yesterday",
        "18/11/2026 14:32",  # time included: caller must split first
        "18/11/202",  # three-digit year
    ],
)
def test_rejects_malformed(text):
    with pytest.raises(ValueError):
        parse_statement_date(text)


def test_rejects_non_string():
    with pytest.raises(TypeError):
        parse_statement_date(date(2026, 11, 18))
