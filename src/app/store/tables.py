import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class ClientRow(Base):
    __tablename__ = "clients"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(15))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class DocumentRow(Base):
    __tablename__ = "documents"

    __table_args__ = (UniqueConstraint("client_id", "sha256", name="uq_documents_client_sha256"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), index=True
    )
    sha256: Mapped[str] = mapped_column(String(64))
    original_filename: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int]

    status: Mapped[str] = mapped_column(String(20))  # ready | needs_password
    page_count: Mapped[int | None]  # None until the PDF is unlocked
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    doc_type: Mapped[str] = mapped_column(String(20))  # bank_statement | gst_invoice | unknown


class JobRow(Base):
    __tablename__ = "jobs"
    # One queued/running job per document, enforced by the database: two "start" clicks
    # at the same moment can both pass the API's check, and each job would be charged.
    __table_args__ = (
        Index(
            "uq_jobs_one_active_per_document",
            "document_id",
            unique=True,
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(20))  # queued | running | done | failed
    error: Mapped[str | None] = mapped_column(String(500))
    pages_total: Mapped[int | None]
    pages_done: Mapped[int] = mapped_column(default=0)
    pages_failed: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class JobPageRow(Base):
    __tablename__ = "job_pages"
    __table_args__ = (UniqueConstraint("job_id", "page_number", name="uq_job_pages_job_page"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int]
    status: Mapped[str] = mapped_column(String(20))  # done | needs_review | failed
    error: Mapped[str | None] = mapped_column(String(500))
    attempts: Mapped[int] = mapped_column(default=0)  # LLM extractions: 1, or 2 if repaired
    extraction: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # last raw LLMPage
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # checked rows, in paise
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)


class LLMCallRow(Base):
    """One row per provider call: retries, fallbacks and repairs included."""

    __tablename__ = "llm_calls"
    __table_args__ = (Index("ix_llm_calls_client_created", "client_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int]
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(60))
    attempt: Mapped[int]
    status: Mapped[str] = mapped_column(String(10))
    error_kind: Mapped[str | None] = mapped_column(String(30))
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_paise: Mapped[int]
    latency_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
