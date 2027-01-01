"""GST invoices end to end: upload, one LLM call, checks, repair, flags."""

import json

from fastapi.testclient import TestClient

from app.main import create_app
from app.pdf.reader import extract_pages
from fake_llm import bad_request
from invoice_factory import make_invoice
from job_helpers import is_repair, start, upload, wait_for_job
from pdf_factory import make_pdf

INTRA_PDF, INTRA = make_invoice()
INTER_PDF, INTER = make_invoice(inter_state=True)


def answer(values: dict, lines: dict[int, dict] | None = None, **overrides) -> str:
    values = json.loads(json.dumps(values))  # deep copy
    for index, changes in (lines or {}).items():
        values["line_items"][index].update(changes)
    values.update(overrides)
    return json.dumps(values)


def run(api, client_id, pdf=INTRA_PDF):
    doc = upload(api, client_id, pdf)
    r = start(api, doc["id"])
    assert r.status_code == 202, r.text
    return doc, wait_for_job(api, r.json()["id"])


def test_same_state_invoice(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: answer(INTRA)
    doc, job = run(api, client_id)
    assert doc["doc_type"] == "gst_invoice"

    assert job["status"] == "done"
    assert job["error"] is None
    assert (job["pages_total"], job["pages_done"], job["pages_failed"]) == (1, 1, 0)
    page = job["pages"][0]
    assert (page["page_number"], page["status"], page["attempts"]) == (1, "done", 1)
    assert page["transactions"] == []
    inv = page["invoice"]
    assert inv["supplier_gstin"] == "29AAGCD4821M1ZB"
    assert inv["place_of_supply"] == "29"
    assert inv["invoice_date"] == "2026-11-18"
    assert (inv["cgst"], inv["sgst"], inv["igst"]) == (171882, 171882, 0)
    assert (inv["taxable_total"], inv["round_off"], inv["total"]) == (2429800, 36, 2773600)
    assert [li["taxable_value"] for li in page["line_items"]] == [720000, 460000, 1249800]
    assert page["line_items"][2]["discount"] == 50000
    assert page["line_items"][1]["gst_rate"] == "18"
    assert page["issues"] == []


def test_one_call_for_the_whole_invoice(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: answer(INTRA)
    run(api, client_id)
    assert len(fake_llm.calls) == 1
    prompt = fake_llm.calls[0]
    assert prompt.startswith("Invoice, 1 page(s).")
    assert "Place of Supply: 29-Karnataka" in prompt
    assert "SHREE BALAJI TRADERS" in prompt


def test_inter_state_invoice(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: answer(INTER)
    _, job = run(api, client_id, INTER_PDF)
    page = job["pages"][0]
    assert page["status"] == "done"
    assert (page["invoice"]["igst"], page["invoice"]["cgst"]) == (343764, 0)


def test_cost_is_recorded_for_the_invoice(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: answer(INTRA)
    _, job = run(api, client_id)
    assert job["cost_paise"] > 0


def test_misread_line_is_repaired(api, client_id, fake_llm):
    def respond(prompt):
        if is_repair(prompt):
            return answer(INTRA)
        return answer(INTRA, lines={1: {"taxable_value": "4,060.00"}})  # 4,600 misread

    fake_llm.respond = respond
    _, job = run(api, client_id)
    page = job["pages"][0]
    assert (page["status"], page["attempts"]) == ("done", 2)
    repair = fake_llm.calls[1]
    assert "line 2: 250 x 18.40 = 4,600.00" in repair
    assert "do not calculate or invent numbers" in repair


def test_wrong_tax_type_stays_flagged(api, client_id, fake_llm):
    # Printed that way on purpose (a real mistake on the invoice): both reads agree.
    fake_llm.respond = lambda _prompt: answer(INTRA, cgst=None, sgst=None, igst="3,437.64")
    _, job = run(api, client_id)
    assert job["status"] == "done"  # a flagged invoice is still a finished job
    page = job["pages"][0]
    assert (page["status"], page["attempts"]) == ("needs_review", 2)
    assert [i["kind"] for i in page["issues"]] == ["wrong_tax_type"]
    assert job["pages_needing_review"] == 1


def test_flagged_line_carries_its_reason(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: answer(INTRA, lines={0: {"quantity": "5"}})
    _, job = run(api, client_id)
    lines = job["pages"][0]["line_items"]
    assert [li["needs_review"] for li in lines] == [True, False, False]
    assert lines[0]["review_reason"].startswith("line 1: 5 x 1,800.00 = 9,000.00")


def test_fake_gstin_is_flagged(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: answer(INTRA, supplier_gstin="29AAGCD4821M1ZQ")
    _, job = run(api, client_id)
    issue = job["pages"][0]["issues"][0]
    assert issue["kind"] == "invalid_gstin"
    assert "should be B" in issue["message"]


def test_unreadable_twice_fails_the_job(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: answer(INTRA, total="see attached")
    _, job = run(api, client_id)
    assert job["status"] == "failed"
    assert job["error"] == "the invoice could not be read"
    page = job["pages"][0]
    assert (page["status"], page["attempts"]) == ("failed", 2)
    assert page["error"] == "could not read 1 values after 2 tries"
    assert len(fake_llm.calls) == 2


def test_llm_error_fails_the_job(api, client_id, fake_llm):
    fake_llm.respond = lambda _prompt: bad_request()
    _, job = run(api, client_id)
    assert job["status"] == "failed"
    assert job["pages"][0]["error"] == "gemini rejected the request (400)"


def test_long_invoice_is_refused_without_calling_the_llm(api, client_id, fake_llm):
    text = "TAX INVOICE\nInvoice No: 1\nGSTIN: 29AAGCD4821M1ZB\nHSN CGST SGST"
    _, job = run(api, client_id, make_pdf([text] * 6))
    assert job["status"] == "failed"
    assert job["error"] == "invoice has 6 pages; at most 5 are supported"
    assert fake_llm.calls == []


def test_cost_limit_stops_an_invoice(settings, fake_llm):
    # Rs 0.01 limit: the first job's one call spends it, so a second job never calls the LLM.
    fake_llm.respond = lambda _prompt: answer(INTRA)
    tight = settings.model_copy(update={"max_cost_paise_per_document": 1})
    with TestClient(create_app(tight, llm=fake_llm)) as api:
        client_id = api.post("/clients", json={"name": "Tight Budget Traders"}).json()["id"]
        doc, first = run(api, client_id)
        assert first["status"] == "done"  # a call that succeeded is kept
        job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert job["status"] == "failed"
    assert job["error"].startswith("cost limit reached")
    assert len(fake_llm.calls) == 1


def test_factory_values_are_printed_in_the_pdf(tmp_path):
    # Guard the factory itself: every value it says is printed really is in the PDF text.
    path = tmp_path / "invoice.pdf"
    path.write_bytes(INTRA_PDF)
    text = extract_pages(path)[0]
    printed = [INTRA["invoice_number"], INTRA["supplier_gstin"], INTRA["buyer_gstin"]]
    printed += [INTRA[k] for k in ("taxable_total", "cgst", "sgst", "round_off", "total")]
    for item in INTRA["line_items"]:
        printed += [item["hsn"], item["rate"], item["gst_rate"], item["taxable_value"]]
    assert [v for v in printed if v not in text] == []
