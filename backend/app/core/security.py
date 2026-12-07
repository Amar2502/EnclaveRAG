"""Authentication, password hashing, JWT tokens, and layer policy resolution."""

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import uuid

from cachetools import TTLCache
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Layer, User
from app.db.session import get_session_factory, get_tenant_db, set_tenant_context

_password_hasher = PasswordHash.recommended()
_bearer_scheme = HTTPBearer(auto_error=False)
_policy_cache: TTLCache[tuple[uuid.UUID, uuid.UUID], "AuthContext"] = TTLCache(
    maxsize=2048,
    ttl=settings.CACHE_TTL_SECONDS,
)


@dataclass(frozen=True)
class AuthContext:
    """Verified user identity and dynamically resolved clearance layers."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    role: str
    layer_id: uuid.UUID
    layer_rank: int
    allowed_layer_ids: tuple[uuid.UUID, ...]


def _unauthorized(detail: str = "Invalid or expired authentication credentials.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    return _password_hasher.verify(plain_password, password_hash)


def _create_token(
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    token_type: str,
    expires_delta: timedelta,
) -> str:
    """Create a signed JWT bound to user_id, tenant_id, and explicit token type."""
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "tid": str(tenant_id),
        "typ": token_type,
        "iat": now,
        "exp": now + expires_delta,
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def _decode_token(token: str, expected_type: str) -> tuple[uuid.UUID, uuid.UUID]:
    """Decode a JWT and verify its signature, expiry, and expected token type."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["sub", "tid", "typ", "exp"]},
        )
        if payload.get("typ") != expected_type:
            raise _unauthorized("Invalid token type.")
        return uuid.UUID(payload["sub"]), uuid.UUID(payload["tid"])
    except HTTPException:
        raise
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise _unauthorized() from exc


def create_access_token(user_id: uuid.UUID, tenant_id: uuid.UUID) -> str:
    """Create a signed workday-scoped access JWT carrying only user_id and tenant_id."""
    return _create_token(
        user_id,
        tenant_id,
        token_type="access",
        expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
    )


def decode_access_token(token: str) -> tuple[uuid.UUID, uuid.UUID]:
    """Decode and validate an access JWT, returning (user_id, tenant_id)."""
    return _decode_token(token, expected_type="access")


def create_invite_token(user_id: uuid.UUID, tenant_id: uuid.UUID) -> str:
    """Create a signed 7-day onboarding invite JWT (cannot be used as a Bearer access token)."""
    return _create_token(
        user_id,
        tenant_id,
        token_type="invite",
        expires_delta=timedelta(hours=settings.INVITE_TOKEN_EXPIRE_HOURS),
    )


def decode_invite_token(token: str) -> tuple[uuid.UUID, uuid.UUID]:
    """Decode and validate an onboarding invite JWT, returning (user_id, tenant_id)."""
    return _decode_token(token, expected_type="invite")


def invalidate_user_policy_cache(tenant_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Evict a single user's cached layer permissions immediately."""
    _policy_cache.pop((tenant_id, user_id), None)


def invalidate_tenant_policy_cache(tenant_id: uuid.UUID) -> None:
    """Evict cached layer permissions for every user in a tenant."""
    keys_to_drop = [key for key in list(_policy_cache.keys()) if key[0] == tenant_id]
    for key in keys_to_drop:
        _policy_cache.pop(key, None)


async def _load_auth_context(user_id: uuid.UUID, tenant_id: uuid.UUID) -> AuthContext:
    """Load user status and allowed layers from Postgres under RLS."""
    factory = get_session_factory()
    async with factory() as session:
        await set_tenant_context(session, tenant_id)

        user_result = await session.execute(
            select(User).where(User.id == user_id, User.tenant_id == tenant_id)
        )
        user = user_result.scalar_one_or_none()
        if user is None or user.status != "ACTIVE":
            raise _unauthorized("User account is inactive or revoked.")

        layers_result = await session.execute(
            select(Layer).where(Layer.tenant_id == tenant_id).order_by(Layer.rank.asc())
        )
        layers = layers_result.scalars().all()

        user_layer = next((layer for layer in layers if layer.id == user.layer_id), None)
        if user_layer is None:
            raise _unauthorized("Assigned security layer not found.")

        allowed_layer_ids = tuple(
            layer.id for layer in layers if layer.rank <= user_layer.rank
        )
        return AuthContext(
            user_id=user.id,
            tenant_id=user.tenant_id,
            email=user.email,
            role=user.role,
            layer_id=user_layer.id,
            layer_rank=user_layer.rank,
            allowed_layer_ids=allowed_layer_ids,
        )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> AuthContext:
    """Authenticate Bearer JWT and return resolved AuthContext."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("Missing Bearer token.")

    user_id, tenant_id = decode_access_token(credentials.credentials)
    cache_key = (tenant_id, user_id)

    cached = _policy_cache.get(cache_key)
    if cached is not None:
        return cached

    auth = await _load_auth_context(user_id, tenant_id)
    _policy_cache[cache_key] = auth
    return auth


async def get_current_tenant_db(
    auth: AuthContext = Depends(get_current_user),
) -> AsyncGenerator[AsyncSession, None]:
    """Provide an AsyncSession locked to the authenticated user's tenant via RLS."""
    async for session in get_tenant_db(auth.tenant_id):
        yield session


async def require_admin(auth: AuthContext = Depends(get_current_user)) -> AuthContext:
    """Ensure the authenticated user has ORG_OWNER or ADMIN privileges."""
    if auth.role not in {"ORG_OWNER", "ADMIN"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required.",
        )
    return auth
