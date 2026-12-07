"""Admin endpoints for listing, inviting, promoting/demoting, and revoking employees."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import (
    AuthContext,
    create_invite_token,
    get_current_tenant_db,
    invalidate_user_policy_cache,
    require_admin,
)
from app.db.models import AuditLog, Layer, User
from app.schemas.users import (
    UserInviteRequest,
    UserInviteResponse,
    UserLayerUpdateRequest,
    UserResponse,
    UserStatusUpdateRequest,
)

router = APIRouter(prefix="/users", tags=["users"])


def _to_user_response(user: User, layer: Layer) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        status=user.status,
        layer_id=layer.id,
        layer_name=layer.name,
        layer_rank=layer.rank,
        created_at=user.created_at,
    )


async def _get_tenant_layer(
    db: AsyncSession, tenant_id: uuid.UUID, layer_id: uuid.UUID
) -> Layer:
    res = await db.execute(
        select(Layer).where(Layer.id == layer_id, Layer.tenant_id == tenant_id)
    )
    layer = res.scalar_one_or_none()
    if layer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Security layer not found in this organization.",
        )
    return layer


async def _get_tenant_user(
    db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> User:
    res = await db.execute(
        select(User).where(User.id == user_id, User.tenant_id == tenant_id)
    )
    user = res.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    return user


@router.get("", response_model=list[UserResponse])
async def list_users(
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> list[UserResponse]:
    """List all employees in the organization with their current clearance layer."""
    res = await db.execute(
        select(User, Layer)
        .join(Layer, User.layer_id == Layer.id)
        .where(User.tenant_id == auth.tenant_id)
        .order_by(User.created_at.asc())
    )
    return [_to_user_response(user, layer) for user, layer in res.all()]


@router.post("/invite", response_model=UserInviteResponse, status_code=status.HTTP_201_CREATED)
async def invite_user(
    body: UserInviteRequest,
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> UserInviteResponse:
    """Create an INVITED employee record and return a tokenized onboarding link."""
    email = body.email.lower()
    dup = await db.execute(
        select(User.id).where(User.tenant_id == auth.tenant_id, User.email == email)
    )
    if dup.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"User '{email}' already exists in this organization.",
        )

    layer = await _get_tenant_layer(db, auth.tenant_id, body.layer_id)
    user = User(
        tenant_id=auth.tenant_id,
        email=email,
        full_name=body.full_name.strip(),
        password_hash="",
        layer_id=layer.id,
        role=body.role,
        status="INVITED",
    )
    db.add(user)
    await db.flush()

    invite_token = create_invite_token(user_id=user.id, tenant_id=auth.tenant_id)
    invite_url = f"{settings.FRONTEND_URL.rstrip('/')}/accept-invite?token={invite_token}"

    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="USER_INVITE",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    return UserInviteResponse(
        user=_to_user_response(user, layer),
        invite_token=invite_token,
        invite_url=invite_url,
    )


@router.patch("/{user_id}/layer", response_model=UserResponse)
async def update_user_layer(
    user_id: uuid.UUID,
    body: UserLayerUpdateRequest,
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> UserResponse:
    """Promote or demote an employee to a different security layer immediately."""
    user = await _get_tenant_user(db, auth.tenant_id, user_id)
    layer = await _get_tenant_layer(db, auth.tenant_id, body.layer_id)

    user.layer_id = layer.id
    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="LAYER_CHANGE",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    invalidate_user_policy_cache(auth.tenant_id, user.id)
    return _to_user_response(user, layer)


@router.patch("/{user_id}/status", response_model=UserResponse)
async def update_user_status(
    user_id: uuid.UUID,
    body: UserStatusUpdateRequest,
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> UserResponse:
    """Revoke or reactivate an employee account immediately."""
    if user_id == auth.user_id and body.status == "REVOKED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot revoke your own active administrator account.",
        )

    user = await _get_tenant_user(db, auth.tenant_id, user_id)
    if user.role == "ORG_OWNER" and auth.role != "ORG_OWNER":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an Organization Owner can change another Owner's status.",
        )
    if user.status == "INVITED" and body.status == "ACTIVE":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invited users must accept their invite link to set a password first.",
        )

    user.status = body.status
    layer = await _get_tenant_layer(db, auth.tenant_id, user.layer_id)

    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="STATUS_CHANGE",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    invalidate_user_policy_cache(auth.tenant_id, user.id)
    return _to_user_response(user, layer)
