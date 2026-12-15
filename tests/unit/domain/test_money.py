"""Contract for app/domain/money.py

parse_inr(text: str) -> int
    Amount as printed on an Indian bank statement or invoice -> integer paise.
    Negative when the text says so: leading "-", brackets "(...)", or a "Dr" suffix.
    "Cr" suffix is positive. Raises ValueError on blank or malformed text,
    TypeError on anything that is not a str (floats especially).

parse_inr_optional(text: str | None) -> int | None
    Same, but an empty debit/credit cell ("", "-", "—", None) returns None.

format_inr(paise: int) -> str
    Integer paise -> Indian grouping with 2 decimals: 41288015 -> "4,12,880.15".
    Raises TypeError for non-int input.
"""

import pytest

from app.domain.money import format_inr, parse_inr, parse_inr_optional

# --- parse_inr: happy path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4,12,880.15", 41288015),  # Indian grouping (lakh)
        ("1,00,00,000.00", 1000000000),  # one crore
        ("412,880.15", 41288015),  # western grouping: some bank PDFs use it
        ("412880.15", 41288015),  # no grouping at all
        ("999.99", 99999),
        ("0.05", 5),
        ("0.00", 0),
        ("100", 10000),  # no decimals
        ("100.5", 10050),  # one decimal digit means tens of paise
        ("1,000", 100000),
    ],
)
def test_parse_plain_amounts(text, expected):
    assert parse_inr(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("₹4,12,880.15", 41288015),
        ("₹ 4,12,880.15", 41288015),
        ("Rs. 1,250.00", 125000),
        ("Rs1,250.00", 125000),
        ("INR 1,250.00", 125000),
        ("  1,250.00  ", 125000),
        ("1,250.00\n", 125000),
    ],
)
def test_parse_strips_currency_markers_and_whitespace(text, expected):
    assert parse_inr(text) == expected


# --- parse_inr: sign handling


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("-1,250.00", -125000),
        ("(1,250.00)", -125000),
        ("1,250.00 Dr", -125000),  # overdrawn balance
        ("1,250.00Dr", -125000),
        ("1,250.00 DR", -125000),
        ("1,250.00 dr", -125000),
        ("1,250.00 Cr", 125000),
        ("1,250.00CR", 125000),
        ("₹ 1,250.00 Dr", -125000),
    ],
)
def test_parse_sign_markers(text, expected):
    assert parse_inr(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "-(1,250.00)",  # two negatives: ambiguous, refuse
        "-1,250.00 Dr",
        "(1,250.00) Dr",
        "1,250.00 Cr Dr",
        "-1,250.00 Cr",  # says negative and positive at once
    ],
)
def test_parse_rejects_conflicting_signs(text):
    with pytest.raises(ValueError):
        parse_inr(text)


# --- parse_inr: rejects bad input


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "-",
        "abc",
        "12.345",  # three decimals: not money, probably a misread
        "1,2,3.00",  # grouping that is neither Indian nor western
        "41,28,80.15",  # wrong Indian grouping
        "1,250.00.00",
        "1 250.00",  # space inside the number
        "₹",
        "Dr",
        ".50",  # no leading digit: likely a misread, refuse
        "1,250.",
        "١٢٣",  # non-ASCII digits
    ],
)
def test_parse_rejects_malformed(text):
    with pytest.raises(ValueError):
        parse_inr(text)


@pytest.mark.parametrize("value", [0.1, 1250.0, 125000, None, b"1,250.00"])
def test_parse_rejects_non_strings(value):
    # Floats must never get near money. Ints too: callers should already have paise.
    with pytest.raises(TypeError):
        parse_inr(value)


def test_parse_returns_int_not_float_or_decimal():
    result = parse_inr("4,12,880.15")
    assert type(result) is int


def test_parse_is_exact_where_float_would_drift():
    # 0.1 + 0.2 != 0.3 in floats; in paise it must be exact.
    assert parse_inr("0.10") + parse_inr("0.20") == parse_inr("0.30")


# --- parse_inr_optional


# "\u2014" is an em dash, "\u2013" an en dash: both appear in empty statement cells.
@pytest.mark.parametrize("text", [None, "", "  ", "-", "\u2014", "\u2013"])
def test_optional_blank_cells_are_none(text):
    assert parse_inr_optional(text) is None


def test_optional_parses_real_amounts():
    assert parse_inr_optional("22,656.00") == 2265600


def test_optional_still_rejects_garbage():
    with pytest.raises(ValueError):
        parse_inr_optional("abc")


# --- format_inr


@pytest.mark.parametrize(
    ("paise", "expected"),
    [
        (41288015, "4,12,880.15"),
        (1000000000, "1,00,00,000.00"),
        (10000000, "1,00,000.00"),  # one lakh
        (9999999, "99,999.99"),
        (100000, "1,000.00"),
        (99999, "999.99"),
        (10000, "100.00"),
        (5, "0.05"),
        (50, "0.50"),
        (0, "0.00"),
        (-41288015, "-4,12,880.15"),
        (-5, "-0.05"),
    ],
)
def test_format_indian_grouping(paise, expected):
    assert format_inr(paise) == expected


@pytest.mark.parametrize("value", [0.5, 100.0, "100", None])
def test_format_rejects_non_int(value):
    with pytest.raises(TypeError):
        format_inr(value)


@pytest.mark.parametrize(
    "paise",
    [
        0,
        1,
        9,
        10,
        99,
        100,
        101,
        99999,
        100000,
        1234567,
        41288015,
        1000000000,
        98765432101,
        -1,
        -41288015,
    ],
)
def test_round_trip(paise):
    assert parse_inr(format_inr(paise)) == paise
