from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import SessionDep
from app.api.schemas import ClientCreate, ClientOut, ModelUsageOut, UsageOut
from app.store import repo
from app.store.tables import utcnow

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


Month = Annotated[str, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$", examples=["2026-12"])]


@router.get("/{client_id}/usage")
async def get_usage(client_id: UUID, session: SessionDep, month: Month | None = None) -> UsageOut:
    if await repo.get_client(session, client_id) is None:
        raise HTTPException(status_code=404, detail="Client not found")

    month = month or utcnow().strftime("%Y-%m")
    year, mon = (int(part) for part in month.split("-"))
    start = datetime(year, mon, 1)
    end = datetime(year + mon // 12, mon % 12 + 1, 1)

    models = await repo.usage_by_model(session, client_id, start, end)
    return UsageOut(
        client_id=client_id,
        month=month,
        calls=sum(m.calls for m in models),
        failed_calls=sum(m.failed_calls for m in models),
        input_tokens=sum(m.input_tokens for m in models),
        output_tokens=sum(m.output_tokens for m in models),
        cost_paise=sum(m.cost_paise for m in models),
        by_model=[ModelUsageOut.model_validate(m) for m in models],
    )
