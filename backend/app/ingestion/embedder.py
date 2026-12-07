"""Dense (Gemini) and sparse (FastEmbed BM25) embedding generation."""

import asyncio
from dataclasses import dataclass
from functools import lru_cache

from fastembed import SparseTextEmbedding
from google import genai
from google.genai import types

from app.core.config import settings


@dataclass(frozen=True)
class SparseVec:
    """Sparse vector indices and weights compatible with Qdrant SparseVector."""

    indices: list[int]
    values: list[float]


@lru_cache
def _get_genai_client() -> genai.Client:
    if not settings.GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is not configured in backend/.env.")
    return genai.Client(api_key=settings.GEMINI_API_KEY)


@lru_cache
def _get_bm25_model() -> SparseTextEmbedding:
    return SparseTextEmbedding(model_name="Qdrant/bm25")


async def embed_documents(texts: list[str]) -> tuple[list[list[float]], list[SparseVec]]:
    """Compute Gemini dense embeddings and BM25 sparse vectors for document chunks."""
    if not texts:
        return [], []

    dense_vectors = await _embed_gemini_batch(texts, task_type="RETRIEVAL_DOCUMENT")
    sparse_vectors = await asyncio.to_thread(_embed_bm25_documents, texts)
    return dense_vectors, sparse_vectors


async def embed_query(query_text: str) -> tuple[list[float], SparseVec]:
    """Compute Gemini dense embedding and BM25 sparse vector for a search query."""
    dense_list = await _embed_gemini_batch([query_text], task_type="RETRIEVAL_QUERY")
    sparse_vec = await asyncio.to_thread(_embed_bm25_query, query_text)
    return dense_list[0], sparse_vec


async def _embed_gemini_batch(texts: list[str], *, task_type: str) -> list[list[float]]:
    client = _get_genai_client()
    all_vectors: list[list[float]] = []

    # Gemini embed_content handles up to 100 texts per batch cleanly.
    for start in range(0, len(texts), 50):
        batch = texts[start : start + 50]
        response = await asyncio.to_thread(
            client.models.embed_content,
            model=settings.EMBEDDING_MODEL,
            contents=batch,
            config=types.EmbedContentConfig(
                output_dimensionality=settings.EMBEDDING_DIM,
                task_type=task_type,
            ),
        )
        all_vectors.extend(list(item.values) for item in response.embeddings)
    return all_vectors


def _embed_bm25_documents(texts: list[str]) -> list[SparseVec]:
    model = _get_bm25_model()
    return [
        SparseVec(indices=vec.indices.tolist(), values=vec.values.tolist())
        for vec in model.embed(texts)
    ]


def _embed_bm25_query(query_text: str) -> SparseVec:
    model = _get_bm25_model()
    vec = next(model.query_embed(query_text))
    return SparseVec(indices=vec.indices.tolist(), values=vec.values.tolist())
