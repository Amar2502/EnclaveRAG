"""Endpoints for creating, renaming, reordering, and removing security layers."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    AuthContext,
    get_current_tenant_db,
    get_current_user,
    invalidate_tenant_policy_cache,
    require_admin,
)
from app.db.models import AuditLog, Document, Layer, User
from app.schemas.layers import (
    LayerCreateRequest,
    LayerReorderRequest,
    LayerResponse,
    LayerUpdateRequest,
)

router = APIRouter(prefix="/layers", tags=["layers"])


async def _rebalance_ranks(ordered_layers: list[Layer], db: AsyncSession) -> None:
    """Re-space layer ranks to 100, 200, 300... without UNIQUE(tenant_id, rank) collisions."""
    for idx, layer in enumerate(ordered_layers, start=1):
        layer.rank = -idx
    await db.flush()

    for idx, layer in enumerate(ordered_layers, start=1):
        layer.rank = idx * 100
    await db.flush()


@router.get("", response_model=list[LayerResponse])
async def list_layers(
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> list[LayerResponse]:
    """List security layers ordered from lowest to highest rank.

    Admins see all organization layers; regular members only see layers at or below
    their own rank (preventing existence leakage of higher layers).
    """
    stmt = select(Layer).where(Layer.tenant_id == auth.tenant_id)
    if auth.role not in {"ORG_OWNER", "ADMIN"}:
        stmt = stmt.where(Layer.rank <= auth.layer_rank)
    stmt = stmt.order_by(Layer.rank.asc())

    result = await db.execute(stmt)
    return [LayerResponse.model_validate(layer) for layer in result.scalars().all()]


@router.post("", response_model=LayerResponse, status_code=status.HTTP_201_CREATED)
async def create_layer(
    body: LayerCreateRequest,
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> LayerResponse:
    """Create a custom security layer at the top or immediately after an existing layer."""
    name = body.name.strip()
    dup = await db.execute(
        select(Layer.id).where(Layer.tenant_id == auth.tenant_id, Layer.name == name)
    )
    if dup.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Layer '{name}' already exists.",
        )

    existing_res = await db.execute(
        select(Layer).where(Layer.tenant_id == auth.tenant_id).order_by(Layer.rank.asc())
    )
    existing = list(existing_res.scalars().all())

    if body.insert_after_layer_id is None:
        new_rank = (existing[-1].rank + 100) if existing else 100
    else:
        after_idx = next(
            (i for i, lyr in enumerate(existing) if lyr.id == body.insert_after_layer_id),
            None,
        )
        if after_idx is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Target insert_after_layer_id not found.",
            )
        if after_idx == len(existing) - 1:
            new_rank = existing[-1].rank + 100
        else:
            gap = existing[after_idx + 1].rank - existing[after_idx].rank
            if gap < 2:
                await _rebalance_ranks(existing, db)
            new_rank = (existing[after_idx].rank + existing[after_idx + 1].rank) // 2

    layer = Layer(
        tenant_id=auth.tenant_id,
        name=name,
        rank=new_rank,
        description=body.description,
    )
    db.add(layer)
    await db.flush()

    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="LAYER_CREATE",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    invalidate_tenant_policy_cache(auth.tenant_id)
    return LayerResponse.model_validate(layer)


@router.patch("/reorder", response_model=list[LayerResponse])
async def reorder_layers(
    body: LayerReorderRequest,
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> list[LayerResponse]:
    """Reorder all layers in the organization from lowest (index 0) to highest."""
    existing_res = await db.execute(
        select(Layer).where(Layer.tenant_id == auth.tenant_id).order_by(Layer.rank.asc())
    )
    existing = list(existing_res.scalars().all())
    by_id = {layer.id: layer for layer in existing}

    if len(body.ordered_layer_ids) != len(existing) or set(body.ordered_layer_ids) != set(by_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ordered_layer_ids must contain each organization layer exactly once.",
        )

    reordered = [by_id[layer_id] for layer_id in body.ordered_layer_ids]
    await _rebalance_ranks(reordered, db)

    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="LAYER_REORDER",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    invalidate_tenant_policy_cache(auth.tenant_id)
    return [LayerResponse.model_validate(layer) for layer in reordered]


@router.patch("/{layer_id}", response_model=LayerResponse)
async def update_layer(
    layer_id: uuid.UUID,
    body: LayerUpdateRequest,
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> LayerResponse:
    """Rename a security layer or update its description."""
    res = await db.execute(
        select(Layer).where(Layer.id == layer_id, Layer.tenant_id == auth.tenant_id)
    )
    layer = res.scalar_one_or_none()
    if layer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Layer not found.")

    if body.name is not None:
        layer.name = body.name.strip()
    if body.description is not None:
        layer.description = body.description

    try:
        await db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A layer with that name already exists.",
        ) from exc

    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="LAYER_UPDATE",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    invalidate_tenant_policy_cache(auth.tenant_id)
    return LayerResponse.model_validate(layer)


@router.delete("/{layer_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_layer(
    layer_id: uuid.UUID,
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> Response:
    """Delete an empty security layer (blocked if users or documents still reference it)."""
    layers_res = await db.execute(
        select(Layer).where(Layer.tenant_id == auth.tenant_id)
    )
    all_layers = list(layers_res.scalars().all())
    target = next((layer for layer in all_layers if layer.id == layer_id), None)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Layer not found.")
    if len(all_layers) <= 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete the last remaining security layer.",
        )

    user_count = (
        await db.execute(
            select(func.count()).select_from(User).where(
                User.tenant_id == auth.tenant_id, User.layer_id == layer_id
            )
        )
    ).scalar_one()
    doc_count = (
        await db.execute(
            select(func.count()).select_from(Document).where(
                Document.tenant_id == auth.tenant_id, Document.layer_id == layer_id
            )
        )
    ).scalar_one()

    if user_count > 0 or doc_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot delete layer: {user_count} user(s) and {doc_count} document(s) "
                "are still assigned to it."
            ),
        )

    await db.delete(target)
    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="LAYER_DELETE",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    invalidate_tenant_policy_cache(auth.tenant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
