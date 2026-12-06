from fastapi import FastAPI

app = FastAPI(
    title="EnclaveRAG API",
    version="0.1.0",
    description="Multi-tenant layer-secured enterprise RAG platform.",
)


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str]:
    """Return basic service liveness status."""
    return {"status": "ok"}
