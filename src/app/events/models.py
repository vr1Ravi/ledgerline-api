"""What GET /jobs/{id}/events sends: one model per event type, told apart by "type".

Events go to the user's own browser, so they may quote amounts (like the job JSON does),
but they never go into logs.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.api.schemas import LineItemOut, TransactionOut


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True)

    seq: int = 0  # set by the bus: 1, 2, 3... per job. The SSE id, for Last-Event-ID


class JobStarted(_Event):
    type: Literal["job.started"] = "job.started"
    doc_type: str
    pages_total: int


class PageStarted(_Event):
    type: Literal["page.started"] = "page.started"
    page: int


class RowAdded(_Event):
    type: Literal["row.added"] = "row.added"
    page: int
    row: int  # 1-based on its page
    data: TransactionOut | LineItemOut  # a statement row, or an invoice line item


class CheckFailed(_Event):
    type: Literal["check.failed"] = "check.failed"
    page: int
    kind: str
    message: str
    row: int | None = None


class PageRepaired(_Event):
    """The repair read came back. problems_after == 0 means the repair fixed the page."""

    type: Literal["page.repaired"] = "page.repaired"
    page: int
    problems_before: int
    problems_after: int


class PageChecked(_Event):
    """A page is finished and saved: its rows were sent just before this."""

    type: Literal["page.checked"] = "page.checked"
    page: int
    status: Literal["done", "needs_review", "failed"]
    issues: int
    error: str | None = None


class LLMRetry(_Event):
    type: Literal["llm.retry"] = "llm.retry"
    page: int
    model: str
    attempt: int  # the attempt that failed
    error_kind: str
    delay_s: float


class LLMFallback(_Event):
    type: Literal["llm.fallback"] = "llm.fallback"
    page: int
    from_model: str
    to_model: str
    error_kind: str


class CostUpdated(_Event):
    type: Literal["cost.updated"] = "cost.updated"
    spent_paise: int
    limit_paise: int


class JobCompleted(_Event):
    type: Literal["job.completed"] = "job.completed"
    pages_done: int
    pages_failed: int
    pages_needing_review: int
    cost_paise: int


class JobFailed(_Event):
    type: Literal["job.failed"] = "job.failed"
    error: str
    cost_paise: int


class JobCancelled(_Event):
    type: Literal["job.cancelled"] = "job.cancelled"
    cost_paise: int


Event = Annotated[
    JobStarted
    | PageStarted
    | RowAdded
    | CheckFailed
    | PageRepaired
    | PageChecked
    | LLMRetry
    | LLMFallback
    | CostUpdated
    | JobCompleted
    | JobFailed
    | JobCancelled,
    Field(discriminator="type"),
]

# Parses any event from a dict or JSON, choosing the class by "type". Tests and clients use it.
event_adapter: TypeAdapter[Event] = TypeAdapter(Event)


def is_final(event: Event) -> bool:
    """The job's last event: the stream closes after it."""
    return isinstance(event, JobCompleted | JobFailed | JobCancelled)
