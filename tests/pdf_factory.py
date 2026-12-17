"""Build small real PDFs for tests, so no binary fixtures live in git."""

import io

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas


def make_pdf(pages: list[str], password: str | None = None) -> bytes:
    """One PDF page per string; each line of the string is a line of text."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for text in pages:
        y = 800
        for line in text.splitlines():
            c.drawString(72, y, line)
            y -= 16
        c.showPage()
    c.save()
    data = buf.getvalue()

    if password is None:
        return data

    # Encrypt with AES-256, like real bank statements, so the crypto path is tested.
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    writer.encrypt(password, algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


BANK_TEXT = (
    "HDFC BANK\nStatement of Account\nIFSC: HDFC0001234\n"
    "Opening Balance 4,12,880.15\nDate Narration Withdrawal Deposit Closing Balance"
)
INVOICE_TEXT = (
    "TAX INVOICE\nGSTIN: 29ABCPR1234K1ZJ\nInvoice No: RT/26-27/2214\n"
    "HSN Qty Rate Taxable Value CGST SGST\nPlace of Supply: Karnataka"
)
