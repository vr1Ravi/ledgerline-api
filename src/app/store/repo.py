import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.store.tables import ClientRow, DocumentRow, JobPageRow, JobRow, LLMCallRow, utcnow


async def create_client(session: AsyncSession, *, name: str, gstin: str | None) -> ClientRow:
    client = ClientRow(name=name, gstin=gstin)
    session.add(client)
    await session.commit()
    return client


async def get_client(session: AsyncSession, client_id: uuid.UUID) -> ClientRow | None:
    return await session.get(ClientRow, client_id)


async def get_document(session: AsyncSession, document_id: uuid.UUID) -> DocumentRow | None:
    return await session.get(DocumentRow, document_id)


async def find_document(
    session: AsyncSession, client_id: uuid.UUID, sha256: str
) -> DocumentRow | None:
    stmt = select(DocumentRow).where(
        DocumentRow.client_id == client_id, DocumentRow.sha256 == sha256
    )
    return await session.scalar(stmt)


async def add_document(
    session: AsyncSession,
    *,
    client_id: uuid.UUID,
    sha256: str,
    original_filename: str,
    size_bytes: int,
    status: str,
    page_count: int | None,
    doc_type: str,
) -> DocumentRow:
    doc = DocumentRow(
        client_id=client_id,
        sha256=sha256,
        original_filename=original_filename,
        size_bytes=size_bytes,
        status=status,
        page_count=page_count,
        doc_type=doc_type,
    )
    session.add(doc)
    await session.commit()
    return doc


async def mark_ready(
    session: AsyncSession, doc: DocumentRow, *, page_count: int, doc_type: str
) -> DocumentRow:
    doc.status = "ready"
    doc.page_count = page_count
    doc.doc_type = doc_type
    await session.commit()
    return doc


ACTIVE_JOB_STATUSES = ("queued", "running")


async def create_job(session: AsyncSession, document_id: uuid.UUID) -> JobRow:
    job = JobRow(document_id=document_id, status="queued")
    session.add(job)
    await session.commit()
    return job


async def get_job(session: AsyncSession, job_id: uuid.UUID) -> JobRow | None:
    return await session.get(JobRow, job_id)


async def find_active_job(session: AsyncSession, document_id: uuid.UUID) -> JobRow | None:
    stmt = select(JobRow).where(
        JobRow.document_id == document_id, JobRow.status.in_(ACTIVE_JOB_STATUSES)
    )
    return await session.scalar(stmt)


async def list_job_pages(session: AsyncSession, job_id: uuid.UUID) -> list[JobPageRow]:
    stmt = select(JobPageRow).where(JobPageRow.job_id == job_id).order_by(JobPageRow.page_number)
    return list(await session.scalars(stmt))


async def fail_interrupted_jobs(session: AsyncSession) -> int:
    """At startup: jobs still queued/running belong to a process that died. Close them,
    or find_active_job blocks their documents forever."""
    result = await session.execute(
        update(JobRow)
        .where(JobRow.status.in_(ACTIVE_JOB_STATUSES))
        .values(status="failed", error="interrupted by server restart", finished_at=utcnow())
    )
    await session.commit()
    return result.rowcount


async def document_cost(session: AsyncSession, document_id: uuid.UUID) -> int:
    stmt = select(func.coalesce(func.sum(LLMCallRow.cost_paise), 0)).where(
        LLMCallRow.document_id == document_id
    )
    return int(await session.scalar(stmt) or 0)


async def job_cost(session: AsyncSession, job_id: uuid.UUID) -> int:
    stmt = select(func.coalesce(func.sum(LLMCallRow.cost_paise), 0)).where(
        LLMCallRow.job_id == job_id
    )
    return int(await session.scalar(stmt) or 0)


@dataclass(frozen=True)
class ModelUsage:
    model: str
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost_paise: int


async def usage_by_model(
    session: AsyncSession, client_id: uuid.UUID, start: datetime, end: datetime
) -> list[ModelUsage]:
    """Totals per model for one client between start and end.
    The database adds it up: never load every row into Python to sum it."""

    stmt = (
        select(
            LLMCallRow.model,
            func.count(),
            func.sum(case((LLMCallRow.status == "error", 1), else_=0)),
            func.sum(LLMCallRow.input_tokens),
            func.sum(LLMCallRow.output_tokens),
            func.sum(LLMCallRow.cost_paise),
        )
        .where(
            LLMCallRow.client_id == client_id,
            LLMCallRow.created_at >= start,
            LLMCallRow.created_at < end,
        )
        .group_by(LLMCallRow.model)
        .order_by(LLMCallRow.model)
    )

    rows = await session.execute(stmt)
    return [ModelUsage(model, *(int(v) for v in totals)) for model, *totals in rows]
