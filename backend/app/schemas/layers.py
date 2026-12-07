"""Schemas for dynamic organization security layers."""

from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


class LayerCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    insert_after_layer_id: uuid.UUID | None = None


class LayerUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)


class LayerReorderRequest(BaseModel):
    ordered_layer_ids: list[uuid.UUID] = Field(min_length=1)


class LayerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    rank: int
    description: str | None
    created_at: datetime
