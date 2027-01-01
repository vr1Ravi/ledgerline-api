from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from app.store.tables import JobPageRow

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ClientCreate(BaseModel):
    name: Name
    gstin: str | None = None


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    gstin: str | None
    created_at: datetime


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    client_id: UUID
    original_filename: str
    size_bytes: int
    sha256: str
    status: str
    created_at: datetime
    duplicate: bool = False
    page_count: int | None
    doc_type: str


class UnlockRequest(BaseModel):
    # SecretStr: shows as '**********' if the model is ever printed or logged.
    password: SecretStr = Field(min_length=1, max_length=128)


class TransactionOut(BaseModel):
    date: date
    narration: str
    reference: str | None
    debit: int | None  # paise
    credit: int | None
    balance: int
    needs_review: bool
    review_reason: str | None


class LineItemOut(BaseModel):
    description: str
    hsn: str
    quantity: Decimal
    rate: int  # paise per unit
    discount: int
    gst_rate: Decimal  # percent: 18 means 18%
    taxable_value: int
    needs_review: bool
    review_reason: str | None


class InvoiceOut(BaseModel):
    invoice_number: str
    invoice_date: date
    supplier_gstin: str
    buyer_gstin: str | None
    place_of_supply: str | None  # state code, e.g. "29"
    taxable_total: int | None  # paise, if printed
    cgst: int
    sgst: int
    igst: int
    round_off: int
    total: int


class IssueOut(BaseModel):
    kind: str
    message: str
    row: int | None


class JobPageOut(BaseModel):
    page_number: int
    status: str  # done | needs_review | failed
    error: str | None
    attempts: int
    opening_balance: int | None = None
    closing_balance: int | None = None
    transactions: list[TransactionOut] = []
    invoice: InvoiceOut | None = None  # GST invoices: the whole invoice is page 1
    line_items: list[LineItemOut] = []
    issues: list[IssueOut] = []

    @classmethod
    def from_row(cls, row: JobPageRow) -> "JobPageOut":
        return cls(
            page_number=row.page_number,
            status=row.status,
            error=row.error,
            attempts=row.attempts,
            **(row.result or {}),
        )


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    status: str
    error: str | None
    pages_total: int | None
    pages_done: int
    pages_failed: int
    pages_needing_review: int = 0
    cost_paise: int = 0
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    pages: list[JobPageOut] = []


class ModelUsageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    model: str
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost_paise: int


class UsageOut(BaseModel):
    client_id: UUID
    month: str  # YYYY-MM, in UTC
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost_paise: int
    by_model: list[ModelUsageOut]
