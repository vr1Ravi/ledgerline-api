import pytest
from pydantic import ValidationError

from app.api.schemas import LineItemOut, TransactionOut
from app.events.models import (
    JobCancelled,
    JobCompleted,
    JobFailed,
    JobStarted,
    PageChecked,
    PageStarted,
    RowAdded,
    event_adapter,
    is_final,
)

TRANSACTION = {
    "date": "2026-11-03",
    "narration": "UPI/RENT",
    "reference": None,
    "debit": 1_800_000,
    "credit": None,
    "balance": 4_200_000,
    "needs_review": False,
    "review_reason": None,
}
LINE_ITEM = {
    "description": "Rice",
    "hsn": "1006",
    "quantity": "4",
    "rate": 180_000,
    "discount": 0,
    "gst_rate": "5",
    "taxable_value": 720_000,
    "needs_review": False,
    "review_reason": None,
}


def test_type_is_filled_in():
    assert PageStarted(page=2).type == "page.started"
    assert PageStarted(page=2).seq == 0  # the bus numbers it


def test_adapter_picks_the_class_from_type():
    data = {"type": "job.started", "doc_type": "bank_statement", "pages_total": 3}
    event = event_adapter.validate_python(data)
    assert isinstance(event, JobStarted)
    assert event.pages_total == 3


def test_round_trip_through_json():
    event = PageChecked(seq=7, page=2, status="needs_review", issues=1)
    assert event_adapter.validate_json(event.model_dump_json()) == event


def test_unknown_type_is_rejected():
    with pytest.raises(ValidationError):
        event_adapter.validate_python({"type": "job.exploded"})


def test_fields_are_checked():
    with pytest.raises(ValidationError):
        PageChecked(page=1, status="great", issues=0)  # not a page status


def test_events_are_frozen():
    event = PageStarted(page=1)
    with pytest.raises(ValidationError):
        event.page = 2


def test_row_added_carries_a_transaction_or_a_line_item():
    row = RowAdded(page=1, row=1, data=TRANSACTION)
    assert isinstance(row.data, TransactionOut)
    item = RowAdded(page=1, row=1, data=LINE_ITEM)
    assert isinstance(item.data, LineItemOut)
    assert event_adapter.validate_json(item.model_dump_json()) == item


def test_final_events():
    completed = JobCompleted(pages_done=1, pages_failed=0, pages_needing_review=0, cost_paise=5)
    assert is_final(completed)
    assert is_final(JobFailed(error="x", cost_paise=0))
    assert is_final(JobCancelled(cost_paise=0))
    assert not is_final(PageStarted(page=1))
