import asyncio
import logging
from pathlib import PurePath
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, UploadFile
from sqlalchemy.exc import IntegrityError

from app.api.deps import SessionDep, SettingsDep
from app.api.schemas import DocumentOut, UnlockRequest
from app.pdf.detect import DocType, detect_doc_type
from app.pdf.reader import (
    PdfPasswordRequired,
    PdfUnreadable,
    PdfWrongPassword,
    read_pdf_info,
    save_decrypted,
)
from app.store import repo
from app.store.files import UploadError, save_pdf, stored_path
from app.store.tables import DocumentRow

logger = logging.getLogger(__name__)

router = APIRouter(tags=["documents"])


def clean_filename(name: str | None) -> str:
    """For display only. Never used to build a path."""
    if not name:
        return "document.pdf"
    base = PurePath(name.replace("\\", "/")).name
    return base[:255] or "document.pdf"


def duplicate_of(doc: DocumentRow, response: Response) -> DocumentOut:
    response.status_code = 200
    logger.info("duplicate upload id=%s sha=%s", doc.id, doc.sha256[:12])
    return DocumentOut.model_validate(doc).model_copy(update={"duplicate": True})


@router.post("/clients/{client_id}/documents", status_code=201)
async def upload_document(
    client_id: UUID,
    file: UploadFile,
    response: Response,
    settings: SettingsDep,
    session: SessionDep,
) -> DocumentOut:
    # 1. The client must exist.
    if await repo.get_client(session, client_id) is None:
        raise HTTPException(status_code=404, detail="Client not found")

    # 2. Quick early reject. save_pdf's own byte count is the real check.
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if file.size is not None and file.size > max_bytes:
        raise HTTPException(status_code=413, detail=f"File is larger than {max_bytes} bytes")

    # 3. Hash, check, and write in a thread so the event loop isn't blocked.
    client_dir = settings.upload_dir / str(client_id)  # built from a UUID only
    try:
        saved = await asyncio.to_thread(save_pdf, file.file, client_dir, max_bytes)
    except UploadError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    finally:
        await file.close()

    # 4. Already have it? Skip the PDF work entirely.
    existing = await repo.find_document(session, client_id, saved.sha256)
    if existing is not None:
        return duplicate_of(existing, response)

    # 5. Open the PDF (in a thread: parsing is CPU work) and detect its type.
    page_count: int | None = None
    doc_type = DocType.UNKNOWN
    try:
        info = await asyncio.to_thread(read_pdf_info, saved.path)
    except PdfPasswordRequired:
        status = "needs_password"
    except PdfUnreadable as e:
        saved.path.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="PDF is damaged or unreadable") from e
    else:
        status = "ready"
        page_count = info.page_count
        doc_type = detect_doc_type(info.sample_text)

    # 6. Insert. Two identical uploads at once: the unique constraint picks one winner.
    try:
        doc = await repo.add_document(
            session,
            client_id=client_id,
            sha256=saved.sha256,
            original_filename=clean_filename(file.filename),
            size_bytes=saved.size_bytes,
            status=status,
            page_count=page_count,
            doc_type=doc_type,
        )
    except IntegrityError:
        await session.rollback()
        existing = await repo.find_document(session, client_id, saved.sha256)
        if existing is None:
            raise
        return duplicate_of(existing, response)

    logger.info(
        "document uploaded id=%s size=%d sha=%s status=%s type=%s pages=%s",
        doc.id,
        doc.size_bytes,
        doc.sha256[:12],
        doc.status,
        doc.doc_type,
        doc.page_count,
    )
    return DocumentOut.model_validate(doc)


@router.get("/documents/{document_id}")
async def get_document(document_id: UUID, session: SessionDep) -> DocumentOut:
    doc = await repo.get_document(session, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return DocumentOut.model_validate(doc)


@router.post("/documents/{document_id}/unlock")
async def unlock_document(
    document_id: UUID,
    body: UnlockRequest,
    settings: SettingsDep,
    session: SessionDep,
) -> DocumentOut:
    doc = await repo.get_document(session, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    if doc.status != "needs_password":
        raise HTTPException(status_code=409, detail="Document is not locked")

    src = stored_path(settings.upload_dir, doc.client_id, doc.sha256)
    dest = stored_path(settings.upload_dir, doc.client_id, doc.sha256, decrypted=True)
    try:
        info = await asyncio.to_thread(save_decrypted, src, body.password.get_secret_value(), dest)
    except PdfWrongPassword as e:
        raise HTTPException(status_code=400, detail="Wrong password") from e
    except PdfUnreadable as e:
        raise HTTPException(status_code=422, detail="PDF is damaged or unreadable") from e

    doc = await repo.mark_ready(
        session, doc, page_count=info.page_count, doc_type=detect_doc_type(info.sample_text)
    )
    logger.info("document unlocked id=%s pages=%d", doc.id, doc.page_count)
    return DocumentOut.model_validate(doc)
