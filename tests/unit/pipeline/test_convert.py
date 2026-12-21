from datetime import date

import pytest

from app.llm.schemas import LLMPage, LLMRow
from app.pipeline.convert import ConversionError, convert_page


def row(**overrides) -> LLMRow:
    fields = {
        "date": "02/11/26",
        "narration": "NEFT DR-SBIN0003231-SHREE BALAJI TRADERS",
        "reference": "N786579754",
        "debit": "80,290.39",
        "credit": None,
        "balance": "4,56,884.61",
    }
    return LLMRow(**(fields | overrides))


def convert(*rows: LLMRow, **page):
    return convert_page(LLMPage(rows=list(rows), **page))


def problems_for(*rows: LLMRow, **page) -> list[str]:
    with pytest.raises(ConversionError) as err:
        convert(*rows, **page)
    return err.value.problems


def test_strings_become_paise_and_dates():
    page = convert(row(), opening_balance="5,37,175.00 Cr")
    t = page.transactions[0]
    assert t.date == date(2026, 11, 2)
    assert (t.debit, t.credit, t.balance) == (8029039, None, 45688461)
    assert page.opening_balance == 53717500
    assert page.closing_balance is None


def test_zero_in_the_empty_column_means_no_amount():
    t = convert(row(credit="0.00")).transactions[0]
    assert t.credit is None


def test_blank_reference_becomes_none():
    assert convert(row(reference="  ")).transactions[0].reference is None


def test_empty_page_is_fine():
    assert convert().transactions == []


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"date": "31/02/26"}, "row 1: date '31/02/26' is not a valid"),
        ({"debit": "12.345"}, "row 1 debit: '12.345' is not an amount"),
        ({"balance": None}, "row 1: balance is missing"),
        ({"debit": "100.00", "credit": "100.00"}, "exactly one of debit or credit"),
        ({"debit": None}, "exactly one of debit or credit"),
        ({"narration": "  "}, "row 1: narration:"),
    ],
)
def test_problems_name_the_row_and_the_value(overrides, expected):
    problems = problems_for(row(**overrides))
    assert len(problems) == 1
    assert expected in problems[0]


def test_every_problem_is_collected_not_just_the_first():
    problems = problems_for(row(), row(date="99/99/26"), row(debit="abc"))
    assert [p.split(":")[0] for p in problems] == ["row 2", "row 3 debit"]


def test_bad_opening_balance():
    assert problems_for(row(), opening_balance="lots") == [
        "opening balance: 'lots' is not an amount"
    ]
