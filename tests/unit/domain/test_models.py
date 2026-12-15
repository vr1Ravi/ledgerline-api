"""Contract for app/domain/models.py

Rule of thumb these tests encode:
    * A model REJECTS a value that is invalid on its own: a float amount, an empty
      narration, an impossible GSTIN, a transaction with both debit and credit.
    * A model ACCEPTS data that is well-formed but doesn't add up: balances that don't
      reconcile, qty x rate != taxable value. Those are flagged later by checks.py
      (week 2) so the user can fix them. Rejecting them here would lose the rows.

Field names are in the factories below; rename them there if yours differ.

    Transaction(date, narration, debit, credit, balance, reference=None)
        amounts are int paise (strict: no floats, no numeric strings)
        exactly one of debit / credit, and it is > 0; balance may be negative
    StatementPage(page_number >= 1, opening_balance, closing_balance, transactions)
    Statement(bank, account_last4, period_start, period_end, pages)
        pages non-empty and numbered 1..n in order; dates inside the period
    LineItem(description, hsn, quantity, rate, gst_rate, taxable_value)
        quantity: Decimal > 0; rate: int paise > 0; gst_rate: Decimal >= 0
    Invoice(invoice_number, invoice_date, supplier_gstin, buyer_gstin, line_items,
            cgst, sgst, igst, total)
        GSTINs normalized and validated; buyer may be None (B2C); at least one line item
"""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.domain.models import Invoice, LineItem, Statement, StatementPage, Transaction

# --- factories


def txn(**overrides):
    fields = {
        "date": date(2026, 11, 18),
        "narration": "NEFT DR-SBIN0004211-FRESH FARM SUPPLIES-N-0981",
        "debit": 2265600,
        "credit": None,
        "balance": 39022415,
        "reference": None,
    }
    fields.update(overrides)
    return Transaction(**fields)


def page(**overrides):
    fields = {
        "page_number": 1,
        "opening_balance": 41288015,
        "closing_balance": 39022415,
        "transactions": [txn()],
    }
    fields.update(overrides)
    return StatementPage(**fields)


def statement(**overrides):
    fields = {
        "bank": "HDFC Bank",
        "account_last4": "4417",
        "period_start": date(2026, 11, 1),
        "period_end": date(2026, 11, 30),
        "pages": [page()],
    }
    fields.update(overrides)
    return Statement(**fields)


def line(**overrides):
    fields = {
        "description": "Basmati rice 25 kg",
        "hsn": "1006",
        "quantity": Decimal(4),
        "rate": 180000,
        "gst_rate": Decimal(5),
        "taxable_value": 720000,
    }
    fields.update(overrides)
    return LineItem(**fields)


def invoice(**overrides):
    fields = {
        "invoice_number": "RT/26-27/2214",
        "invoice_date": date(2026, 11, 17),
        "supplier_gstin": "29ABCPR1234K1ZJ",
        "buyer_gstin": "29AAKCM4821R1ZO",
        "line_items": [line()],
        "cgst": 18000,
        "sgst": 18000,
        "igst": 0,
        "total": 756000,
    }
    fields.update(overrides)
    return Invoice(**fields)


# --- Transaction


def test_debit_transaction():
    t = txn()
    assert t.debit == 2265600 and t.credit is None


def test_credit_transaction():
    t = txn(debit=None, credit=3841260)
    assert t.credit == 3841260 and t.debit is None


def test_both_debit_and_credit_rejected():
    with pytest.raises(ValidationError):
        txn(debit=100, credit=100)


def test_neither_debit_nor_credit_rejected():
    with pytest.raises(ValidationError):
        txn(debit=None, credit=None)


@pytest.mark.parametrize("field", ["debit", "credit"])
@pytest.mark.parametrize("amount", [0, -100])
def test_amount_must_be_positive(field, amount):
    other = "credit" if field == "debit" else "debit"
    with pytest.raises(ValidationError):
        txn(**{field: amount, other: None})


@pytest.mark.parametrize("bad", [1250.5, 1250.0, "125000", Decimal(125000)])
def test_amounts_are_strict_ints(bad):
    # 1250.0 and "125000" would be silently coerced in Pydantic's lax mode. Don't allow it:
    # anything that isn't already int paise means a parsing step was skipped.
    with pytest.raises(ValidationError):
        txn(debit=bad)


@pytest.mark.parametrize("bad", [1250.0, "39022415"])
def test_balance_is_strict_int(bad):
    with pytest.raises(ValidationError):
        txn(balance=bad)


def test_balance_may_be_negative():
    # Overdraft / cash-credit accounts go below zero.
    assert txn(balance=-500000).balance == -500000


def test_narration_is_stripped():
    assert txn(narration="  UPI/431876520113/ZOMATO  ").narration == "UPI/431876520113/ZOMATO"


@pytest.mark.parametrize("bad", ["", "   "])
def test_narration_required(bad):
    with pytest.raises(ValidationError):
        txn(narration=bad)


def test_date_is_a_date_not_a_string():
    with pytest.raises(ValidationError):
        txn(date="18/11/26")  # parsing belongs in dates.py, not in the model


def test_reference_optional():
    assert txn(reference="CHQ 004417").reference == "CHQ 004417"


# --- StatementPage


def test_page_number_starts_at_one():
    with pytest.raises(ValidationError):
        page(page_number=0)


def test_page_may_have_no_transactions():
    # Summary or cover pages exist. Opening must then equal closing, but that's a check.
    assert page(transactions=[], closing_balance=41288015).transactions == []


def test_page_that_does_not_reconcile_is_still_accepted():
    # 412,880.15 - 22,656.00 = 390,224.15, but the page claims 388,224.15.
    # This must construct: checks.py flags it so the user can fix the row.
    p = page(closing_balance=38822415)
    assert p.closing_balance == 38822415


def test_page_balances_strict_ints():
    with pytest.raises(ValidationError):
        page(opening_balance=412880.15)


# --- Statement


def test_statement_ok():
    s = statement(pages=[page(page_number=1), page(page_number=2)])
    assert len(s.pages) == 2


def test_statement_needs_pages():
    with pytest.raises(ValidationError):
        statement(pages=[])


@pytest.mark.parametrize("numbers", [[2], [1, 3], [2, 1], [1, 1]])
def test_pages_numbered_one_to_n_in_order(numbers):
    with pytest.raises(ValidationError):
        statement(pages=[page(page_number=n) for n in numbers])


def test_period_start_not_after_end():
    with pytest.raises(ValidationError):
        statement(period_start=date(2026, 12, 1), period_end=date(2026, 11, 30))


def test_transaction_outside_period_rejected():
    stray = page(transactions=[txn(date=date(2026, 12, 2))])
    with pytest.raises(ValidationError):
        statement(pages=[stray])


@pytest.mark.parametrize("bad", ["417", "44170", "44a7", ""])
def test_account_last4_is_four_digits(bad):
    with pytest.raises(ValidationError):
        statement(account_last4=bad)


# --- LineItem


def test_fractional_quantity_allowed():
    # 2.5 kg of paneer is a normal line.
    assert line(quantity=Decimal("2.5")).quantity == Decimal("2.5")


@pytest.mark.parametrize("bad", [Decimal(0), Decimal(-1)])
def test_quantity_positive(bad):
    with pytest.raises(ValidationError):
        line(quantity=bad)


def test_quantity_not_float():
    with pytest.raises(ValidationError):
        line(quantity=2.5)


@pytest.mark.parametrize("hsn", ["1006", "100630", "10063020", "996331"])
def test_hsn_or_sac_lengths(hsn):
    assert line(hsn=hsn).hsn == hsn


@pytest.mark.parametrize("bad", ["", "10", "100", "10063", "1006302012", "10O6"])
def test_hsn_invalid(bad):
    with pytest.raises(ValidationError):
        line(hsn=bad)


def test_negative_gst_rate_rejected():
    with pytest.raises(ValidationError):
        line(gst_rate=Decimal(-5))


def test_line_that_does_not_multiply_is_still_accepted():
    # 4 x 1,800 = 7,200, but the invoice printed 7,000. checks.py flags it.
    assert line(taxable_value=700000).taxable_value == 700000


# --- Invoice


def test_invoice_ok():
    inv = invoice()
    assert inv.supplier_gstin == "29ABCPR1234K1ZJ"


def test_gstin_normalized():
    assert invoice(supplier_gstin=" 29abcpr1234k1zj ").supplier_gstin == "29ABCPR1234K1ZJ"


@pytest.mark.parametrize("field", ["supplier_gstin", "buyer_gstin"])
def test_invalid_gstin_rejected(field):
    with pytest.raises(ValidationError):
        invoice(**{field: "29AAKCM4821R1Z5"})  # bad check character


def test_b2c_invoice_has_no_buyer_gstin():
    assert invoice(buyer_gstin=None).buyer_gstin is None


def test_supplier_gstin_required():
    with pytest.raises(ValidationError):
        invoice(supplier_gstin=None)


def test_invoice_needs_line_items():
    with pytest.raises(ValidationError):
        invoice(line_items=[])


@pytest.mark.parametrize("field", ["cgst", "sgst", "igst", "total"])
def test_invoice_amounts_strict_ints(field):
    with pytest.raises(ValidationError):
        invoice(**{field: 180.0})


@pytest.mark.parametrize("field", ["cgst", "sgst", "igst"])
def test_tax_not_negative(field):
    with pytest.raises(ValidationError):
        invoice(**{field: -1})


@pytest.mark.parametrize("bad", ["", "   "])
def test_invoice_number_required(bad):
    with pytest.raises(ValidationError):
        invoice(invoice_number=bad)
