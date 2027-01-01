"""The eval script: scoring is pure and exact; a run goes through the real app with a fake LLM."""

import json

import pytest

from eval.score import (
    Score,
    find_samples,
    format_report,
    main,
    run_eval,
    score_invoice,
    score_statement,
    totals,
)
from fake_llm import FakeLLM
from invoice_factory import invoice_expected, invoice_values, make_invoice
from job_helpers import ANSWER, STATEMENT_PDF, answer_for, page_number, printed_rows, reply
from pdf_factory import make_pdf

# --- helpers: job JSON shaped like GET /jobs/{id}


def statement_job(pages: list[list[dict]], status="done", page_status="done") -> dict:
    return {
        "status": status,
        "error": None,
        "pages_total": len(pages),
        "cost_paise": 120,
        "pages": [{"status": page_status, "transactions": txns} for txns in pages],
    }


def answer_pages() -> list[list[dict]]:
    return [json.loads(json.dumps(p["transactions"])) for p in ANSWER["pages"]]  # deep copy


def invoice_job(expected: dict, status="done") -> dict:
    return {
        "status": status,
        "error": None,
        "pages_total": 1,
        "cost_paise": 40,
        "pages": [
            {
                "status": "done",
                "invoice": dict(expected["invoice"]),
                "line_items": [dict(li) for li in expected["line_items"]],
            }
        ],
    }


# --- find_samples


def test_find_samples_needs_an_answer_file(tmp_path, capsys):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-")
    (tmp_path / "a.expected.json").write_text("{}")
    (tmp_path / "b.pdf").write_bytes(b"%PDF-")  # no answer: skipped, with a note
    (tmp_path / "notes.txt").write_text("x")
    assert find_samples([tmp_path]) == [tmp_path / "a.pdf"]
    assert "skipped b.pdf" in capsys.readouterr().err


def test_find_samples_takes_files_and_missing_folders(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-")
    (tmp_path / "a.expected.json").write_text("{}")
    assert find_samples([tmp_path / "a.pdf", tmp_path / "nope"]) == [tmp_path / "a.pdf"]


# --- score_statement


def test_perfect_statement():
    s = score_statement("s.pdf", ANSWER, statement_job(answer_pages()))
    assert (s.rows_expected, s.rows_found, s.rows_matched) == (60, 60, 60)
    assert (s.pages, s.pages_passed, s.pages_failed) == (3, 3, 0)
    assert s.cost_paise == 120


def test_missed_wrong_and_extra_rows():
    pages = answer_pages()
    del pages[0][0]  # missed
    pages[1][2]["balance"] += 100  # one rupee off: no longer matches
    pages[2].append({**pages[2][0], "date": "2026-12-01"})  # invented
    s = score_statement("s.pdf", ANSWER, statement_job(pages))
    assert (s.rows_expected, s.rows_found, s.rows_matched) == (60, 60, 58)


def test_narration_is_not_scored():
    pages = answer_pages()
    pages[0][0]["narration"] = "something else entirely"
    assert score_statement("s.pdf", ANSWER, statement_job(pages)).rows_matched == 60


def test_duplicate_rows_count_once_each():
    pages = answer_pages()
    pages[0].append(dict(pages[0][0]))  # the same row read twice
    s = score_statement("s.pdf", ANSWER, statement_job(pages))
    assert (s.rows_found, s.rows_matched) == (61, 60)


def test_failed_job_scores_zero_without_crashing():
    job = {"status": "failed", "error": "PDF could not be read", "pages_total": None,
           "cost_paise": 0, "pages": []}  # fmt: skip
    s = score_statement("s.pdf", ANSWER, job)
    assert (s.status, s.error, s.pages, s.rows_found, s.rows_matched) == (
        "failed", "PDF could not be read", 0, 0, 0,
    )  # fmt: skip


# --- score_invoice


def test_perfect_invoice():
    expected = invoice_expected()
    s = score_invoice("i.pdf", expected, invoice_job(expected))
    assert (s.kind, s.fields_expected, s.fields_matched) == ("invoice", 11, 11)
    assert (s.rows_expected, s.rows_found, s.rows_matched) == (3, 3, 3)


def test_invoice_quantity_and_rate_compare_as_numbers():
    expected = invoice_expected()
    job = invoice_job(expected)
    job["pages"][0]["line_items"][0] |= {"quantity": "4.000", "gst_rate": "5.00"}  # API text
    assert score_invoice("i.pdf", expected, job).rows_matched == 3


def test_invoice_wrong_field_and_line():
    expected = invoice_expected()
    job = invoice_job(expected)
    job["pages"][0]["invoice"]["igst"] = 343764  # IGST read on a same-state invoice
    job["pages"][0]["line_items"][1]["taxable_value"] = 406000
    s = score_invoice("i.pdf", expected, job)
    assert (s.fields_matched, s.rows_matched) == (10, 2)


def test_failed_invoice_job():
    job = {"status": "failed", "error": "x", "pages_total": 1, "cost_paise": 0, "pages": []}
    s = score_invoice("i.pdf", invoice_expected(), job)
    assert (s.fields_matched, s.rows_found) == (0, 0)


# --- totals and report


def test_totals():
    scores = [
        Score("a", "statement", "done", pages=3, pages_passed=2, rows_expected=60,
              rows_found=59, rows_matched=58, cost_paise=90, seconds=6.0),
        Score("b", "invoice", "failed", "x", pages=1, rows_expected=3, fields_expected=11,
              fields_matched=0, cost_paise=10, seconds=2.0),
    ]  # fmt: skip
    t = totals(scores)
    assert (t["documents"], t["documents_failed"], t["pages"]) == (2, 1, 4)
    assert t["row_recall"] == round(58 / 63, 4)
    assert t["row_precision"] == round(58 / 59, 4)
    assert t["field_accuracy"] == 0
    assert t["check_pass_rate"] == 0.5
    assert (t["cost_paise"], t["cost_paise_per_page"], t["seconds_per_page"]) == (100, 25, 2.0)


def test_totals_of_nothing():
    t = totals([])
    assert t["row_recall"] is None and t["cost_paise_per_page"] is None


def test_report_shows_numbers_but_never_document_text():
    s = score_statement("statement_nov26.pdf", ANSWER, statement_job(answer_pages()))
    report = format_report([s, Score("x.pdf", "invoice", "failed", "upload: 415 not a PDF")])
    assert "statement_nov26.pdf" in report
    assert "100.0%" in report
    assert "! upload: 415 not a PDF" in report
    narrations = {t["narration"] for p in ANSWER["pages"] for t in p["transactions"]}
    assert not any(n in report for n in narrations)


# --- run_eval: the real app, a fake LLM


@pytest.fixture
def samples(tmp_path):
    """The statement and both invoices, with their answer files, in a folder."""
    (tmp_path / "statement.pdf").write_bytes(STATEMENT_PDF)
    (tmp_path / "statement.expected.json").write_text(json.dumps(ANSWER))
    for name, inter in (("invoice_intra", False), ("invoice_inter", True)):
        (tmp_path / f"{name}.pdf").write_bytes(make_invoice(inter_state=inter)[0])
        (tmp_path / f"{name}.expected.json").write_text(
            json.dumps(invoice_expected(inter_state=inter))
        )
    return tmp_path


def perfect_reader(prompt: str) -> str:
    if prompt.startswith("Invoice"):
        inter = "27-Maharashtra" in prompt
        return json.dumps(invoice_values(inter_state=inter))
    return answer_for(prompt)


def test_a_perfect_reader_scores_100_percent(samples, settings):
    scores = run_eval(find_samples([samples]), settings, FakeLLM(perfect_reader))
    assert [(s.name, s.status) for s in scores] == [
        ("invoice_inter.pdf", "done"),
        ("invoice_intra.pdf", "done"),
        ("statement.pdf", "done"),
    ]
    t = totals(scores)
    assert t["row_recall"] == t["row_precision"] == t["field_accuracy"] == 1.0
    assert t["check_pass_rate"] == 1.0
    assert t["pages"] == 5  # 3 statement pages + 1 per invoice
    assert t["cost_paise"] > 0


def test_a_misreading_model_loses_points(samples, settings):
    def misreader(prompt: str) -> str:
        if prompt.startswith("Invoice"):
            return perfect_reader(prompt)
        rows = printed_rows(page_number(prompt))
        if page_number(prompt) == 2:
            del rows[5]  # drops a row, on both reads
        return reply(rows)

    scores = run_eval(find_samples([samples]), settings, FakeLLM(misreader))
    statement = next(s for s in scores if s.kind == "statement")
    assert (statement.rows_expected, statement.rows_matched) == (60, 59)
    assert statement.pages_passed == 2  # page 2 needs review
    assert totals(scores)["row_recall"] < 1


def test_the_eval_never_touches_the_real_database(samples, settings):
    run_eval(find_samples([samples]), settings, FakeLLM(perfect_reader))
    assert not settings.upload_dir.exists()  # a temporary folder was used instead


def test_locked_pdf_uses_the_password_in_the_answer_file(tmp_path, settings):
    (tmp_path / "locked.pdf").write_bytes(make_pdf(["hello"], password="ABCD1234"))
    answer = {"pages": [], "password": "ABCD1234"}
    (tmp_path / "locked.expected.json").write_text(json.dumps(answer))
    [s] = run_eval(find_samples([tmp_path]), settings, FakeLLM())
    # Unlocked fine; then "hello" isn't a statement or invoice, so the job can't start.
    assert s.error.startswith("start: 422")


def test_locked_pdf_without_a_password(tmp_path, settings):
    (tmp_path / "locked.pdf").write_bytes(make_pdf(["hello"], password="ABCD1234"))
    (tmp_path / "locked.expected.json").write_text(json.dumps({"pages": []}))
    [s] = run_eval(find_samples([tmp_path]), settings, FakeLLM())
    assert (s.status, s.error) == ("failed", 'locked: add "password" to the expected file')


def test_job_timeout(samples, settings):
    slow = FakeLLM(perfect_reader, delay=5)
    [s] = run_eval([samples / "invoice_intra.pdf"], settings, slow, timeout_s=0.3)
    assert s.error == "timed out after 0.3s"


# --- main


def test_main_prints_the_report_and_saves_json(samples, settings, tmp_path, capsys):
    out = tmp_path / "runs" / "before.json"
    code = main([str(samples), "--json", str(out)], settings=settings, llm=FakeLLM(perfect_reader))
    assert code == 0
    assert "row recall       100.0%" in capsys.readouterr().out
    saved = json.loads(out.read_text())
    assert saved["totals"]["documents"] == 3
    assert {s["name"] for s in saved["scores"]} == {
        "statement.pdf", "invoice_intra.pdf", "invoice_inter.pdf",
    }  # fmt: skip


def test_main_exit_code_is_1_when_a_document_fails(tmp_path, settings):
    (tmp_path / "locked.pdf").write_bytes(make_pdf(["hello"], password="x"))
    (tmp_path / "locked.expected.json").write_text(json.dumps({"pages": []}))
    assert main([str(tmp_path)], settings=settings, llm=FakeLLM()) == 1


def test_main_with_nothing_to_score(tmp_path, capsys):
    assert main([str(tmp_path)]) == 1
    assert "no PDFs" in capsys.readouterr().err
