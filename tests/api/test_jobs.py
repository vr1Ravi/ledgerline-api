import asyncio
import json
import re
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.store.db import make_engine, make_sessionmaker
from app.store.tables import JobRow
from fake_llm import FakeLLM, overloaded
from pdf_factory import INVOICE_TEXT, make_pdf
from statement_factory import make_statement

STATEMENT_PDF, ANSWER = make_statement(seed=7, n_txns=60)  # 3 pages


def answer_for(prompt: str) -> str:
    """A fake that 'reads' perfectly: return the answer key for the page in the prompt."""
    number = int(re.search(r"Page (\d+) of", prompt).group(1))
    page = ANSWER["pages"][number - 1]
    rows = [
        {
            "date": t["date"],
            "narration": t["narration"],
            "reference": t["reference"],
            "debit": str(t["debit"]) if t["debit"] else None,
            "credit": str(t["credit"]) if t["credit"] else None,
            "balance": str(t["balance"]),
        }
        for t in page["transactions"]
    ]
    return json.dumps({"opening_balance": None, "closing_balance": None, "rows": rows})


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
    assert [p["page_number"] for p in job["pages"]] == [1, 2, 3]
    rows = sum(len(p["extraction"]["rows"]) for p in job["pages"])
    assert rows == 60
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
    assert page2["extraction"] is None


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
