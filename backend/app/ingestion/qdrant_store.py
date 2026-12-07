"""Qdrant Cloud collection lifecycle, batched upserts, layer moves, and atomic deletes."""

from dataclasses import dataclass
import uuid

from qdrant_client import AsyncQdrantClient, models

from app.core.config import settings
from app.ingestion.chunker import TextChunk
from app.ingestion.embedder import SparseVec

_qdrant_client: AsyncQdrantClient | None = None
_initialized_collections: set[str] = set()


@dataclass(frozen=True)
class RetrievedChunk:
    """Authorized chunk returned from pre-filtered Qdrant hybrid search."""

    doc_id: uuid.UUID
    layer_id: uuid.UUID
    title: str
    page_number: int
    chunk_index: int
    text: str
    score: float


def get_qdrant_client() -> AsyncQdrantClient:
    """Lazily create and return the shared AsyncQdrantClient."""
    global _qdrant_client
    if _qdrant_client is None:
        if not settings.QDRANT_URL or not settings.QDRANT_API_KEY:
            raise RuntimeError("QDRANT_URL and QDRANT_API_KEY must be set in backend/.env.")
        _qdrant_client = AsyncQdrantClient(
            url=settings.QDRANT_URL,
            api_key=settings.QDRANT_API_KEY,
        )
    return _qdrant_client


async def close_qdrant_client() -> None:
    """Close Qdrant HTTP/gRPC client cleanly on app shutdown."""
    global _qdrant_client
    if _qdrant_client is not None:
        await _qdrant_client.close()
        _qdrant_client = None
        _initialized_collections.clear()


async def ensure_collection(collection_name: str | None = None) -> str:
    """Create the hybrid collection and security payload indexes if they do not exist."""
    target = collection_name or settings.QDRANT_COLLECTION
    if target in _initialized_collections:
        return target

    client = get_qdrant_client()
    exists = await client.collection_exists(collection_name=target)
    if not exists:
        await client.create_collection(
            collection_name=target,
            vectors_config={
                "dense": models.VectorParams(
                    size=settings.EMBEDDING_DIM,
                    distance=models.Distance.COSINE,
                )
            },
            sparse_vectors_config={
                "sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)
            },
        )
        await client.create_payload_index(
            collection_name=target,
            field_name="tenant_id",
            field_schema=models.KeywordIndexParams(
                type=models.KeywordIndexType.KEYWORD,
                is_tenant=True,
            ),
        )
        await client.create_payload_index(
            collection_name=target,
            field_name="layer_id",
            field_schema=models.PayloadSchemaType.KEYWORD,
        )
        await client.create_payload_index(
            collection_name=target,
            field_name="doc_id",
            field_schema=models.PayloadSchemaType.KEYWORD,
        )

    _initialized_collections.add(target)
    return target


async def upsert_document_chunks(
    *,
    tenant_id: uuid.UUID,
    doc_id: uuid.UUID,
    layer_id: uuid.UUID,
    title: str,
    chunks: list[TextChunk],
    dense_vectors: list[list[float]],
    sparse_vectors: list[SparseVec],
    collection_name: str | None = None,
) -> None:
    """Upsert chunk vectors and security payloads into Qdrant in batches."""
    target = await ensure_collection(collection_name)
    client = get_qdrant_client()

    points: list[models.PointStruct] = []
    for chunk, dense_vec, sparse_vec in zip(chunks, dense_vectors, sparse_vectors, strict=True):
        point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}:{chunk.chunk_index}"))
        points.append(
            models.PointStruct(
                id=point_id,
                vector={
                    "dense": dense_vec,
                    "sparse": models.SparseVector(
                        indices=sparse_vec.indices,
                        values=sparse_vec.values,
                    ),
                },
                payload={
                    "tenant_id": str(tenant_id),
                    "doc_id": str(doc_id),
                    "layer_id": str(layer_id),
                    "title": title,
                    "page_number": chunk.page_number,
                    "chunk_index": chunk.chunk_index,
                    "text": chunk.text,
                },
            )
        )

    for start in range(0, len(points), 250):
        await client.upsert(
            collection_name=target,
            points=points[start : start + 250],
            wait=True,
        )


def _doc_filter(tenant_id: uuid.UUID, doc_id: uuid.UUID) -> models.Filter:
    return models.Filter(
        must=[
            models.FieldCondition(
                key="tenant_id",
                match=models.MatchValue(value=str(tenant_id)),
            ),
            models.FieldCondition(
                key="doc_id",
                match=models.MatchValue(value=str(doc_id)),
            ),
        ]
    )


async def update_document_layer_in_qdrant(
    *,
    tenant_id: uuid.UUID,
    doc_id: uuid.UUID,
    new_layer_id: uuid.UUID,
    collection_name: str | None = None,
) -> None:
    """Update layer_id on all chunks of a document in-place with zero re-embedding."""
    target = await ensure_collection(collection_name)
    client = get_qdrant_client()
    await client.set_payload(
        collection_name=target,
        payload={"layer_id": str(new_layer_id)},
        points=_doc_filter(tenant_id, doc_id),
        wait=True,
    )


async def delete_document_from_qdrant(
    *,
    tenant_id: uuid.UUID,
    doc_id: uuid.UUID,
    collection_name: str | None = None,
) -> None:
    """Delete all vector chunks belonging to a document."""
    target = await ensure_collection(collection_name)
    client = get_qdrant_client()
    await client.delete(
        collection_name=target,
        points_selector=_doc_filter(tenant_id, doc_id),
        wait=True,
    )
