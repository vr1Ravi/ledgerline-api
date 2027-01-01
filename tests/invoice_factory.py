"""Generate a realistic, fictional GST tax invoice PDF plus the values it prints.

The businesses, GSTINs and numbers are made up (the GSTINs have valid check characters,
so they pass validation), and the footer says so.

    uv run python tests/invoice_factory.py      # writes eval/samples/invoice_*.pdf + answers
"""

import io
import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.domain.money import format_inr

SUPPLIER = ("SHREE BALAJI TRADERS", "29AAGCD4821M1ZB", "Karnataka")  # Bengaluru
BUYER_SAME_STATE = ("MEHTA FRESH FOODS PVT LTD", "29BDQPS7310H1Z1", "29-Karnataka")
BUYER_OTHER_STATE = ("KONKAN CATERERS LLP", "27AAACR5055K1Z7", "27-Maharashtra")


@dataclass(frozen=True)
class Line:
    description: str
    hsn: str
    quantity: str
    rate: int  # paise
    gst_percent: int
    discount: int = 0  # paise

    @property
    def taxable(self) -> int:
        return _round(Decimal(self.quantity) * self.rate) - self.discount

    @property
    def tax(self) -> int:
        return _round(Decimal(self.taxable * self.gst_percent) / 100)


LINES = [
    Line("Basmati rice 25 kg bag", "1006", "4", 180000, 5),
    Line("Corrugated boxes 5-ply", "4819", "250", 1840, 18),
    Line("Steel storage rack", "9403", "2", 649900, 18, discount=50000),
]


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def invoice_values(*, inter_state: bool = False) -> dict:
    """What the invoice prints, as the LLM should copy it (strings, as in LLMInvoice)."""
    buyer = BUYER_OTHER_STATE if inter_state else BUYER_SAME_STATE
    taxable = sum(line.taxable for line in LINES)
    tax = sum(line.tax for line in LINES)
    half = sum(line.tax // 2 for line in LINES)  # CGST and SGST each charge half, per line
    exact = taxable + tax
    total = _round(Decimal(exact) / 100) * 100  # rounded to the rupee
    return {
        "invoice_number": "SBT/26-27/0417",
        "invoice_date": "18/11/2026",
        "supplier_gstin": SUPPLIER[1],
        "buyer_gstin": buyer[1],
        "place_of_supply": buyer[2],
        "line_items": [
            {
                "description": line.description,
                "hsn": line.hsn,
                "quantity": line.quantity,
                "rate": format_inr(line.rate),
                "discount": format_inr(line.discount) if line.discount else None,
                "gst_rate": f"{line.gst_percent}%",
                "taxable_value": format_inr(line.taxable),
            }
            for line in LINES
        ],
        "taxable_total": format_inr(taxable),
        "cgst": None if inter_state else format_inr(half),
        "sgst": None if inter_state else format_inr(tax - half),
        "igst": format_inr(tax) if inter_state else None,
        "round_off": format_inr(total - exact),
        "total": format_inr(total),
    }


def invoice_expected(*, inter_state: bool = False) -> dict:
    """The answer key in paise, the shape eval.score compares against. Built from LINES
    directly, not from the app's own parsing, so it can catch a parsing bug."""
    buyer = BUYER_OTHER_STATE if inter_state else BUYER_SAME_STATE
    taxable = sum(line.taxable for line in LINES)
    tax = sum(line.tax for line in LINES)
    half = sum(line.tax // 2 for line in LINES)
    total = _round(Decimal(taxable + tax) / 100) * 100
    return {
        "invoice": {
            "invoice_number": "SBT/26-27/0417",
            "invoice_date": "2026-11-18",
            "supplier_gstin": SUPPLIER[1],
            "buyer_gstin": buyer[1],
            "place_of_supply": buyer[1][:2],
            "taxable_total": taxable,
            "cgst": 0 if inter_state else half,
            "sgst": 0 if inter_state else tax - half,
            "igst": tax if inter_state else 0,
            "round_off": total - (taxable + tax),
            "total": total,
        },
        "line_items": [
            {
                "hsn": line.hsn,
                "quantity": line.quantity,
                "rate": line.rate,
                "discount": line.discount,
                "gst_rate": str(line.gst_percent),
                "taxable_value": line.taxable,
            }
            for line in LINES
        ],
    }


def make_invoice(*, inter_state: bool = False) -> tuple[bytes, dict]:
    """A one-page invoice PDF and the values printed on it."""
    v = invoice_values(inter_state=inter_state)
    buyer = BUYER_OTHER_STATE if inter_state else BUYER_SAME_STATE

    text = [
        "TAX INVOICE",
        f"{SUPPLIER[0]}, 14 Old Market Road, Bengaluru 560002, {SUPPLIER[2]}",
        f"GSTIN: {SUPPLIER[1]}",
        f"Invoice No: {v['invoice_number']}     Date: {v['invoice_date']}",
        f"Bill to: {buyer[0]}     GSTIN: {buyer[1]}",
        f"Place of Supply: {v['place_of_supply']}",
        "",
        "#  Description               HSN    Qty   Rate       Disc      GST   Taxable Value",
    ]
    for n, item in enumerate(v["line_items"], start=1):
        text.append(
            f"{n}  {item['description']:<25} {item['hsn']:<6} {item['quantity']:>4}"
            f"  {item['rate']:>10} {item['discount'] or '-':>9}  {item['gst_rate']:>4}"
            f"  {item['taxable_value']:>12}"
        )
    text += ["", f"Taxable Value: {v['taxable_total']}"]
    if inter_state:
        text.append(f"IGST: {v['igst']}")
    else:
        text += [f"CGST: {v['cgst']}", f"SGST: {v['sgst']}"]
    text += [
        f"Round Off: {v['round_off']}",
        f"Total: {v['total']}",
        "",
        "Synthetic test document generated by Ledgerline. Not a real invoice.",
    ]

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Courier", 8)
    y = 800
    for line in text:
        c.drawString(40, y, line)
        y -= 14
    c.showPage()
    c.save()
    return buf.getvalue(), v


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "eval" / "samples"
    out.mkdir(parents=True, exist_ok=True)
    for name, inter in (("invoice_intra", False), ("invoice_inter", True)):
        pdf, _printed = make_invoice(inter_state=inter)
        expected = invoice_expected(inter_state=inter)
        (out / f"{name}.pdf").write_bytes(pdf)
        (out / f"{name}.expected.json").write_text(json.dumps(expected, indent=2) + "\n")
        print(f"wrote {out / name}.pdf")
