from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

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
