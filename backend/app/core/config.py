"""Application settings loaded from environment variables (.env)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App
    APP_NAME: str = "EnclaveRAG API"
    ENV: str = "dev"
    DEBUG: bool = True
    FRONTEND_URL: str = "http://localhost:3000"

    # Neon PostgreSQL
    DATABASE_URL: str = ""
    DATABASE_URL_POOLED: str = ""

    # Neon Object Storage (S3-compatible)
    AWS_ENDPOINT_URL_S3: str = ""
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = ""
    S3_BUCKET: str = ""

    # JWT Auth
    JWT_SECRET: str = "change-me-in-production"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 540  # 9 hours (full workday)
    INVITE_TOKEN_EXPIRE_HOURS: int = 168  # 7 days

    # Qdrant Cloud
    QDRANT_URL: str = ""
    QDRANT_API_KEY: str = ""
    QDRANT_COLLECTION: str = "enclave_chunks"

    # Storage & Cache
    STORAGE_DIR: str = "./storage"
    CACHE_TTL_SECONDS: int = 30

    # AI Providers
    GEMINI_API_KEY: str = ""
    EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIM: int = 768
    LLM_MODEL: str = "gemini-2.5-flash"
    COHERE_API_KEY: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
