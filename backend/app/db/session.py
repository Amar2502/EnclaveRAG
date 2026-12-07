"""Async SQLAlchemy engine, session management, and transaction-local tenant RLS."""

from collections.abc import AsyncGenerator
from urllib.parse import urlparse
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def build_async_db_url_and_args(
    raw_url: str, *, pooled: bool = False
) -> tuple[str, dict[str, object]]:
    """Convert a Postgres URL into an asyncpg URL and connect_args (SSL + pooler safety)."""
    if not raw_url:
        raise RuntimeError("DATABASE_URL is not configured in backend/.env.")

    parsed = urlparse(raw_url.strip())
    scheme = "postgresql+asyncpg" if parsed.scheme in {"postgres", "postgresql"} else parsed.scheme
    base_url = f"{scheme}://{parsed.netloc}{parsed.path}"

    connect_args: dict[str, object] = {}
    hostname = parsed.hostname or ""
    if "sslmode=require" in raw_url or hostname.endswith(".neon.tech"):
        connect_args["ssl"] = "require"

    # Neon PgBouncer transaction pooling requires disabling asyncpg prepared statement cache.
    if pooled or "-pooler." in hostname:
        connect_args["statement_cache_size"] = 0

    return base_url, connect_args


def get_engine() -> AsyncEngine:
    """Lazily create and return the shared async SQLAlchemy engine."""
    global _engine
    if _engine is None:
        raw_url = settings.DATABASE_URL_POOLED or settings.DATABASE_URL
        db_url, connect_args = build_async_db_url_and_args(
            raw_url, pooled=bool(settings.DATABASE_URL_POOLED)
        )
        _engine = create_async_engine(
            db_url,
            connect_args=connect_args,
            pool_pre_ping=True,
            echo=False,
        )
    return _engine


async def dispose_engine() -> None:
    """Dispose the shared SQLAlchemy engine cleanly on app shutdown."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Lazily create and return the shared async session factory."""
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _session_factory


async def set_tenant_context(session: AsyncSession, tenant_id: uuid.UUID | str) -> None:
    """Switch to NOBYPASSRLS role and bind tenant_id for the current transaction."""
    normalized_tid = str(uuid.UUID(str(tenant_id)))
    await session.execute(text("SET LOCAL ROLE enclave_app"))
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": normalized_tid},
    )


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Provide an unscoped DB session for public routes (e.g., signup/login)."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_tenant_db(tenant_id: uuid.UUID | str) -> AsyncGenerator[AsyncSession, None]:
    """Provide a DB session strictly scoped to tenant_id via transaction-local RLS."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            await set_tenant_context(session, tenant_id)
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
