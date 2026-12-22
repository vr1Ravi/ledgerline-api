"""Turn the LLM's strings into strict domain objects. The LLM reads; this code decides."""

from dataclasses import dataclass

from pydantic import ValidationError

from app.domain.dates import parse_statement_date
from app.domain.models import Transaction
from app.domain.money import parse_inr_optional
from app.llm.schemas import LLMPage, LLMRow


@dataclass(frozen=True)
class ConvertedPage:
    opening_balance: int | None  # paise, only if printed on this page
    closing_balance: int | None
    transactions: list[Transaction]


class ConversionError(Exception):
    """Some values couldn't be read. problems are written for the LLM to fix.

    They quote document values, so they go back to the LLM and into the database,
    but never into logs.
    """

    def __init__(self, problems: list[str]) -> None:
        super().__init__(f"{len(problems)} values could not be read")
        self.problems = problems


def convert_page(page: LLMPage) -> ConvertedPage:
    problems: list[str] = []
    opening = _amount(page.opening_balance, "opening balance", problems)
    closing = _amount(page.closing_balance, "closing balance", problems)
    transactions = []
    for number, row in enumerate(page.rows, start=1):
        txn = _convert_row(number, row, problems)
        if txn is not None:
            transactions.append(txn)
    if problems:
        raise ConversionError(problems)
    return ConvertedPage(opening, closing, transactions)


def _amount(text: str | None, label: str, problems: list[str]) -> int | None:
    try:
        return parse_inr_optional(text)
    except ValueError:
        problems.append(f"{label}: {text!r} is not an amount")
        return None


def _convert_row(number: int, row: LLMRow, problems: list[str]) -> Transaction | None:
    where = f"row {number}"
    before = len(problems)

    try:
        day = parse_statement_date(row.date)
    except ValueError:
        problems.append(f"{where}: date {row.date!r} is not a valid day/month/year date")
        day = None
    debit = _amount(row.debit, f"{where} debit", problems)
    credit = _amount(row.credit, f"{where} credit", problems)
    balance = _amount(row.balance, f"{where} balance", problems)
    if row.balance is None or (balance is None and len(problems) == before):
        problems.append(f"{where}: balance is missing")

    if len(problems) > before:
        return None

    try:
        return Transaction(
            date=day,
            narration=row.narration,
            reference=(row.reference or "").strip() or None,
            debit=debit or None,  # "0.00" in an empty column means no amount
            credit=credit or None,
            balance=balance,
        )
    except ValidationError as e:
        for err in e.errors(include_input=False):  # never echo the input value
            field = ".".join(str(part) for part in err["loc"]) or "row"
            problems.append(f"{where}: {field}: {err['msg']}")
        return None
