"""Invoice conversion and checks: pure functions, no LLM, no database."""

from decimal import Decimal

import pytest

from app.domain.gstin import gstin_check_char
from app.llm.schemas import LLMInvoice
from app.pipeline.convert import ConversionError
from app.pipeline.invoice import (
    TAX_TOLERANCE_PAISE,
    ConvertedInvoice,
    build_invoice_result,
    check_invoice,
    convert_invoice,
    expected_taxable,
    parse_percent,
    parse_quantity,
)
from invoice_factory import invoice_values


def llm(inter_state: bool = False, lines: dict[int, dict] | None = None, **overrides):
    """The factory's printed values as an LLMInvoice, with some fields changed."""
    values = invoice_values(inter_state=inter_state)
    for index, changes in (lines or {}).items():
        values["line_items"][index] = {**values["line_items"][index], **changes}
    values.update(overrides)
    return LLMInvoice(**values)


def converted(inter_state: bool = False, lines=None, **overrides) -> ConvertedInvoice:
    return convert_invoice(llm(inter_state, lines, **overrides))


def kinds(issues) -> list[str]:
    return [i.kind for i in issues]


# --- parsing helpers


@pytest.mark.parametrize(
    ("text", "want"),
    [("4", Decimal(4)), ("2.5", Decimal("2.5")), ("1,000", Decimal(1000)), (" 12 ", 12)],
)
def test_parse_quantity(text, want):
    assert parse_quantity(text) == want


@pytest.mark.parametrize("text", ["", "12 Nos", "-1", "1.2.3", "two"])
def test_parse_quantity_rejects(text):
    with pytest.raises(ValueError):
        parse_quantity(text)


@pytest.mark.parametrize(
    ("text", "want"),
    [("18%", 18), ("18", 18), ("18.00 %", 18), ("9% + 9%", 18), ("2.5%+2.5%", 5), ("0%", 0)],
)
def test_parse_percent(text, want):
    assert parse_percent(text) == Decimal(want)


@pytest.mark.parametrize("text", ["", "%", "GST 18%", "9% +", "eighteen"])
def test_parse_percent_rejects(text):
    with pytest.raises(ValueError):
        parse_percent(text)


# --- convert


def test_converts_to_paise_and_state_code():
    inv = converted()
    assert inv.invoice_number == "SBT/26-27/0417"
    assert inv.invoice_date.isoformat() == "2026-11-18"
    assert inv.place_of_supply == "29"
    assert inv.taxable_total == 2429800
    assert (inv.cgst, inv.sgst, inv.igst) == (171882, 171882, 0)
    assert (inv.round_off, inv.total) == (36, 2773600)
    rack = inv.line_items[2]
    assert (rack.quantity, rack.rate, rack.discount, rack.gst_rate) == (2, 649900, 50000, 18)
    assert rack.taxable_value == 1249800


def test_gstins_are_normalized_but_not_rejected():
    inv = converted(supplier_gstin=" 29aagcd4821m1zX ", buyer_gstin=None)
    assert inv.supplier_gstin == "29AAGCD4821M1ZX"  # invalid check char: check_invoice flags it
    assert inv.buyer_gstin is None


def test_unreadable_values_list_every_problem():
    with pytest.raises(ConversionError) as e:
        converted(
            invoice_date="31/02/2026",
            total="about 27k",
            lines={0: {"quantity": "four"}, 2: {"gst_rate": None, "hsn": "94"}},
        )
    problems = e.value.problems
    assert any("invoice date" in p for p in problems)
    assert any(p.startswith("total:") for p in problems)
    assert any(p.startswith("line 1: quantity") for p in problems)
    assert any(p.startswith("line 3: GST rate is missing") for p in problems)
    assert not any("total is missing" in p for p in problems)  # said once, not twice


def test_bad_hsn_is_a_problem_without_echoing_it():
    with pytest.raises(ConversionError) as e:
        converted(lines={1: {"hsn": "48X9"}})
    assert e.value.problems[0].startswith("line 2: hsn:")
    assert "48X9" not in e.value.problems[0]


def test_no_line_items_is_a_problem():
    with pytest.raises(ConversionError) as e:
        converted(line_items=[])
    assert "no line items found" in e.value.problems


def test_blank_total_is_a_problem():
    with pytest.raises(ConversionError) as e:
        converted(total="-")
    assert "total is missing" in e.value.problems


def test_missing_taxes_and_round_off_mean_zero():
    inv = converted(inter_state=True, round_off=None, total="27,735.64")
    assert (inv.cgst, inv.sgst, inv.round_off) == (0, 0, 0)


# --- checks


@pytest.mark.parametrize("inter_state", [False, True])
def test_a_correct_invoice_has_no_issues(inter_state):
    assert check_invoice(converted(inter_state)) == []


def test_expected_taxable_rounds_half_up_and_subtracts_discount():
    inv = converted(lines={0: {"quantity": "2.5", "rate": "0.33", "taxable_value": "0.83"}})
    assert expected_taxable(inv.line_items[0]) == 83  # 82.5 paise -> 83
    assert expected_taxable(inv.line_items[2]) == 2 * 649900 - 50000


def test_line_that_does_not_multiply_is_flagged_on_that_line():
    issues = check_invoice(converted(lines={1: {"taxable_value": "4,060.00"}}))
    line = [i for i in issues if i.kind == "line_mismatch"]
    assert len(line) == 1
    assert line[0].row == 2
    assert "250 x 18.40 = 4,600.00" in line[0].message
    assert "difference -540.00" in line[0].message


def test_discount_is_shown_in_the_message():
    issues = check_invoice(converted(lines={2: {"discount": "50.00"}}))
    assert "- discount 50.00" in issues[0].message


def test_a_misread_line_does_not_break_the_grand_total():
    # The line's tax is now computed on the wrong value too, but the printed taxable total
    # is right, so the grand total still adds up and isn't reported.
    issues = check_invoice(converted(lines={1: {"taxable_value": "4,060.00"}}))
    assert kinds(issues) == ["line_mismatch", "taxable_total_mismatch", "tax_mismatch"]


def test_taxable_total_not_matching_the_lines():
    issues = check_invoice(converted(taxable_total="24,928.00", total="28,366.00"))
    assert kinds(issues) == ["taxable_total_mismatch"]
    assert "add up to 24,298.00" in issues[0].message


def test_without_a_printed_taxable_total_the_lines_are_used():
    assert check_invoice(converted(taxable_total=None)) == []


def test_igst_on_a_same_state_sale():
    inv = converted(cgst=None, sgst=None, igst="3,437.64")
    issues = check_invoice(inv)
    assert kinds(issues) == ["wrong_tax_type"]
    assert "both in Karnataka" in issues[0].message


def test_cgst_sgst_on_an_inter_state_sale():
    inv = converted(inter_state=True, igst=None, cgst="1,718.82", sgst="1,718.82")
    issues = check_invoice(inv)
    assert kinds(issues) == ["wrong_tax_type"]
    assert "Karnataka" in issues[0].message and "Maharashtra" in issues[0].message


def test_place_of_supply_decides_over_the_buyer_gstin():
    # Buyer registered in Maharashtra, goods delivered in Karnataka: CGST + SGST is right.
    assert check_invoice(converted(buyer_gstin="27AAACR5055K1Z7")) == []


def test_buyer_gstin_is_used_when_place_of_supply_is_missing():
    inv = converted(place_of_supply=None, buyer_gstin="27AAACR5055K1Z7")
    assert kinds(check_invoice(inv)) == ["wrong_tax_type"]


def test_tax_type_is_not_judged_without_both_states():
    # B2C with no place of supply: we can't tell, so we don't guess.
    inv = converted(place_of_supply=None, buyer_gstin=None, cgst=None, sgst=None, igst="3,437.64")
    assert check_invoice(inv) == []


def test_unequal_cgst_and_sgst():
    issues = check_invoice(converted(cgst="1,718.80", sgst="1,718.84"))
    assert kinds(issues) == ["cgst_sgst_unequal"]


def test_small_rounding_differences_in_tax_are_accepted():
    # 50 paise more tax each side, and the total moves with it.
    inv = converted(cgst="1,719.32", sgst="1,719.32", round_off="-0.64", total="27,736.00")
    assert check_invoice(inv) == []
    assert TAX_TOLERANCE_PAISE == 100


def test_tax_at_the_wrong_rate():
    # Rack billed at 28% instead of 18%: tax is ~Rs 1,250 short of what was charged.
    issues = check_invoice(converted(lines={2: {"gst_rate": "28%"}}))
    assert kinds(issues) == ["tax_mismatch"]
    assert "difference -1,249.80" in issues[0].message


def test_total_that_does_not_add_up():
    issues = check_invoice(converted(total="27,763.00"))
    assert kinds(issues) == ["total_mismatch"]
    assert "= 27,736.00" in issues[0].message
    assert "difference 27.00" in issues[0].message


@pytest.mark.parametrize(
    ("gstin", "reason"),
    [
        ("29AAGCD4821M1ZX", "check character is X but should be B"),
        ("29AAGCD4821M1", "not in GSTIN format"),
        ("00AAGCD4821M1ZB", "00 is not a state code"),
    ],
)
def test_invalid_supplier_gstin(gstin, reason):
    issues = check_invoice(converted(supplier_gstin=gstin))
    assert issues[0].kind == "invalid_gstin"
    assert issues[0].message.startswith(f"supplier GSTIN {gstin}:")
    assert reason in issues[0].message


def test_invalid_supplier_gstin_skips_the_tax_type_check():
    # The state code of a bad GSTIN can't be trusted, so it isn't used to judge the tax.
    bad = "27AAGCD4821M1Z" + ("A" if gstin_check_char("27AAGCD4821M1Z") != "A" else "B")
    assert kinds(check_invoice(converted(supplier_gstin=bad))) == ["invalid_gstin"]


def test_invalid_buyer_gstin():
    issues = check_invoice(converted(buyer_gstin="29BDQPS7310H1Z2"))
    assert kinds(issues) == ["invalid_gstin"]
    assert issues[0].message.startswith("buyer GSTIN")


# --- result


def test_result_stores_paise_and_flags_the_bad_line():
    inv = converted(lines={1: {"taxable_value": "4,060.00"}})
    result = build_invoice_result(inv, check_invoice(inv))
    assert result["invoice"]["total"] == 2773600
    assert result["invoice"]["invoice_date"] == "2026-11-18"
    flags = [
        (item["needs_review"], item["review_reason"] is not None) for item in result["line_items"]
    ]
    assert flags == [(False, False), (True, True), (False, False)]
    assert result["line_items"][0]["quantity"] == "4"  # Decimal as text: exact, never float
    assert [i["kind"] for i in result["issues"]][:2] == ["line_mismatch", "taxable_total_mismatch"]
