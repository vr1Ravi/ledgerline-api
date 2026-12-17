"""Guess the document type from its text with keyword rules. No LLM."""

from enum import StrEnum


class DocType(StrEnum):
    BANK_STATEMENT = "bank_statement"
    GST_INVOICE = "gst_invoice"
    UNKNOWN = "unknown"


_KEYWORDS = {
    DocType.BANK_STATEMENT: (
        "opening balance",
        "closing balance",
        "statement of account",
        "account statement",
        "ifsc",
        "withdrawal",
        "deposit",
        "narration",
        "value date",
    ),
    DocType.GST_INVOICE: (
        "tax invoice",
        "invoice no",
        "hsn",
        "taxable value",
        "place of supply",
        "cgst",
        "sgst",
        "igst",
        "gstin",
    ),
}

MIN_HITS = 2


def keyword_hits(text: str) -> dict[DocType, int]:
    lowered = " ".join(text.lower().split())  # collapse newlines and double spaces
    return {
        doc_type: sum(1 for word in words if word in lowered)
        for doc_type, words in _KEYWORDS.items()
    }


def detect_doc_type(text: str) -> DocType:
    hits = keyword_hits(text)
    bank = hits[DocType.BANK_STATEMENT]
    invoice = hits[DocType.GST_INVOICE]

    if max(bank, invoice) < MIN_HITS or bank == invoice:
        return DocType.UNKNOWN  # scanned PDF (no text), or genuinely unclear
    return DocType.BANK_STATEMENT if bank > invoice else DocType.GST_INVOICE
