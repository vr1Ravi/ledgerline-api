import asyncio
import json
import re
import time
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.domain.money import format_inr
from app.main import create_app
from app.store.db import make_engine, make_sessionmaker
from app.store.tables import JobRow
from fake_llm import FakeLLM, overloaded
from pdf_factory import INVOICE_TEXT, make_pdf
from statement_factory import make_statement

STATEMENT_PDF, ANSWER = make_statement(seed=7, n_txns=60)  # 3 pages


def page_number(prompt: str) -> int:
    return int(re.search(r"Page (\d+) of", prompt).group(1))


def printed_rows(number: int) -> list[dict]:
    """The answer key for one page, written the way the PDF prints it."""
    return [
        {
            "date": date.fromisoformat(t["date"]).strftime("%d/%m/%y"),
            "narration": t["narration"],
            "reference": t["reference"],
            "debit": format_inr(t["debit"]) if t["debit"] else None,
            "credit": format_inr(t["credit"]) if t["credit"] else None,
            "balance": format_inr(t["balance"]),
        }
        for t in ANSWER["pages"][number - 1]["transactions"]
    ]


def reply(rows: list[dict], opening: str | None = None) -> str:
    return json.dumps({"opening_balance": opening, "closing_balance": None, "rows": rows})


def answer_for(prompt: str) -> str:
    """A fake that reads perfectly: the answer key for the page named in the prompt."""
    return reply(printed_rows(page_number(prompt)))


def is_repair(prompt: str) -> bool:
    return "failed these checks" in prompt


def upload(api, client_id, content=STATEMENT_PDF):
    r = api.post(f"/clients/{client_id}/documents", files={"file": ("s.pdf", content)})
    assert r.status_code == 201, r.text
    return r.json()


def start(api, document_id):
    return api.post(f"/documents/{document_id}/jobs")


def wait_for_job(api, job_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = api.get(f"/jobs/{job_id}").json()
        if body["status"] in ("done", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish in {timeout}s")


# --- happy path


def test_job_extracts_every_page(api, client_id, fake_llm):
    fake_llm.respond = answer_for
    doc = upload(api, client_id)
    assert doc["doc_type"] == "bank_statement"

    r = start(api, doc["id"])
    assert r.status_code == 202
    assert r.json()["status"] == "queued"

    job = wait_for_job(api, r.json()["id"])
    assert job["status"] == "done"
    assert job["error"] is None
    assert (job["pages_total"], job["pages_done"], job["pages_failed"]) == (3, 3, 0)
    assert job["pages_needing_review"] == 0
    assert [p["page_number"] for p in job["pages"]] == [1, 2, 3]
    assert all(p["status"] == "done" and p["attempts"] == 1 for p in job["pages"])
    # Strings like "4,56,884.61" became exact paise, matching the answer key.
    for page, expected in zip(job["pages"], ANSWER["pages"], strict=True):
        got = [(t["date"], t["debit"], t["credit"], t["balance"]) for t in page["transactions"]]
        want = [
            (t["date"], t["debit"], t["credit"], t["balance"]) for t in expected["transactions"]
        ]
        assert got == want
    assert job["started_at"] is not None and job["finished_at"] is not None


def test_prompt_contains_the_page_text_in_columns(api, client_id, fake_llm):
    doc = upload(api, client_id)
    wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert len(fake_llm.calls) == 3
    first = fake_llm.calls[0]
    assert first.startswith("Page 1 of 3.")
    assert "Withdrawal Amt." in first and "Deposit Amt." in first


# --- concurrency


@pytest.fixture
def slow_api(settings):
    """3 pages, at most 2 in flight, each call takes 50 ms."""
    llm = FakeLLM(delay=0.05)
    s = settings.model_copy(update={"page_concurrency": 2})
    with TestClient(create_app(s, llm=llm)) as c:
        yield c, llm


def test_semaphore_limits_calls_in_flight(slow_api):
    api, llm = slow_api
    client_id = api.post("/clients", json={"name": "X"}).json()["id"]
    doc = upload(api, client_id)
    wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert len(llm.calls) == 3
    assert llm.max_in_flight == 2  # never more than the limit, and it did run in parallel


def test_second_job_while_running_is_409(slow_api):
    api, _ = slow_api
    client_id = api.post("/clients", json={"name": "X"}).json()["id"]
    doc = upload(api, client_id)
    first = start(api, doc["id"])
    assert first.status_code == 202
    assert start(api, doc["id"]).status_code == 409
    wait_for_job(api, first.json()["id"])
    assert start(api, doc["id"]).status_code == 202  # allowed again once finished


# --- failures


def test_one_page_failing_does_not_fail_the_job(api, client_id, fake_llm):
    def flaky(prompt):
        return overloaded() if "Page 2 of" in prompt else answer_for(prompt)

    fake_llm.respond = flaky
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert job["status"] == "done"
    assert job["error"] == "1 of 3 pages failed"
    assert (job["pages_done"], job["pages_failed"]) == (2, 1)
    page2 = job["pages"][1]
    assert page2["status"] == "failed"
    assert page2["error"] == "gemini unavailable (503)"
    assert page2["transactions"] == []


def test_invalid_json_is_a_page_failure_without_leaking_text(api, client_id, fake_llm):
    fake_llm.respond = lambda _p: '{"rows": [{"date": "02/11/26", "narration": 5}]} SECRET'
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert job["pages_failed"] == 3
    for page in job["pages"]:
        assert page["error"].startswith("model returned invalid JSON")
        assert "SECRET" not in page["error"] and "02/11/26" not in page["error"]


def test_scanned_page_skips_the_llm(api, client_id, fake_llm):
    blank = make_pdf(["Opening Balance Closing Balance IFSC narration", ""])  # page 2 empty
    doc = upload(api, client_id, blank)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert len(fake_llm.calls) == 1
    assert job["pages"][1]["error"] == "no text on this page (scanned?)"


def test_unexpected_crash_marks_job_failed(api, client_id, fake_llm):
    fake_llm.respond = lambda _p: RuntimeError("bug in our code")
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert job["status"] == "failed"
    assert job["error"] == "internal error: RuntimeError"


# --- what can't start


def test_unknown_document(api):
    assert start(api, uuid.uuid4()).status_code == 404


def test_locked_document(api, client_id):
    doc = upload(api, client_id, make_pdf(["x"], password="ABCD1234"))
    assert start(api, doc["id"]).status_code == 409


def test_invoice_not_supported_yet(api, client_id):
    doc = upload(api, client_id, make_pdf([INVOICE_TEXT]))
    assert start(api, doc["id"]).status_code == 422


def test_unknown_job(api):
    assert api.get(f"/jobs/{uuid.uuid4()}").status_code == 404


# --- shutdown


def test_shutdown_cancels_running_jobs(settings):
    llm = FakeLLM(delay=5)  # would take far longer than the test
    with TestClient(create_app(settings, llm=llm)) as api:
        client_id = api.post("/clients", json={"name": "X"}).json()["id"]
        doc = upload(api, client_id)
        job_id = start(api, doc["id"]).json()["id"]
        time.sleep(0.1)  # let it reach the LLM call
    # Leaving the "with" block ran shutdown. Open a new app on the same database.
    with TestClient(create_app(settings, llm=FakeLLM())) as api:
        job = api.get(f"/jobs/{job_id}").json()
    assert job["status"] == "failed"
    assert job["error"] == "cancelled"


# --- restart


def test_jobs_left_running_by_a_crash_are_closed_at_startup(settings):
    with TestClient(create_app(settings, llm=FakeLLM())) as api:
        client_id = api.post("/clients", json={"name": "X"}).json()["id"]
        doc = upload(api, client_id)

    # Simulate a crash: a job row stuck in "running" with no task behind it.
    async def plant() -> str:
        engine = make_engine(settings.database_url)
        async with make_sessionmaker(engine)() as session:
            job = JobRow(document_id=uuid.UUID(doc["id"]), status="running")
            session.add(job)
            await session.commit()
            job_id = str(job.id)
        await engine.dispose()
        return job_id

    job_id = asyncio.run(plant())

    with TestClient(create_app(settings, llm=FakeLLM())) as api:
        job = api.get(f"/jobs/{job_id}").json()
        assert job["status"] == "failed"
        assert job["error"] == "interrupted by server restart"
        assert start(api, doc["id"]).status_code == 202  # the document is usable again


# --- validate and repair (week 2, step 4)


def test_wrong_balance_is_repaired_on_the_second_read(api, client_id, fake_llm):
    def misread_once(prompt):
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 2 and not is_repair(prompt):
            rows[4]["balance"] = "1,00,000.00"  # misread row 5
        return reply(rows)

    fake_llm.respond = misread_once
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])

    page2 = job["pages"][1]
    assert page2["status"] == "done"
    assert page2["attempts"] == 2
    assert page2["issues"] == []
    repair = next(p for p in fake_llm.calls if is_repair(p))
    assert repair.startswith("Page 2 of 3.")
    assert "row 5:" in repair  # the model is told exactly where to look
    assert len(fake_llm.calls) == 4  # 3 pages + 1 repair


def test_still_wrong_after_repair_flags_the_row(api, client_id, fake_llm):
    def always_misread(prompt):
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 2:
            rows[4]["balance"] = "1,00,000.00"
        return reply(rows)

    fake_llm.respond = always_misread
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])

    assert job["status"] == "done"  # the job doesn't fail: the user fixes the row
    assert job["error"] is None
    assert job["pages_needing_review"] == 1
    page2 = job["pages"][1]
    assert page2["status"] == "needs_review"
    assert page2["attempts"] == 2
    flagged = [n for n, t in enumerate(page2["transactions"], start=1) if t["needs_review"]]
    # Row 5's balance is wrong, so row 5 fails; row 6 then starts from a wrong balance.
    assert flagged == [5, 6]
    assert page2["transactions"][4]["review_reason"].startswith("row 5:")
    assert {i["kind"] for i in page2["issues"]} == {"balance_mismatch"}


def test_swapped_debit_and_credit_gets_a_hint(api, client_id, fake_llm):
    def swapped(prompt):
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 1:
            rows[0]["debit"], rows[0]["credit"] = rows[0]["credit"], rows[0]["debit"]
            rows[1]["debit"], rows[1]["credit"] = rows[1]["credit"], rows[1]["debit"]
        return reply(rows, opening=format_inr(ANSWER["pages"][0]["opening_balance"]))

    fake_llm.respond = swapped
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    reasons = [t["review_reason"] for t in job["pages"][0]["transactions"][:2]]
    assert all("look swapped" in r for r in reasons)


def test_unreadable_values_are_sent_back_then_fixed(api, client_id, fake_llm):
    def bad_date_once(prompt):
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 3 and not is_repair(prompt):
            rows[0]["date"] = "31/02/26"
        return reply(rows)

    fake_llm.respond = bad_date_once
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    assert job["pages"][2]["status"] == "done"
    assert job["pages"][2]["attempts"] == 2
    repair = next(p for p in fake_llm.calls if is_repair(p))
    assert "row 1: date '31/02/26' is not a valid" in repair


def test_unreadable_twice_fails_the_page(api, client_id, fake_llm):
    def always_bad(prompt):
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 3:
            rows[0]["debit"] = "12.345"
        return reply(rows)

    fake_llm.respond = always_bad
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    page3 = job["pages"][2]
    assert page3["status"] == "failed"
    assert page3["error"] == "could not read 1 values after 2 tries"
    assert job["error"] == "1 of 3 pages failed"


def test_row_missed_at_top_of_page_is_caught_across_pages(api, client_id, fake_llm):
    def drop_first_row_of_page_2(prompt):
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 2:
            rows = rows[1:]  # the page still adds up on its own...
        return reply(rows)

    fake_llm.respond = drop_first_row_of_page_2
    doc = upload(api, client_id)
    job = wait_for_job(api, start(api, doc["id"]).json()["id"])
    page2 = job["pages"][1]
    assert page2["attempts"] == 1  # ...so no repair round was triggered
    assert page2["status"] == "needs_review"  # but page 1 -> page 2 doesn't join up
    assert page2["issues"][0]["kind"] == "page_break"
    assert page2["transactions"][0]["needs_review"] is True
