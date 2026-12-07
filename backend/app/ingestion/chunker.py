"""Token-aware overlapping chunker preserving source page numbers."""

from dataclasses import dataclass

import tiktoken

from app.ingestion.parser import ParsedPage

_ENCODING = tiktoken.get_encoding("cl100k_base")


@dataclass(frozen=True)
class TextChunk:
    """A single token-bounded chunk ready for embedding and Qdrant indexing."""

    chunk_index: int
    page_number: int
    text: str


def chunk_pages(
    pages: list[ParsedPage],
    *,
    chunk_tokens: int = 450,
    overlap_tokens: int = 75,
) -> list[TextChunk]:
    """Split parsed pages into overlapping token windows while preserving page metadata."""
    if chunk_tokens <= overlap_tokens:
        raise ValueError("chunk_tokens must be greater than overlap_tokens.")

    step = chunk_tokens - overlap_tokens
    chunks: list[TextChunk] = []
    chunk_idx = 0

    for page in pages:
        tokens = _ENCODING.encode(page.text)
        if not tokens:
            continue

        start = 0
        while start < len(tokens):
            window = tokens[start : start + chunk_tokens]
            decoded = _ENCODING.decode(window).strip()
            if decoded:
                chunks.append(
                    TextChunk(
                        chunk_index=chunk_idx,
                        page_number=page.page_number,
                        text=decoded,
                    )
                )
                chunk_idx += 1
            if start + chunk_tokens >= len(tokens):
                break
            start += step

    return chunks
