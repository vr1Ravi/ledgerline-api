"""Score extraction against hand-checked answers. Run it before every prompt or model change.

    uv run python -m eval.score                       # eval/samples and eval/private
    uv run python -m eval.score eval/private/oct.pdf  # only these files or folders
    uv run python -m eval.score --json runs/before.json

Each PDF needs a <name>.expected.json beside it, amounts in paise:
    statement: {"pages": [{"transactions": [{"date", "debit", "credit", "balance"}, ...]}]}
    invoice:   {"invoice": {"total", "cgst", ...}, "line_items": [{"hsn", "quantity", ...}]}
A locked PDF can add "password": "..." (eval/private is gitignored, so it stays local).

This calls the real LLM configured in .env, so it costs money. It prints only file names
and numbers, never document text: eval/private holds real client documents.
"""

import argparse
import json
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.domain.money import format_inr
from app.llm.base import LLMClient
from app.main import create_app

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_DIRS = [EVAL_DIR / "samples", EVAL_DIR / "private"]
JOB_TIMEOUT_S = 600.0  # per document: retries and backoff can take a while
POLL_S = 0.2


@dataclass
class Score:
    name: str
    kind: str  # statement | invoice
    status: str  # the job's final status: done | failed
    error: str | None = None
    pages: int = 0
    pages_passed: int = 0  # every check passed, nothing to review
    pages_failed: int = 0
    rows_expected: int = 0  # transactions, or invoice line items
    rows_found: int = 0
    rows_matched: int = 0  # found with the date and every amount exactly right
    fields_expected: int = 0  # invoice header fields
    fields_matched: int = 0
    cost_paise: int = 0
    seconds: float = 0.0


# --- find


def expected_path(pdf: Path) -> Path:
    return pdf.with_suffix(".expected.json")


def find_samples(paths: list[Path]) -> list[Path]:
    """PDFs in these files and folders that have an answer file beside them."""
    pdfs: list[Path] = []
    for path in paths:
        if path.is_dir():
            pdfs += sorted(path.glob("*.pdf"))
        elif path.suffix.lower() == ".pdf":
            pdfs.append(path)
    found = []
    for pdf in pdfs:
        if expected_path(pdf).exists():
            found.append(pdf)
        else:
            print(f"skipped {pdf.name}: no {expected_path(pdf).name}", file=sys.stderr)
    return found


# --- score (pure: expected answer + the API's job JSON in, numbers out)


def kind_of(expected: dict[str, Any]) -> str:
    return "invoice" if "invoice" in expected else "statement"


def score_statement(name: str, expected: dict[str, Any], job: dict[str, Any]) -> Score:
    want = [_txn_key(t) for page in expected["pages"] for t in page["transactions"]]
    got = [_txn_key(t) for page in job["pages"] for t in page["transactions"]]
    return Score(
        name=name,
        kind="statement",
        **_job_numbers(job),
        rows_expected=len(want),
        rows_found=len(got),
        rows_matched=_matched(want, got),
    )


def score_invoice(name: str, expected: dict[str, Any], job: dict[str, Any]) -> Score:
    page = job["pages"][0] if job["pages"] else {}
    got_invoice = page.get("invoice") or {}
    want_invoice = expected["invoice"]
    want = [_line_key(li) for li in expected["line_items"]]
    got = [_line_key(li) for li in page.get("line_items", [])]
    return Score(
        name=name,
        kind="invoice",
        **_job_numbers(job),
        rows_expected=len(want),
        rows_found=len(got),
        rows_matched=_matched(want, got),
        fields_expected=len(want_invoice),
        fields_matched=sum(1 for k, v in want_invoice.items() if got_invoice.get(k) == v),
    )


def _job_numbers(job: dict[str, Any]) -> dict[str, Any]:
    statuses = [p["status"] for p in job["pages"]]
    return {
        "status": job["status"],
        "error": job["error"],
        "pages": job["pages_total"] or 0,
        "pages_passed": statuses.count("done"),
        "pages_failed": statuses.count("failed"),
        "cost_paise": job.get("cost_paise", 0),
    }


def _txn_key(t: dict[str, Any]) -> tuple:
    # Narration is not scored: wording and spacing vary, and the amounts are what matter.
    return (t["date"], t["debit"], t["credit"], t["balance"])


def _line_key(li: dict[str, Any]) -> tuple:
    # Decimal("4") == Decimal("4.00"), and they hash the same, so Counter matches them.
    return (
        li["hsn"],
        Decimal(str(li["quantity"])),
        li["rate"],
        li.get("discount", 0),
        Decimal(str(li["gst_rate"])),
        li["taxable_value"],
    )


def _matched(want: list[tuple], got: list[tuple]) -> int:
    """How many expected rows were found. A multiset match: order doesn't matter,
    duplicates count once each, and a row with any value wrong doesn't match."""
    return sum((Counter(want) & Counter(got)).values())


# --- run


def run_eval(
    pdfs: list[Path],
    settings: Settings,
    llm: LLMClient | None = None,
    *,
    timeout_s: float = JOB_TIMEOUT_S,
) -> list[Score]:
    """Run each PDF through the real app (upload, detect, job, checks) and score it.
    A throwaway database and upload folder are used, so ledger.db is never touched."""
    with tempfile.TemporaryDirectory() as tmp:
        settings = settings.model_copy(
            update={
                "upload_dir": Path(tmp) / "uploads",
                "database_url": f"sqlite+aiosqlite:///{Path(tmp) / 'eval.db'}",
            }
        )
        with TestClient(create_app(settings, llm=llm)) as api:
            client_id = api.post("/clients", json={"name": "Eval"}).json()["id"]
            return [_run_one(api, client_id, pdf, timeout_s) for pdf in pdfs]


def _run_one(api: TestClient, client_id: str, pdf: Path, timeout_s: float) -> Score:
    expected = json.loads(expected_path(pdf).read_text())
    kind = kind_of(expected)
    started = time.perf_counter()

    def failed(error: str) -> Score:
        return Score(pdf.name, kind, "failed", error, seconds=time.perf_counter() - started)

    r = api.post(f"/clients/{client_id}/documents", files={"file": (pdf.name, pdf.read_bytes())})
    if r.status_code not in (200, 201):
        return failed(f"upload: {r.status_code} {r.json().get('detail')}")
    doc = r.json()

    if doc["status"] == "needs_password":
        if "password" not in expected:
            return failed('locked: add "password" to the expected file')
        r = api.post(f"/documents/{doc['id']}/unlock", json={"password": expected["password"]})
        if r.status_code != 200:
            return failed(f"unlock: {r.status_code} {r.json().get('detail')}")

    r = api.post(f"/documents/{doc['id']}/jobs")
    if r.status_code != 202:
        return failed(f"start: {r.status_code} {r.json().get('detail')}")
    job = _wait(api, r.json()["id"], timeout_s)
    if job is None:
        return failed(f"timed out after {timeout_s:g}s")

    score = (score_invoice if kind == "invoice" else score_statement)(pdf.name, expected, job)
    score.seconds = time.perf_counter() - started
    return score


def _wait(api: TestClient, job_id: str, timeout_s: float) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job = api.get(f"/jobs/{job_id}").json()
        if job["status"] in ("done", "failed"):
            return job
        time.sleep(POLL_S)
    return None


# --- report


def totals(scores: list[Score]) -> dict[str, Any]:
    pages = sum(s.pages for s in scores)
    rows_expected = sum(s.rows_expected for s in scores)
    rows_found = sum(s.rows_found for s in scores)
    rows_matched = sum(s.rows_matched for s in scores)
    fields_expected = sum(s.fields_expected for s in scores)
    cost = sum(s.cost_paise for s in scores)
    seconds = sum(s.seconds for s in scores)
    return {
        "documents": len(scores),
        "documents_failed": sum(1 for s in scores if s.status != "done"),
        "pages": pages,
        "row_recall": _ratio(rows_matched, rows_expected),  # expected rows found exactly
        "row_precision": _ratio(rows_matched, rows_found),  # found rows that are right
        "field_accuracy": _ratio(sum(s.fields_matched for s in scores), fields_expected),
        "check_pass_rate": _ratio(sum(s.pages_passed for s in scores), pages),
        "cost_paise": cost,
        "cost_paise_per_page": round(cost / pages) if pages else None,
        "seconds_per_page": round(seconds / pages, 2) if pages else None,
    }


def format_report(scores: list[Score]) -> str:
    header = (
        f"{'document':<32} {'type':<9} {'status':<6} {'pages':>5} {'passed':>6}"
        f" {'rows':>9} {'matched':>8} {'fields':>7} {'cost Rs':>9} {'time':>7}"
    )
    lines = [header, "-" * len(header)]
    for s in scores:
        fields = f"{s.fields_matched}/{s.fields_expected}" if s.fields_expected else "-"
        lines.append(
            f"{s.name[:32]:<32} {s.kind:<9} {s.status:<6} {s.pages:>5} {s.pages_passed:>6}"
            f" {s.rows_found:>4}/{s.rows_expected:<4} {s.rows_matched:>8} {fields:>7}"
            f" {format_inr(s.cost_paise):>9} {s.seconds:>6.1f}s"
        )
        if s.error:
            lines.append(f"{'':<32} ! {s.error}")
    t = totals(scores)
    per_page = t["cost_paise_per_page"]
    lines += [
        "",
        f"documents        {t['documents']} ({t['documents_failed']} failed), {t['pages']} pages",
        f"row recall       {_pct(t['row_recall'])}   expected rows found with every amount right",
        f"row precision    {_pct(t['row_precision'])}   found rows that are right",
        f"field accuracy   {_pct(t['field_accuracy'])}   invoice header fields",
        f"checks passed    {_pct(t['check_pass_rate'])}   pages with nothing to review",
        f"cost             Rs {format_inr(t['cost_paise'])}"
        + (f"   (Rs {format_inr(per_page)} per page)" if per_page is not None else ""),
        f"time per page    {t['seconds_per_page']}s",
    ]
    return "\n".join(lines)


def _ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def _pct(ratio: float | None) -> str:
    return "-" if ratio is None else f"{ratio * 100:5.1f}%"


# --- command line


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    llm: LLMClient | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.score", description="Score extraction against answer files."
    )
    parser.add_argument(
        "paths", nargs="*", type=Path, help="PDFs or folders (default: eval/samples, eval/private)"
    )
    parser.add_argument("--json", type=Path, help="also save the scores here, to compare runs")
    args = parser.parse_args(argv)

    pdfs = find_samples(args.paths or DEFAULT_DIRS)
    if not pdfs:
        print("no PDFs with a .expected.json found", file=sys.stderr)
        return 1

    scores = run_eval(pdfs, settings or get_settings(), llm)
    print(format_report(scores))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        data = {"scores": [asdict(s) for s in scores], "totals": totals(scores)}
        args.json.write_text(json.dumps(data, indent=2) + "\n")
    return 0 if all(s.status == "done" for s in scores) else 1


if __name__ == "__main__":
    sys.exit(main())
