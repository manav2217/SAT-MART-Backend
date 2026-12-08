from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.catalogue.schemas import GstRate, Paise, Stock
from app.modules.sync.models import SyncStatus

MAX_BATCH = 1000


class IngestItem(BaseModel):
    """One item from the billing software. Leave a field out if the source does not have it."""

    model_config = ConfigDict(str_strip_whitespace=True)

    external_id: Annotated[str, Field(min_length=1, max_length=100)]
    name: Annotated[str, Field(min_length=1, max_length=300)]
    barcode: Annotated[str | None, Field(max_length=64)] = None
    brand: Annotated[str | None, Field(max_length=200)] = None
    unit: Annotated[str | None, Field(max_length=50)] = None
    mrp_paise: Paise | None = None
    price_paise: Paise | None = None
    stock: Stock | None = None
    gst_rate: GstRate | None = None
    # The category's name. Used only when the item is new.
    category: Annotated[str | None, Field(max_length=200)] = None


class IngestBatch(BaseModel):
    items: Annotated[list[IngestItem], Field(min_length=1, max_length=MAX_BATCH)]


class IngestResult(BaseModel):
    upserted: int
    created: int


class CompleteRun(BaseModel):
    # Hide synced items this run did not send. Skipped when the run sent nothing.
    discontinue_missing: bool = True
    message: Annotated[str | None, Field(max_length=500)] = None


class FailRun(BaseModel):
    message: Annotated[str, Field(min_length=1, max_length=2000)]


class SyncRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: SyncStatus
    started_at: datetime
    finished_at: datetime | None
    items_upserted: int
    items_created: int
    items_discontinued: int
    message: str | None


class AgentIdentity(BaseModel):
    tenant_id: UUID
    store_id: UUID
    store_name: str


class AgentKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class AgentKeyCreate(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=100)]


class AgentKeyCreated(AgentKeyOut):
    # The whole key. Shown this once; it cannot be read again.
    key: str
