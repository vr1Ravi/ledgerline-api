"""What we ask the LLM to return. Deliberately loose: amounts and dates stay strings
exactly as printed. Code converts them to the strict domain models later (week 2)."""

from pydantic import BaseModel, Field


class LLMRow(BaseModel):
    date: str
    narration: str
    reference: str | None = None
    debit: str | None = None
    credit: str | None = None
    balance: str | None = None


class LLMPage(BaseModel):
    opening_balance: str | None = None
    closing_balance: str | None = None
    rows: list[LLMRow] = Field(default_factory=list)


class LLMLineItem(BaseModel):
    description: str
    hsn: str | None = None
    quantity: str
    rate: str
    discount: str | None = None
    gst_rate: str | None = None
    taxable_value: str


class LLMInvoice(BaseModel):
    invoice_number: str
    invoice_date: str
    supplier_gstin: str
    buyer_gstin: str | None = None
    place_of_supply: str | None = None
    line_items: list[LLMLineItem] = Field(default_factory=list)
    taxable_total: str | None = None
    cgst: str | None = None
    sgst: str | None = None
    igst: str | None = None
    round_off: str | None = None
    total: str
