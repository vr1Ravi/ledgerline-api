"""Generate a realistic, fictional Indian bank statement PDF plus its answer key.

The bank, company and every number are made up, and each page says so in its footer.
The answer key matches app.domain.models.Statement, so it can grade extraction later.

    uv run python tests/statement_factory.py      # writes eval/samples/
"""

import io
import json
import random
import textwrap
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.domain.money import format_inr

BANK = "DECCAN COMMERCIAL BANK LTD"
HOLDER = "MEHTA FRESH FOODS PVT LTD"
ACCOUNT_LAST4 = "4417"
ROWS_PER_PAGE = 24

MERCHANTS = ["SWIGGY", "ZOMATO", "BIGBASKET", "RELIANCE FRESH", "DMART", "BLINKIT", "AMAZON"]
SUPPLIERS = ["FRESH FARM SUPPLIES", "SHREE BALAJI TRADERS", "NANDI DAIRY", "KAVERI PACKAGING"]
CUSTOMERS = ["HOTEL ANNAPURNA", "CAFE MOCHA LLP", "GREEN LEAF RESTAURANT", "TAJ CATERERS"]
VPAS = ["okaxis", "okhdfcbank", "oksbi", "ybl", "paytm"]


@dataclass
class Txn:
    date: date
    narration: str
    reference: str | None
    debit: int | None  # paise
    credit: int | None
    balance: int = 0


@dataclass
class Page:
    page_number: int
    opening_balance: int
    closing_balance: int
    transactions: list[Txn] = field(default_factory=list)


def _paise(rng: random.Random, low_rupees: int, high_rupees: int, round_to: int = 0) -> int:
    rupees = rng.randint(low_rupees, high_rupees)
    if round_to:
        return (rupees // round_to) * round_to * 100
    return rupees * 100 + rng.choice([0, 0, 0, rng.randint(1, 99)])


def _ref(rng: random.Random, digits: int) -> str:
    return "".join(rng.choice("0123456789") for _ in range(digits))


def _random_txn(rng: random.Random, day: date) -> Txn:
    kind = rng.choices(
        ["upi", "neft_in", "neft_out", "imps", "atm", "pos", "chq_dep", "chq_paid", "emi", "gst"],
        weights=[30, 14, 12, 8, 5, 8, 5, 6, 2, 2],
    )[0]
    match kind:
        case "upi":
            m = rng.choice(MERCHANTS)
            narration = f"UPI/{_ref(rng, 12)}/{m}/{m.lower().replace(' ', '')}@{rng.choice(VPAS)}"
            return Txn(day, narration, None, _paise(rng, 80, 4500), None)
        case "neft_in":
            c = rng.choice(CUSTOMERS)
            ref = f"N{_ref(rng, 9)}"
            narration = f"NEFT CR-ICIC0000{_ref(rng, 3)}-{c}-{ref}"
            return Txn(day, narration, ref, None, _paise(rng, 8000, 185000))
        case "neft_out":
            s = rng.choice(SUPPLIERS)
            ref = f"N{_ref(rng, 9)}"
            narration = f"NEFT DR-SBIN000{_ref(rng, 4)}-{s}-{ref}"
            return Txn(day, narration, ref, _paise(rng, 5000, 90000), None)
        case "imps":
            c = rng.choice(CUSTOMERS + SUPPLIERS)
            ref = _ref(rng, 12)
            if rng.random() < 0.5:
                return Txn(day, f"IMPS-{ref}-{c}-RECEIVED", ref, None, _paise(rng, 1000, 40000))
            return Txn(day, f"IMPS-{ref}-{c}-SENT", ref, _paise(rng, 1000, 40000), None)
        case "atm":
            narration = f"ATM WDL-DCBK ATM {rng.choice(['INDIRANAGAR', 'KORAMANGALA', 'HSR'])}"
            return Txn(day, narration, None, _paise(rng, 2000, 10000, round_to=500), None)
        case "pos":
            m = rng.choice(MERCHANTS)
            return Txn(day, f"POS 4591XXXXXX{_ref(rng, 4)} {m}", None, _paise(rng, 200, 6000), None)
        case "chq_dep":
            chq = _ref(rng, 6)
            narration = f"CHQ DEP-{chq}-{rng.choice(CUSTOMERS)}-CLG"
            return Txn(day, narration, chq, None, _paise(rng, 10000, 120000))
        case "chq_paid":
            chq = _ref(rng, 6)
            return Txn(
                day, f"CHQ PAID-{chq}-{rng.choice(SUPPLIERS)}", chq, _paise(rng, 3000, 60000), None
            )
        case "emi":
            return Txn(day, "ACH D-BAJAJ FINANCE LTD-EMI 11/36", None, 2865000, None)
        case _:
            ref = f"CPIN{_ref(rng, 10)}"
            return Txn(day, f"GST PMT-{ref}-CBIC", ref, _paise(rng, 15000, 60000), None)


def make_statement_data(
    seed: int = 7, n_txns: int = 60, year: int = 2026, month: int = 11
) -> tuple[dict, list[Page]]:
    rng = random.Random(seed)  # same seed -> same statement, every run
    start = date(year, month, 1)
    end = (date(year + month // 12, month % 12 + 1, 1)) - timedelta(days=1)
    days = sorted(start + timedelta(days=rng.randint(0, (end - start).days)) for _ in range(n_txns))

    opening = _paise(rng, 250000, 600000)
    balance = opening
    txns: list[Txn] = []
    for day in days:
        t = _random_txn(rng, day)
        if t.debit and t.debit > balance:  # keep the account positive: flip to a credit
            t.credit, t.debit = t.debit, None
        balance += (t.credit or 0) - (t.debit or 0)
        t.balance = balance
        txns.append(t)

    pages: list[Page] = []
    running = opening
    for i in range(0, len(txns), ROWS_PER_PAGE):
        chunk = txns[i : i + ROWS_PER_PAGE]
        pages.append(Page(len(pages) + 1, running, chunk[-1].balance, chunk))
        running = chunk[-1].balance

    meta = {
        "bank": BANK,
        "account_last4": ACCOUNT_LAST4,
        "period_start": start,
        "period_end": end,
    }
    return meta, pages


def answer_key(meta: dict, pages: list[Page]) -> dict:
    """The correct answer, shaped like app.domain.models.Statement (JSON-safe)."""
    return {
        "bank": meta["bank"],
        "account_last4": meta["account_last4"],
        "period_start": meta["period_start"].isoformat(),
        "period_end": meta["period_end"].isoformat(),
        "pages": [
            {
                "page_number": p.page_number,
                "opening_balance": p.opening_balance,
                "closing_balance": p.closing_balance,
                "transactions": [
                    {
                        "date": t.date.isoformat(),
                        "narration": t.narration,
                        "reference": t.reference,
                        "debit": t.debit,
                        "credit": t.credit,
                        "balance": t.balance,
                    }
                    for t in p.transactions
                ],
            }
            for p in pages
        ],
    }


# --- drawing

COLS = {  # x positions on an A4 page (595 x 842 points)
    "date": 36,
    "narration": 88,
    "ref": 300,
    "value_date": 372,
    "withdrawal_right": 450,
    "deposit_right": 506,
    "balance_right": 562,
}


def _header(c: canvas.Canvas, meta: dict, opening: int, page: Page, total: int) -> float:
    c.setFont("Helvetica-Bold", 13)
    c.drawString(36, 800, BANK)
    c.setFont("Helvetica", 8)
    c.drawString(36, 788, "Branch: Indiranagar, Bengaluru 560038  |  IFSC: DCBK0000417")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(36, 766, "Statement of Account")
    c.setFont("Helvetica", 8)
    c.drawString(36, 752, f"Account Holder: {HOLDER}")
    c.drawString(36, 741, "No. 14, 2nd Cross, HAL 2nd Stage, Bengaluru 560008")
    c.drawString(330, 752, f"Account No: XXXXXXXX{ACCOUNT_LAST4}   Type: Current Account")
    period = f"Statement Period: {meta['period_start']:%d/%m/%Y} to {meta['period_end']:%d/%m/%Y}"
    c.drawString(330, 741, period)
    if page.page_number == 1:
        c.drawString(330, 730, f"Opening Balance: {format_inr(opening)} Cr")

    y = 710
    c.setFont("Helvetica-Bold", 7.5)
    c.drawString(COLS["date"], y, "Date")
    c.drawString(COLS["narration"], y, "Narration")
    c.drawString(COLS["ref"], y, "Chq./Ref.No.")
    c.drawString(COLS["value_date"], y, "Value Dt")
    c.drawRightString(COLS["withdrawal_right"], y, "Withdrawal Amt.")
    c.drawRightString(COLS["deposit_right"], y, "Deposit Amt.")
    c.drawRightString(COLS["balance_right"], y, "Closing Balance")
    c.line(36, y - 4, 562, y - 4)
    return y - 16


def _footer(c: canvas.Canvas, page_number: int, total: int) -> None:
    c.setFont("Helvetica", 6.5)
    c.drawString(36, 30, "SYNTHETIC SAMPLE FOR SOFTWARE TESTING - NOT A REAL BANK STATEMENT")
    c.drawRightString(562, 30, f"Page {page_number} of {total}")


def render_pdf(meta: dict, pages: list[Page]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    total = len(pages)
    for page in pages:
        y = _header(c, meta, pages[0].opening_balance, page, total)
        c.setFont("Helvetica", 7.5)
        for t in page.transactions:
            lines = textwrap.wrap(t.narration, width=40)[:2]  # long narrations wrap, like real ones
            c.drawString(COLS["date"], y, f"{t.date:%d/%m/%y}")
            c.drawString(COLS["narration"], y, lines[0])
            c.drawString(COLS["ref"], y, (t.reference or "")[:14])
            c.drawString(COLS["value_date"], y, f"{t.date:%d/%m/%y}")
            if t.debit:
                c.drawRightString(COLS["withdrawal_right"], y, format_inr(t.debit))
            if t.credit:
                c.drawRightString(COLS["deposit_right"], y, format_inr(t.credit))
            c.drawRightString(COLS["balance_right"], y, format_inr(t.balance))
            for extra in lines[1:]:
                y -= 10
                c.drawString(COLS["narration"], y, extra)
            y -= 14

        if page.page_number == total:
            all_txns = [t for p in pages for t in p.transactions]
            debits = [t.debit for t in all_txns if t.debit]
            credits = [t.credit for t in all_txns if t.credit]
            y -= 10
            c.setFont("Helvetica-Bold", 8)
            c.drawString(36, y, "STATEMENT SUMMARY")
            c.setFont("Helvetica", 7.5)
            c.drawString(36, y - 12, f"Opening Balance: {format_inr(pages[0].opening_balance)}")
            c.drawString(
                200, y - 12, f"Dr Count: {len(debits)}   Debits: {format_inr(sum(debits))}"
            )
            c.drawString(36, y - 24, f"Closing Balance: {format_inr(page.closing_balance)}")
            c.drawString(
                200, y - 24, f"Cr Count: {len(credits)}   Credits: {format_inr(sum(credits))}"
            )

        _footer(c, page.page_number, total)
        c.showPage()
    c.save()
    return buf.getvalue()


def make_statement(seed: int = 7, n_txns: int = 60) -> tuple[bytes, dict]:
    """(pdf_bytes, answer_key). Same seed, same statement."""
    meta, pages = make_statement_data(seed=seed, n_txns=n_txns)
    return render_pdf(meta, pages), answer_key(meta, pages)


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[1] / "eval" / "samples"
    out.mkdir(parents=True, exist_ok=True)
    pdf, key = make_statement()
    (out / "statement_nov26.pdf").write_bytes(pdf)
    (out / "statement_nov26.expected.json").write_text(json.dumps(key, indent=2) + "\n")
    rows = sum(len(p["transactions"]) for p in key["pages"])
    print(f"wrote {out}/statement_nov26.pdf ({len(key['pages'])} pages, {rows} rows)")
