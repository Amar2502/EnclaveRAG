"""Schemas for layer-scoped RAG chat queries and security audit logs."""

from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


class ChatQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


class CitationItem(BaseModel):
    doc_id: uuid.UUID
    title: str
    layer_id: uuid.UUID
    layer_name: str
    page_number: int
    snippet: str
    score: float


class ChatQueryResponse(BaseModel):
    answer: str
    found_answer: bool
    citations: list[CitationItem]
    latency_ms: int


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID | None
    user_layer_id: uuid.UUID | None
    action: str
    query_text: str | None
    retrieved_doc_ids: list[str]
    probing_alert: bool
    latency_ms: int | None
    created_at: datetime
