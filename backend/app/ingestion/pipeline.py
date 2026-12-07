"""Background ingestion pipeline: read storage -> parse -> chunk -> embed -> Qdrant."""

import logging
import uuid

from sqlalchemy import select

from app.core.storage import get_storage
from app.db.models import Document
from app.db.session import get_session_factory, set_tenant_context
from app.ingestion.chunker import chunk_pages
from app.ingestion.embedder import embed_documents
from app.ingestion.parser import parse_document_bytes
from app.ingestion.qdrant_store import upsert_document_chunks

logger = logging.getLogger(__name__)


async def process_document_ingestion(
    *,
    tenant_id: uuid.UUID,
    doc_id: uuid.UUID,
    filename: str,
    collection_name: str | None = None,
) -> None:
    """Parse, chunk, embed, and index an uploaded document into Qdrant."""
    factory = get_session_factory()
    storage = get_storage()

    try:
        async with factory() as session:
            await set_tenant_context(session, tenant_id)
            doc = (
                await session.execute(
                    select(Document).where(
                        Document.id == doc_id,
                        Document.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if doc is None:
                return

            doc.status = "PROCESSING"
            storage_key = doc.storage_key
            title = doc.title
            layer_id = doc.layer_id
            await session.commit()

        raw_bytes = await storage.read_bytes(storage_key)
        pages = parse_document_bytes(raw_bytes, filename)
        chunks = chunk_pages(pages)
        if not chunks:
            raise ValueError("No extractable text found in document.")

        dense_vectors, sparse_vectors = await embed_documents([c.text for c in chunks])
        await upsert_document_chunks(
            tenant_id=tenant_id,
            doc_id=doc_id,
            layer_id=layer_id,
            title=title,
            chunks=chunks,
            dense_vectors=dense_vectors,
            sparse_vectors=sparse_vectors,
            collection_name=collection_name,
        )

        async with factory() as session:
            await set_tenant_context(session, tenant_id)
            doc = (
                await session.execute(
                    select(Document).where(
                        Document.id == doc_id,
                        Document.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if doc is not None:
                doc.status = "READY"
                doc.chunk_count = len(chunks)
                doc.error_message = None
                await session.commit()
    except Exception as exc:
        logger.exception("Document ingestion failed for doc_id=%s", doc_id)
        async with factory() as session:
            await set_tenant_context(session, tenant_id)
            doc = (
                await session.execute(
                    select(Document).where(
                        Document.id == doc_id,
                        Document.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if doc is not None:
                doc.status = "FAILED"
                doc.error_message = str(exc)[:500]
                await session.commit()
