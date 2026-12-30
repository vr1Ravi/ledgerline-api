"""Contract for app/domain/gstin.py

GSTIN layout (15 chars):  SS PPPPPPPPPP E Z C
    SS  state code, 01-38, plus 97 (other territory) and 99 (centre jurisdiction)
    P   PAN of the business: 5 letters, 4 digits, 1 letter
    E   entity number for that PAN in that state: 1-9 or A-Z
    Z   the letter Z (14th character)
    C   check character (mod-36 algorithm over the first 14)

    normalize_gstin(text: str) -> str          strip all whitespace, uppercase
    gstin_check_char(first14: str) -> str      the expected 15th character
    is_valid_gstin(text: str) -> bool          normalizes first, never raises for str
    gstin_state_code(text: str) -> str         "29"; ValueError if the GSTIN is invalid
    state_name(code: str) -> str               "Karnataka"; ValueError for unknown codes
    same_state(a: str, b: str) -> bool         True -> CGST+SGST, False -> IGST

The valid GSTINs below have correct check characters. 27AAPFU0939F1ZV is the sample
published in GST documentation; the others were generated with the same algorithm.
"""

import pytest

from app.domain.gstin import (
    gstin_check_char,
    gstin_problem,
    gstin_state_code,
    is_valid_gstin,
    normalize_gstin,
    same_state,
    state_code_from_text,
    state_name,
)

VALID = [
    "27AAPFU0939F1ZV",  # Maharashtra, published sample
    "24AAACC1206D1ZM",  # Gujarat
    "29AAKCM4821R1ZO",  # Karnataka
    "29ABCPR1234K1ZJ",  # Karnataka
    "07AABCU9603R1ZP",  # Delhi
    "36AAACR5055K2Z7",  # Telangana, entity number 2
    "38ABCDE1234F1ZX",  # Ladakh, highest state code
    "97AAAAA0000A1ZV",  # other territory
    "29AAAAA1111AAZJ",  # entity number is a letter
]


# --- check character


@pytest.mark.parametrize("gstin", VALID)
def test_check_char_matches_known_valid(gstin):
    assert gstin_check_char(gstin[:14]) == gstin[14]


def test_check_char_published_sample():
    assert gstin_check_char("27AAPFU0939F1Z") == "V"


@pytest.mark.parametrize(
    "bad", ["", "27AAPFU0939F1", "27AAPFU0939F1ZV", "27aapfu0939f1z", "27AAPFU0939F1Z!"]
)
def test_check_char_needs_exactly_14_valid_chars(bad):
    with pytest.raises(ValueError):
        gstin_check_char(bad)


# --- is_valid_gstin


@pytest.mark.parametrize("gstin", VALID)
def test_valid(gstin):
    assert is_valid_gstin(gstin) is True


@pytest.mark.parametrize(
    "text",
    [
        " 27AAPFU0939F1ZV ",
        "27aapfu0939f1zv",
        "27 AAPFU 0939F 1ZV",
    ],
)
def test_valid_after_normalizing(text):
    assert is_valid_gstin(text) is True


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("27AAPFU0939F1ZW", "wrong check character"),
        ("29AAKCM4821R1Z5", "wrong check character (the one in our mockups)"),
        ("27AAPFU0939F1V", "14 characters"),
        ("27AAPFU0939F1ZVX", "16 characters"),
        ("00AAPFU0939F1ZB", "state 00 does not exist"),
        ("39AAPFU0939F1ZQ", "state 39 does not exist"),
        ("27AAPF10939F1ZO", "PAN letters section has a digit"),
        ("27AAPFUO939F1ZI", "PAN digit section has the letter O"),
        ("27AAPFU093911ZN", "PAN last character is a digit"),
        ("27AAPFU0939F0ZW", "entity number 0 is not allowed"),
        ("27AAPFU0939F1YX", "14th character must be Z"),
        ("", "empty"),
    ],
    # Every malformed case above except the first two carries a CORRECT check character
    # for its 14 chars, so it fails only for the reason given, not on the checksum.
)
def test_invalid(text, why):
    assert is_valid_gstin(text) is False, why


def test_one_char_typo_is_caught():
    # The point of the check character: a single misread character fails.
    good = "29ABCPR1234K1ZJ"
    typo = "29ABCPR1284K1ZJ"  # 3 misread as 8
    assert is_valid_gstin(good)
    assert not is_valid_gstin(typo)


def test_swapped_neighbours_are_caught():
    assert not is_valid_gstin("27AAPFU9039F1ZV")  # 09 -> 90


# --- helpers


def test_normalize():
    assert normalize_gstin(" 27 aapfu0939f1zv\n") == "27AAPFU0939F1ZV"


def test_state_code():
    assert gstin_state_code("29ABCPR1234K1ZJ") == "29"
    assert gstin_state_code("07aabcu9603r1zp") == "07"


def test_state_code_of_invalid_gstin_raises():
    with pytest.raises(ValueError):
        gstin_state_code("29AAKCM4821R1Z5")


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("29", "Karnataka"),
        ("27", "Maharashtra"),
        ("07", "Delhi"),
        ("36", "Telangana"),
        ("33", "Tamil Nadu"),
    ],
)
def test_state_names(code, name):
    assert state_name(code) == name


@pytest.mark.parametrize("code", ["00", "39", "7", "AB", ""])
def test_unknown_state_code(code):
    with pytest.raises(ValueError):
        state_name(code)


def test_same_state_means_cgst_sgst():
    assert same_state("29ABCPR1234K1ZJ", "29AAKCM4821R1ZO") is True


def test_different_state_means_igst():
    assert same_state("27AAPFU0939F1ZV", "29AAKCM4821R1ZO") is False


# --- gstin_problem: why a GSTIN is invalid, for messages


def test_gstin_problem_is_none_for_valid():
    assert all(gstin_problem(g) is None for g in VALID)


@pytest.mark.parametrize(
    ("gstin", "reason"),
    [
        ("27AAPFU0939F1ZX", "check character is X but should be V"),
        ("27AAPFU0939F1Z", "not in GSTIN format"),
        ("27AAPFU0939F1AV", "not in GSTIN format"),  # 14th character must be Z
        ("00AAPFU0939F1ZV", "00 is not a state code"),
    ],
)
def test_gstin_problem_explains(gstin, reason):
    assert reason in gstin_problem(gstin)


# --- state_code_from_text: place of supply as printed


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("29", "29"),
        ("29-Karnataka", "29"),
        ("Karnataka (29)", "29"),
        ("KARNATAKA", "29"),
        ("  tamil   nadu ", "33"),
        ("Dadra and Nagar Haveli and Daman and Diu", "26"),  # longest name wins
        ("Andhra Pradesh", "37"),
        ("Place of supply: 07 Delhi", "07"),
    ],
)
def test_state_code_from_text(text, code):
    assert state_code_from_text(text) == code


@pytest.mark.parametrize("text", ["", "Bengaluru", "560002", "Nepal", "00"])
def test_state_code_from_text_unknown(text):
    assert state_code_from_text(text) is None
