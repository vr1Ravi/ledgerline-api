"""Strict domain models. Reject what is invalid on its own; accept what doesn't add up."""

import datetime as dt
from decimal import Decimal
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    model_validator,
)

from app.domain.gstin import is_valid_gstin, normalize_gstin

# --- reusable field types

Paise = StrictInt
PositivePaise = Annotated[StrictInt, Field(gt=0)]
NonNegativePaise = Annotated[StrictInt, Field(ge=0)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Last4 = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")]
Hsn = Annotated[str, StringConstraints(pattern=r"^(?:[0-9]{4}|[0-9]{6}|[0-9]{8})$")]


def _check_gstin(value: str) -> str:
    gstin = normalize_gstin(value)
    if not is_valid_gstin(gstin):
        raise ValueError("invalid GSTIN")
    return gstin


Gstin = Annotated[str, AfterValidator(_check_gstin)]


class DomainModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


# --- bank statement
class Transaction(DomainModel):
    date: dt.date
    narration: Text
    debit: PositivePaise | None = None
    credit: PositivePaise | None = None
    balance: Paise
    reference: Text | None = None

    @model_validator(mode="after")
    def _exactly_one_side(self) -> Self:
        if (self.debit is None) == (self.credit is None):
            raise ValueError("exactly one of debit or credit must be set")
        return self


class StatementPage(DomainModel):
    page_number: Annotated[StrictInt, Field(ge=1)]
    opening_balance: Paise
    closing_balance: Paise
    transactions: list[Transaction]


class Statement(DomainModel):
    bank: Text
    account_last4: Last4
    period_start: dt.date
    period_end: dt.date
    pages: Annotated[list[StatementPage], Field(min_length=1)]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.period_start > self.period_end:
            raise ValueError("period_start is after period_end")

        numbers = [p.page_number for p in self.pages]
        if numbers != list(range(1, len(numbers) + 1)):
            raise ValueError(f"pages must be numbered 1..n in order, got {numbers}")

        for p in self.pages:
            for t in p.transactions:
                if not self.period_start <= t.date <= self.period_end:
                    raise ValueError(f"page {p.page_number}: {t.date} is outside the period")
        return self


# --- GST invoice


class LineItem(DomainModel):
    description: Text
    hsn: Hsn
    quantity: Annotated[Decimal, Field(gt=0)]
    rate: PositivePaise
    gst_rate: Annotated[Decimal, Field(ge=0)]
    taxable_value: NonNegativePaise
    discount: NonNegativePaise = 0


class Invoice(DomainModel):
    invoice_number: Text
    invoice_date: dt.date
    supplier_gstin: Gstin
    buyer_gstin: Gstin | None = None  # None = B2C
    line_items: Annotated[list[LineItem], Field(min_length=1)]
    cgst: NonNegativePaise
    sgst: NonNegativePaise
    igst: NonNegativePaise
    total: NonNegativePaise
