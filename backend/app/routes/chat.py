"""Layer-filtered RAG chat query endpoint."""

import time

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import AuthContext, get_current_tenant_db, get_current_user
from app.db.models import AuditLog, Layer
from app.generation.rag import generate_grounded_answer
from app.retrieval.search import is_sensitive_probe, search_authorized_chunks
from app.schemas.chat import ChatQueryRequest, ChatQueryResponse, CitationItem

router = APIRouter(prefix="/chat", tags=["chat"])


@router.post("/query", response_model=ChatQueryResponse)
async def chat_query(
    body: ChatQueryRequest,
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> ChatQueryResponse:
    """Answer a question using pre-retrieval layer-filtered hybrid search + Gemini."""
    started = time.perf_counter()

    chunks = await search_authorized_chunks(
        tenant_id=auth.tenant_id,
        allowed_layer_ids=auth.allowed_layer_ids,
        query_text=body.query,
    )
    generated = await generate_grounded_answer(query_text=body.query, chunks=chunks)

    layer_names: dict = {}
    if generated.cited_chunks:
        layer_res = await db.execute(
            select(Layer.id, Layer.name).where(Layer.tenant_id == auth.tenant_id)
        )
        layer_names = {row[0]: row[1] for row in layer_res.all()}

    citations = [
        CitationItem(
            doc_id=chunk.doc_id,
            title=chunk.title,
            layer_id=chunk.layer_id,
            layer_name=layer_names.get(chunk.layer_id, "Unknown"),
            page_number=chunk.page_number,
            snippet=chunk.text[:240],
            score=round(chunk.score, 4),
        )
        for chunk in generated.cited_chunks
    ]

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    probing_alert = (not generated.found_answer) and is_sensitive_probe(body.query)

    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="QUERY",
            query_text=body.query,
            retrieved_doc_ids=[str(c.doc_id) for c in citations],
            probing_alert=probing_alert,
            latency_ms=elapsed_ms,
        )
    )
    await db.flush()

    return ChatQueryResponse(
        answer=generated.answer,
        found_answer=generated.found_answer,
        citations=citations,
        latency_ms=elapsed_ms,
    )
