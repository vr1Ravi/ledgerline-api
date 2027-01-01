from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import IntegrityError

from app.api.deps import RunnerDep, SessionDep
from app.api.schemas import JobOut, JobPageOut
from app.pdf.detect import DocType
from app.store import repo

router = APIRouter(tags=["jobs"])
SUPPORTED = {DocType.BANK_STATEMENT, DocType.GST_INVOICE}
ALREADY_RUNNING = "A job for this document is already running"


@router.post("/documents/{document_id}/jobs", status_code=202)
async def start_job(document_id: UUID, session: SessionDep, runner: RunnerDep) -> JobOut:
    doc = await repo.get_document(session, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    if doc.status != "ready":
        raise HTTPException(status_code=409, detail="Document is locked: unlock it first")
    if doc.doc_type not in SUPPORTED:
        raise HTTPException(
            status_code=422,
            detail="Unrecognised document: only bank statements and GST invoices are supported",
        )
    if await repo.find_active_job(session, document_id) is not None:
        raise HTTPException(status_code=409, detail=ALREADY_RUNNING)

    try:
        job = await repo.create_job(session, document_id)
    except IntegrityError:  # another request created one after our check
        await session.rollback()
        raise HTTPException(status_code=409, detail=ALREADY_RUNNING) from None
    runner.start(job.id)  # returns immediately; the work happens in the background
    return JobOut.model_validate(job)


@router.get("/jobs/{job_id}")
async def get_job(job_id: UUID, session: SessionDep) -> JobOut:
    job = await repo.get_job(session, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    pages = await repo.list_job_pages(session, job_id)
    out = JobOut.model_validate(job)
    out.pages = [JobPageOut.from_row(p) for p in pages]
    out.pages_needing_review = sum(1 for p in pages if p.status == "needs_review")
    out.cost_paise = await repo.job_cost(session, job_id)
    return out
