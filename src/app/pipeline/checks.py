"""Balance checks. Pure functions: no LLM, no database, easy to test.

A bank statement checks itself: every row's balance must equal the previous balance
plus credits minus debits. If one row doesn't, we know exactly which row to look at.
"""

from dataclasses import asdict, dataclass

from app.domain.models import Transaction
from app.domain.money import format_inr
from app.pipeline.convert import ConvertedPage


@dataclass(frozen=True)
class Issue:
    kind: str  # balance_mismatch | closing_mismatch | page_break
    message: str  # quotes amounts: database and LLM only, never logs
    row: int | None = None  # 1-based row on its page; None = the page as a whole

    def as_dict(self) -> dict:
        return asdict(self)


def check_running_balance(
    opening: int, transactions: list[Transaction], *, kind: str = "balance_mismatch"
) -> list[Issue]:
    issues = []
    previous = opening
    for number, t in enumerate(transactions, start=1):
        expected = previous + (t.credit or 0) - (t.debit or 0)
        if expected != t.balance:
            difference = t.balance - expected
            amount = t.debit or t.credit or 0
            hint = " (debit and credit look swapped)" if abs(difference) == 2 * amount else ""
            issues.append(
                Issue(
                    kind,
                    f"row {number}: {format_inr(previous)}"
                    f" + {format_inr(t.credit or 0)} - {format_inr(t.debit or 0)}"
                    f" = {format_inr(expected)}, but the printed balance is"
                    f" {format_inr(t.balance)} (difference {format_inr(difference)}){hint}",
                    row=number,
                )
            )
        # Carry on from the PRINTED balance, so one misread row gives one issue,
        # not a cascade of issues on every row after it.
        previous = t.balance
    return issues


def check_page(page: ConvertedPage) -> list[Issue]:
    txns = page.transactions
    if not txns:
        o, c = page.opening_balance, page.closing_balance
        if o is not None and c is not None and o != c:
            return [
                Issue(
                    "closing_mismatch",
                    f"no rows, but opening {format_inr(o)} differs from closing {format_inr(c)}",
                )
            ]
        return []

    if page.opening_balance is not None:
        opening = page.opening_balance
    else:
        # Not printed on this page: work it out from row 1. Row 1 then can't be checked
        # here; check_continuity checks it against the previous page.
        first = txns[0]
        opening = first.balance - (first.credit or 0) + (first.debit or 0)

    issues = check_running_balance(opening, txns)

    last = txns[-1].balance
    if page.closing_balance is not None and page.closing_balance != last:
        issues.append(
            Issue(
                "closing_mismatch",
                f"printed closing balance {format_inr(page.closing_balance)} differs from"
                f" the last row's balance {format_inr(last)}",
            )
        )
    return issues


def _ending_balance(page: ConvertedPage) -> int | None:
    if page.transactions:
        return page.transactions[-1].balance
    return page.closing_balance if page.closing_balance is not None else page.opening_balance


def check_continuity(pages: list[ConvertedPage | None]) -> dict[int, list[Issue]]:
    """Does each page start where the previous one ended? Keys are 1-based page numbers.
    Pages that failed (None) are skipped, along with the check across them."""
    found: dict[int, list[Issue]] = {}
    for index in range(1, len(pages)):
        previous, current = pages[index - 1], pages[index]
        if previous is None or current is None:
            continue
        end = _ending_balance(previous)
        if end is None:
            continue
        number = index + 1

        if current.opening_balance is not None:
            if current.opening_balance != end:
                found[number] = [
                    Issue(
                        "page_break",
                        f"page opens at {format_inr(current.opening_balance)} but page"
                        f" {number - 1} ended at {format_inr(end)}",
                    )
                ]
        elif current.transactions:
            issues = check_running_balance(end, current.transactions[:1], kind="page_break")
            if issues:
                found[number] = issues
    return found
