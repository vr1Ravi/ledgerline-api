"""Shared helpers for tests that upload a statement and run a job."""

import json
import re
import time
from datetime import date

from app.domain.money import format_inr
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
