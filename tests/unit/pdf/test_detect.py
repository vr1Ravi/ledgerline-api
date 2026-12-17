import pytest

from app.pdf.detect import DocType, detect_doc_type
from pdf_factory import BANK_TEXT, INVOICE_TEXT


def test_bank_statement():
    assert detect_doc_type(BANK_TEXT) == DocType.BANK_STATEMENT


def test_gst_invoice():
    assert detect_doc_type(INVOICE_TEXT) == DocType.GST_INVOICE


def test_case_and_line_breaks_ignored():
    assert detect_doc_type("OPENING\nBALANCE ... closing   balance") == DocType.BANK_STATEMENT


@pytest.mark.parametrize("text", ["", "   ", "Hello world", "Deposit"])
def test_too_little_text_is_unknown(text):
    # Scanned PDFs have no text layer: they land here until OCR exists.
    assert detect_doc_type(text) == DocType.UNKNOWN


def test_bank_statement_mentioning_gstin_is_still_a_statement():
    # Banks print their own GSTIN on statements. One invoice word must not flip it.
    assert detect_doc_type(BANK_TEXT + "\nBank GSTIN: 27AAACH2702H1Z6") == DocType.BANK_STATEMENT


def test_tie_is_unknown():
    assert detect_doc_type("opening balance closing balance tax invoice hsn") == DocType.UNKNOWN
