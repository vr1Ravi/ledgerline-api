from uuid import UUID

from fastapi import APIRouter, HTTPException

from app.api.deps import SessionDep
from app.api.schemas import ClientCreate, ClientOut
from app.store import repo

router = APIRouter(prefix="/clients", tags=["clients"])


@router.post("", status_code=201)
async def create_client(body: ClientCreate, session: SessionDep) -> ClientOut:
    client = await repo.create_client(session, name=body.name, gstin=body.gstin)
    return ClientOut.model_validate(client)


@router.get("/{client_id}")
async def get_client(client_id: UUID, session: SessionDep) -> ClientOut:
    client = await repo.get_client(session, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="Client not found")
    return ClientOut.model_validate(client)
