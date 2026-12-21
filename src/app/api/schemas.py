from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from app.llm.schemas import LLMPage

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ClientCreate(BaseModel):
    name: Name
    gstin: str | None = None


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    gstin: str | None
    created_at: datetime


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    client_id: UUID
    original_filename: str
    size_bytes: int
    sha256: str
    status: str
    created_at: datetime
    duplicate: bool = False
    page_count: int | None
    doc_type: str


class UnlockRequest(BaseModel):
    # SecretStr: shows as '**********' if the model is ever printed or logged.
    password: SecretStr = Field(min_length=1, max_length=128)


class JobPageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    page_number: int
    status: str
    error: str | None
    extraction: LLMPage | None


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    status: str
    error: str | None
    pages_total: int | None
    pages_done: int
    pages_failed: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    pages: list[JobPageOut] = []
