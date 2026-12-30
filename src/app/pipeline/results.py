"""The JSON stored per page: checked rows in paise, each flagged if a check points at it."""

from typing import Any

from app.pipeline.checks import Issue
from app.pipeline.convert import ConvertedPage


def build_result(page: ConvertedPage, issues: list[Issue]) -> dict[str, Any]:
    result = {
        "opening_balance": page.opening_balance,
        "closing_balance": page.closing_balance,
        "transactions": [
            {**t.model_dump(mode="json"), "needs_review": False, "review_reason": None}
            for t in page.transactions
        ],
        "issues": [],
    }
    return add_issues(result, issues)


def add_issues(result: dict[str, Any], issues: list[Issue], *, rows: str = "transactions") -> dict[str, Any]:
    """Return a NEW dict (SQLAlchemy only notices a JSON change if the object is replaced).

    rows names the list that issue.row points into: "transactions", or "line_items".
    """

    flagged = [dict(r) for r in result[rows]]
    for issue in issues:
        if issue.row is not None and 1 <= issue.row <= len(flagged):
            row = flagged[issue.row - 1]
            row["needs_review"] = True
            row["review_reason"] = issue.message

    return {
        **result,
        rows: flagged,
        "issues": [*result["issues"], *(i.as_dict() for i in issues)]
    }
