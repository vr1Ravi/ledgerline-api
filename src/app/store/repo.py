import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.store.tables import ClientRow, DocumentRow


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
