"""Admin audit log viewer endpoint."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import AuthContext, get_current_tenant_db, require_admin
from app.db.models import AuditLog
from app.schemas.chat import AuditLogResponse

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("", response_model=list[AuditLogResponse])
async def list_audit_logs(
    probing_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(require_admin),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> list[AuditLogResponse]:
    """Return recent security and query audit logs for the organization."""
    stmt = select(AuditLog).where(AuditLog.tenant_id == auth.tenant_id)
    if probing_only:
        stmt = stmt.where(AuditLog.probing_alert.is_(True))
    stmt = stmt.order_by(AuditLog.created_at.desc()).limit(limit)

    res = await db.execute(stmt)
    return [AuditLogResponse.model_validate(row) for row in res.scalars().all()]
