import asyncio
import logging
from pathlib import PurePath
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, UploadFile
from sqlalchemy.exc import IntegrityError

from app.api.deps import SessionDep, SettingsDep
from app.api.schemas import DocumentOut
from app.store import repo
from app.store.files import UploadError, save_pdf

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/clients/{client_id}/documents", tags=["documents"])


def clean_filename(name: str | None) -> str:
    """For display only. Never used to build a path."""
    if not name:
        return "document.pdf"
    base = PurePath(name.replace("\\", "/")).name
    return base[:255] or "document.pdf"


@router.post("", status_code=201)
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

    # 4. Dedup, including two identical uploads at the same moment.
    existing = await repo.find_document(session, client_id, saved.sha256)
    if existing is None:
        try:
            doc = await repo.add_document(
                session,
                client_id=client_id,
                sha256=saved.sha256,
                original_filename=clean_filename(file.filename),
                size_bytes=saved.size_bytes,
            )
        except IntegrityError:
            # Another request inserted the same (client, sha256) first.
            await session.rollback()
            existing = await repo.find_document(session, client_id, saved.sha256)
            if existing is None:
                raise
        else:
            logger.info(
                "document uploaded id=%s size=%d sha=%s",
                doc.id,
                doc.size_bytes,
                doc.sha256[:12],
            )
            return DocumentOut.model_validate(doc)

    response.status_code = 200
    logger.info("duplicate upload id=%s sha=%s", existing.id, existing.sha256[:12])
    return DocumentOut.model_validate(existing).model_copy(update={"duplicate": True})
