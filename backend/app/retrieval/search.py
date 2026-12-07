"""Pre-retrieval layer-filtered hybrid search (Dense + BM25 RRF) on Qdrant Cloud."""

import uuid

from qdrant_client import models

from app.ingestion.embedder import embed_query
from app.ingestion.qdrant_store import RetrievedChunk, ensure_collection, get_qdrant_client

_SENSITIVE_PROBE_TERMS: frozenset[str] = frozenset(
    {
        "acquisition",
        "m&a",
        "merger",
        "layoff",
        "layoffs",
        "severance",
        "salary",
        "salaries",
        "compensation",
        "board",
        "confidential",
        "executive",
        "ceo",
        "term sheet",
    }
)


def is_sensitive_probe(query_text: str) -> bool:
    """Detect whether a query contains sensitive executive/HR probe keywords."""
    lowered = query_text.lower()
    return any(term in lowered for term in _SENSITIVE_PROBE_TERMS)


async def search_authorized_chunks(
    *,
    tenant_id: uuid.UUID,
    allowed_layer_ids: tuple[uuid.UUID, ...] | list[uuid.UUID],
    query_text: str,
    limit: int = 6,
    prefetch_limit: int = 25,
    collection_name: str | None = None,
) -> list[RetrievedChunk]:
    """Run hybrid dense+sparse search strictly pre-filtered by tenant_id and allowed layers."""
    if not allowed_layer_ids:
        return []

    target = await ensure_collection(collection_name)
    client = get_qdrant_client()
    dense_vec, sparse_vec = await embed_query(query_text)

    security_filter = models.Filter(
        must=[
            models.FieldCondition(
                key="tenant_id",
                match=models.MatchValue(value=str(tenant_id)),
            ),
            models.FieldCondition(
                key="layer_id",
                match=models.MatchAny(any=[str(lid) for lid in allowed_layer_ids]),
            ),
        ]
    )

    prefetches = [
        models.Prefetch(
            query=dense_vec,
            using="dense",
            filter=security_filter,
            limit=prefetch_limit,
        ),
    ]
    if sparse_vec.indices:
        prefetches.append(
            models.Prefetch(
                query=models.SparseVector(
                    indices=sparse_vec.indices,
                    values=sparse_vec.values,
                ),
                using="sparse",
                filter=security_filter,
                limit=prefetch_limit,
            )
        )

    response = await client.query_points(
        collection_name=target,
        prefetch=prefetches,
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=limit,
        with_payload=True,
    )

    allowed_set = {str(lid) for lid in allowed_layer_ids}
    results: list[RetrievedChunk] = []
    for point in response.points:
        payload = point.payload or {}
        # Defense-in-depth invariant check on returned payload.
        if payload.get("tenant_id") != str(tenant_id):
            continue
        if payload.get("layer_id") not in allowed_set:
            continue

        results.append(
            RetrievedChunk(
                doc_id=uuid.UUID(payload["doc_id"]),
                layer_id=uuid.UUID(payload["layer_id"]),
                title=str(payload.get("title", "Untitled")),
                page_number=int(payload.get("page_number", 1)),
                chunk_index=int(payload.get("chunk_index", 0)),
                text=str(payload.get("text", "")),
                score=float(point.score or 0.0),
            )
        )

    return results
