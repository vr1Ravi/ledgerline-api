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
