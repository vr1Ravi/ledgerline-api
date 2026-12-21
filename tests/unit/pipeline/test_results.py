from datetime import date

from app.domain.models import Transaction
from app.pipeline.checks import Issue
from app.pipeline.convert import ConvertedPage
from app.pipeline.results import add_issues, build_result

T = Transaction(date=date(2026, 11, 2), narration="x", debit=100, credit=None, balance=900)
PAGE = ConvertedPage(1000, None, [T, T])


def test_build_result_is_json_ready():
    result = build_result(PAGE, [])
    assert result["transactions"][0]["date"] == "2026-11-02"
    assert result["transactions"][0]["debit"] == 100
    assert result["transactions"][0]["needs_review"] is False
    assert result["issues"] == []


def test_issues_flag_their_rows():
    result = build_result(PAGE, [Issue("balance_mismatch", "row 2: off", row=2)])
    flags = [t["needs_review"] for t in result["transactions"]]
    assert flags == [False, True]
    assert result["transactions"][1]["review_reason"] == "row 2: off"


def test_page_level_issue_flags_no_row():
    result = build_result(PAGE, [Issue("closing_mismatch", "closing off")])
    assert not any(t["needs_review"] for t in result["transactions"])
    assert result["issues"] == [{"kind": "closing_mismatch", "message": "closing off", "row": None}]


def test_add_issues_returns_a_new_dict_and_keeps_old_issues():
    first = build_result(PAGE, [Issue("balance_mismatch", "a", row=1)])
    second = add_issues(first, [Issue("page_break", "b", row=1)])
    assert second is not first
    assert first["transactions"][0]["review_reason"] == "a"  # original untouched
    assert [i["kind"] for i in second["issues"]] == ["balance_mismatch", "page_break"]
