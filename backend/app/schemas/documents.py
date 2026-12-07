"""Schemas for document uploads, layer moves, and secure previews."""

from datetime import datetime
import uuid

from pydantic import BaseModel


class DocumentResponse(BaseModel):
    id: uuid.UUID
    title: str
    file_type: str
    layer_id: uuid.UUID
    layer_name: str
    layer_rank: int
    chunk_count: int
    status: str
    error_message: str | None
    uploaded_by: uuid.UUID | None
    created_at: datetime


class DocumentLayerMoveRequest(BaseModel):
    layer_id: uuid.UUID


class DocumentPreviewResponse(BaseModel):
    doc_id: uuid.UUID
    url: str | None
    storage_mode: str
