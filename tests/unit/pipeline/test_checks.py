from datetime import date

from app.domain.models import Transaction
from app.pipeline.checks import check_continuity, check_page, check_running_balance
from app.pipeline.convert import ConvertedPage


def debit(amount: int, balance: int) -> Transaction:
    return Transaction(
        date=date(2026, 11, 2), narration="x", debit=amount, credit=None, balance=balance
    )


def credit(amount: int, balance: int) -> Transaction:
    return Transaction(
        date=date(2026, 11, 2), narration="x", debit=None, credit=amount, balance=balance
    )


def page(*txns, opening=None, closing=None) -> ConvertedPage:
    return ConvertedPage(opening, closing, list(txns))


# --- running balance

GOOD = [debit(100, 900), credit(500, 1400), debit(400, 1000)]  # opening 1000


def test_balances_that_add_up_have_no_issues():
    assert check_running_balance(1000, GOOD) == []


def test_one_wrong_balance_points_at_that_row():
    txns = [debit(100, 900), credit(500, 1400), debit(400, 1000), debit(50, 999)]
    issues = check_running_balance(1000, txns)
    assert [i.row for i in issues] == [4]
    assert "difference 0.49" in issues[0].message


def test_resyncs_on_the_printed_balance_instead_of_cascading():
    # Row 2's amount is misread (600 instead of 500). Only row 2 is wrong: rows 3+
    # are checked from the printed 1400, so they pass.
    txns = [debit(100, 900), credit(600, 1400), debit(400, 1000), debit(100, 900)]
    assert [i.row for i in check_running_balance(1000, txns)] == [2]


def test_swapped_debit_and_credit_gets_a_hint():
    issues = check_running_balance(1000, [credit(100, 900)])  # really a debit
    assert "look swapped" in issues[0].message


def test_ordinary_mismatch_gets_no_hint():
    assert "swapped" not in check_running_balance(1000, [debit(100, 850)])[0].message


# --- one page


def test_page_with_printed_opening_checks_row_1():
    assert [i.row for i in check_page(page(debit(100, 950), opening=1000))] == [1]


def test_page_without_opening_works_it_out_from_row_1():
    assert check_page(page(*GOOD)) == []


def test_printed_closing_must_match_the_last_row():
    issues = check_page(page(*GOOD, opening=1000, closing=1100))
    assert [(i.kind, i.row) for i in issues] == [("closing_mismatch", None)]


def test_empty_page_with_different_opening_and_closing():
    assert check_page(page(opening=1000, closing=1000)) == []
    assert check_page(page(opening=1000, closing=900))[0].kind == "closing_mismatch"


# --- across pages


def test_pages_that_join_up():
    p1 = page(*GOOD, opening=1000)
    p2 = page(debit(100, 900))  # 1000 - 100
    assert check_continuity([p1, p2]) == {}


def test_missed_row_at_the_top_of_a_page():
    p1 = page(*GOOD, opening=1000)
    p2 = page(debit(100, 800))  # should be 900: a row was missed
    found = check_continuity([p1, p2])
    assert list(found) == [2]
    assert (found[2][0].kind, found[2][0].row) == ("page_break", 1)


def test_printed_opening_that_does_not_match_previous_page():
    found = check_continuity([page(*GOOD), page(debit(1, 2), opening=1234)])
    assert (found[2][0].kind, found[2][0].row) == ("page_break", None)


def test_failed_pages_are_skipped():
    assert check_continuity([page(*GOOD), None, page(debit(1, 5))]) == {}
