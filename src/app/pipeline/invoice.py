"""GST invoices: turn the LLM's strings into paise, then check that the invoice adds up
and charges the right kind of tax. Pure functions: no LLM, no database.

An invoice is short, so the job reads the whole document in one LLM call.
"""

import datetime as dt
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import ValidationError

from app.domain.dates import parse_statement_date
from app.domain.gstin import gstin_problem, normalize_gstin, state_code_from_text, state_name
from app.domain.models import LineItem
from app.domain.money import format_inr, parse_inr, parse_inr_optional
from app.llm.schemas import LLMInvoice, LLMLineItem
from app.pipeline.checks import Issue
from app.pipeline.convert import ConversionError
from app.pipeline.results import add_issues

# Invoices round tax per line, or per rate, or on the total, so a few paise can differ
# from our sum. Anything above Rs 1 is a real error.
TAX_TOLERANCE_PAISE = 100

_DECIMAL = re.compile(r"\d+(?:\.\d+)?", re.ASCII)


@dataclass(frozen=True)
class ConvertedInvoice:
    invoice_number: str
    invoice_date: dt.date
    supplier_gstin: str  # normalized but NOT validated: check_invoice flags a bad one
    buyer_gstin: str | None  # None = sold to a consumer (B2C)
    place_of_supply: str | None  # state code like "29", if one could be read
    line_items: list[LineItem]
    taxable_total: int | None  # paise, only if printed
    cgst: int
    sgst: int
    igst: int
    round_off: int
    total: int


def convert_invoice(inv: LLMInvoice) -> ConvertedInvoice:
    problems: list[str] = []

    number = inv.invoice_number.strip()
    if not number:
        problems.append("invoice number is missing")
    try:
        day = parse_statement_date(inv.invoice_date)
    except ValueError:
        problems.append(f"invoice date {inv.invoice_date!r} is not a valid day/month/year date")
        day = None
    supplier = normalize_gstin(inv.supplier_gstin)
    if not supplier:
        problems.append("supplier GSTIN is missing")
    buyer = normalize_gstin(inv.buyer_gstin or "") or None
    place = state_code_from_text(inv.place_of_supply) if inv.place_of_supply else None

    items = []
    for n, line in enumerate(inv.line_items, start=1):
        item = _convert_line(n, line, problems)
        if item is not None:
            items.append(item)
    if not inv.line_items:
        problems.append("no line items found")

    taxable_total = _amount(inv.taxable_total, "taxable total", problems)
    cgst = _amount(inv.cgst, "CGST", problems)
    sgst = _amount(inv.sgst, "SGST", problems)
    igst = _amount(inv.igst, "IGST", problems)
    round_off = _amount(inv.round_off, "round off", problems)
    total = _amount(inv.total, "total", problems)
    if total is None and not any(p.startswith("total:") for p in problems):
        problems.append("total is missing")

    if problems:
        raise ConversionError(problems)
    return ConvertedInvoice(
        invoice_number=number,
        invoice_date=day,
        supplier_gstin=supplier,
        buyer_gstin=buyer,
        place_of_supply=place,
        line_items=items,
        taxable_total=taxable_total,
        cgst=cgst or 0,
        sgst=sgst or 0,
        igst=igst or 0,
        round_off=round_off or 0,
        total=total,
    )


def parse_quantity(text: str) -> Decimal:
    s = text.strip().replace(",", "")
    if not _DECIMAL.fullmatch(s):
        raise ValueError(f"not a quantity: {text!r}")
    return Decimal(s)


def parse_percent(text: str) -> Decimal:
    """ "18%", "18", "9% + 9%" (CGST + SGST printed separately) -> total percent."""
    total = Decimal(0)
    for part in text.split("+"):
        s = part.strip().removesuffix("%").strip()
        if not _DECIMAL.fullmatch(s):
            raise ValueError(f"not a percentage: {text!r}")
        total += Decimal(s)
    return total


def _amount(text: str | None, label: str, problems: list[str]) -> int | None:
    try:
        return parse_inr_optional(text)
    except ValueError:
        problems.append(f"{label}: {text!r} is not an amount")
        return None


def _convert_line(n: int, line: LLMLineItem, problems: list[str]) -> LineItem | None:
    where = f"line {n}"
    before = len(problems)

    try:
        quantity = parse_quantity(line.quantity)
    except ValueError:
        problems.append(f"{where}: quantity {line.quantity!r} is not a number")
        quantity = None

    try:
        rate = parse_inr(line.rate)
    except ValueError:
        problems.append(f"{where}: rate {line.rate!r} is not an amount")
        rate = None
    try:
        taxable = parse_inr(line.taxable_value)
    except ValueError:
        problems.append(f"{where}: taxable value {line.taxable_value!r} is not an amount")
        taxable = None
    discount = _amount(line.discount, f"{where} discount", problems)
    if line.gst_rate is None:
        problems.append(f"{where}: GST rate is missing")
        gst_rate = None
    else:
        try:
            gst_rate = parse_percent(line.gst_rate)
        except ValueError:
            problems.append(f"{where}: GST rate {line.gst_rate!r} is not a percentage")
            gst_rate = None
    if len(problems) > before:
        return None

    try:
        return LineItem(
            description=line.description,
            hsn="".join((line.hsn or "").split()),
            quantity=quantity,
            rate=rate,
            discount=discount or 0,
            gst_rate=gst_rate,
            taxable_value=taxable,
        )
    except ValidationError as e:
        for err in e.errors(include_input=False):  # never echo the input value
            field = ".".join(str(part) for part in err["loc"]) or "line"
            problems.append(f"{where}: {field}: {err['msg']}")
        return None


# --- check


def check_invoice(inv: ConvertedInvoice) -> list[Issue]:
    issues = _check_gstins(inv)
    issues += _check_lines(inv.line_items)

    lines_total = sum(item.taxable_value for item in inv.line_items)
    if inv.taxable_total is not None and inv.taxable_total != lines_total:
        issues.append(
            Issue(
                "taxable_total_mismatch",
                f"line taxable values add up to {format_inr(lines_total)}, but the printed"
                f" taxable total is {format_inr(inv.taxable_total)}"
                f" (difference {format_inr(inv.taxable_total - lines_total)})",
            )
        )

    # Carry on from the PRINTED taxable total, so one misread line isn't reported twice.
    taxable = inv.taxable_total if inv.taxable_total is not None else lines_total

    issues += _check_tax_type(inv)
    issues += _check_tax_amount(inv)

    tax = inv.cgst + inv.sgst + inv.igst
    expected = taxable + tax + inv.round_off
    if expected != inv.total:
        issues.append(
            Issue(
                "total_mismatch",
                f"taxable {format_inr(taxable)} + tax {format_inr(tax)}"
                f" + round off {format_inr(inv.round_off)} = {format_inr(expected)}, but the"
                f" printed total is {format_inr(inv.total)}"
                f" (difference {format_inr(inv.total - expected)})",
            )
        )
    return issues


def expected_taxable(item: LineItem) -> int:
    """quantity x rate - discount, rounded half-up to the paisa."""
    return _round_paise(item.quantity * item.rate) - item.discount


def _round_paise(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _check_gstins(inv: ConvertedInvoice) -> list[Issue]:
    issues = []
    for party, gstin in (("supplier", inv.supplier_gstin), ("buyer", inv.buyer_gstin)):
        if gstin is None:
            continue
        problem = gstin_problem(gstin)
        if problem is not None:
            issues.append(Issue("invalid_gstin", f"{party} GSTIN {gstin}: {problem}"))
    return issues


def _check_lines(items: list[LineItem]) -> list[Issue]:
    issues = []
    for n, item in enumerate(items, start=1):
        expected = expected_taxable(item)
        if expected != item.taxable_value:
            discount = f" - discount {format_inr(item.discount)}" if item.discount else ""
            issues.append(
                Issue(
                    "line_mismatch",
                    f"line {n}: {item.quantity} x {format_inr(item.rate)}{discount}"
                    f" = {format_inr(expected)}, but the printed taxable value is"
                    f" {format_inr(item.taxable_value)}"
                    f" (difference {format_inr(item.taxable_value - expected)})",
                    row=n,
                )
            )
    return issues


def _supply_states(inv: ConvertedInvoice) -> tuple[str | None, str | None]:
    """(supplier's state, place of supply). None where it can't be trusted."""
    supplier = inv.supplier_gstin[:2] if gstin_problem(inv.supplier_gstin) is None else None
    if inv.place_of_supply is not None:
        destination = inv.place_of_supply
    elif inv.buyer_gstin is not None and gstin_problem(inv.buyer_gstin) is None:
        destination = inv.buyer_gstin[:2]
    else:
        destination = None
    return supplier, destination


def _check_tax_type(inv: ConvertedInvoice) -> list[Issue]:
    """Same state: CGST + SGST, split equally. Different states: IGST only."""
    issues = []
    supplier, destination = _supply_states(inv)
    if supplier is not None and destination is not None:
        if supplier == destination and inv.igst:
            issues.append(
                Issue(
                    "wrong_tax_type",
                    f"supplier and place of supply are both in {state_name(supplier)}, so"
                    f" CGST + SGST is due, but IGST {format_inr(inv.igst)} is charged",
                )
            )
        if supplier != destination and (inv.cgst or inv.sgst):
            issues.append(
                Issue(
                    "wrong_tax_type",
                    f"supplier is in {state_name(supplier)} and place of supply is"
                    f" {state_name(destination)}, so IGST is due, but CGST"
                    f" {format_inr(inv.cgst)} + SGST {format_inr(inv.sgst)} is charged",
                )
            )
    if inv.cgst != inv.sgst:
        issues.append(
            Issue(
                "cgst_sgst_unequal",
                f"CGST {format_inr(inv.cgst)} and SGST {format_inr(inv.sgst)} should be equal",
            )
        )
    return issues


def _check_tax_amount(inv: ConvertedInvoice) -> list[Issue]:
    expected = sum(
        _round_paise(item.taxable_value * item.gst_rate / 100) for item in inv.line_items
    )
    charged = inv.cgst + inv.sgst + inv.igst
    if abs(charged - expected) > TAX_TOLERANCE_PAISE:
        return [
            Issue(
                "tax_mismatch",
                f"line taxable values at their GST rates give tax of {format_inr(expected)},"
                f" but the invoice charges {format_inr(charged)}"
                f" (difference {format_inr(charged - expected)})",
            )
        ]
    return []


# --- result


def build_invoice_result(inv: ConvertedInvoice, issues: list[Issue]) -> dict[str, Any]:
    result = {
        "invoice": {
            "invoice_number": inv.invoice_number,
            "invoice_date": inv.invoice_date.isoformat(),
            "supplier_gstin": inv.supplier_gstin,
            "buyer_gstin": inv.buyer_gstin,
            "place_of_supply": inv.place_of_supply,
            "taxable_total": inv.taxable_total,
            "cgst": inv.cgst,
            "sgst": inv.sgst,
            "igst": inv.igst,
            "round_off": inv.round_off,
            "total": inv.total,
        },
        "line_items": [
            {**item.model_dump(mode="json"), "needs_review": False, "review_reason": None}
            for item in inv.line_items
        ],
        "issues": [],
    }
    return add_issues(result, issues, rows="line_items")
