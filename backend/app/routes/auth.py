"""Organization onboarding, login, invite acceptance, and session endpoints."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    AuthContext,
    create_access_token,
    decode_invite_token,
    get_current_user,
    hash_password,
    invalidate_user_policy_cache,
    verify_password,
)
from app.db.models import AuditLog, Layer, Tenant, User
from app.db.session import get_db, set_tenant_context
from app.schemas.auth import (
    AcceptInviteRequest,
    AuthResponse,
    LoginRequest,
    MeResponse,
    OrgSignupRequest,
    TenantSummary,
    UserSummary,
)
from app.schemas.layers import LayerResponse

router = APIRouter(tags=["auth"])

_DEFAULT_LAYERS: tuple[tuple[str, int, str], ...] = (
    ("L1 - Public", 100, "Company-wide announcements and general documentation"),
    ("L2 - Internal", 200, "Department specs, workflows, and team knowledge"),
    ("L3 - Management", 300, "HR, budgeting, and leadership planning"),
    ("L4 - Executive", 400, "Board, M&A, and C-suite confidential documents"),
)


async def _build_auth_response(
    db: AsyncSession,
    tenant: Tenant,
    user: User,
) -> AuthResponse:
    """Assemble AuthResponse with JWT and layers visible to the authenticated user."""
    layers_result = await db.execute(
        select(Layer).where(Layer.tenant_id == tenant.id).order_by(Layer.rank.asc())
    )
    all_layers = list(layers_result.scalars().all())
    user_layer = next((layer for layer in all_layers if layer.id == user.layer_id), None)
    if user_layer is None:
        raise HTTPException(status_code=500, detail="User security layer missing.")

    if user.role in {"ORG_OWNER", "ADMIN"}:
        visible_layers = all_layers
    else:
        visible_layers = [layer for layer in all_layers if layer.rank <= user_layer.rank]

    token = create_access_token(user_id=user.id, tenant_id=tenant.id)
    return AuthResponse(
        access_token=token,
        tenant=TenantSummary.model_validate(tenant),
        user=UserSummary.model_validate(user),
        layers=[LayerResponse.model_validate(layer) for layer in visible_layers],
    )


@router.post("/orgs/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def org_signup(
    body: OrgSignupRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Create a new enterprise workspace, seed default layers, and enroll the Org Owner."""
    slug = body.org_slug.strip().lower()
    existing = await db.execute(select(Tenant.id).where(Tenant.slug == slug))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Workspace slug '{slug}' is already taken.",
        )

    tenant = Tenant(
        name=body.org_name.strip(),
        slug=slug,
        domain=body.domain.strip().lower(),
        domain_verified=False,
    )
    db.add(tenant)
    await db.flush()

    # Activate RLS context for this new tenant before inserting tenant-scoped rows.
    await set_tenant_context(db, tenant.id)

    seeded_layers: list[Layer] = []
    for name, rank, desc in _DEFAULT_LAYERS:
        layer = Layer(tenant_id=tenant.id, name=name, rank=rank, description=desc)
        db.add(layer)
        seeded_layers.append(layer)
    await db.flush()

    top_layer = seeded_layers[-1]
    owner = User(
        tenant_id=tenant.id,
        email=body.owner_email.lower(),
        full_name=body.owner_name.strip(),
        password_hash=hash_password(body.password),
        layer_id=top_layer.id,
        role="ORG_OWNER",
        status="ACTIVE",
    )
    db.add(owner)
    await db.flush()

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            user_id=owner.id,
            user_layer_id=top_layer.id,
            action="SIGNUP",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    return await _build_auth_response(db, tenant, owner)


@router.post("/auth/login", response_model=AuthResponse)
async def login(
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Authenticate an active organization member and issue a workday access JWT."""
    slug = body.org_slug.strip().lower()
    tenant_res = await db.execute(select(Tenant).where(Tenant.slug == slug))
    tenant = tenant_res.scalar_one_or_none()
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid organization, email, or password.",
        )

    await set_tenant_context(db, tenant.id)

    user_res = await db.execute(
        select(User).where(User.tenant_id == tenant.id, User.email == body.email.lower())
    )
    user = user_res.scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid organization, email, or password.",
        )

    if user.status == "INVITED":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invite has not been accepted yet. Open your invite link to set a password.",
        )
    if user.status != "ACTIVE":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account access has been revoked.",
        )
    if not user.password_hash or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid organization, email, or password.",
        )

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            user_id=user.id,
            user_layer_id=user.layer_id,
            action="LOGIN",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    return await _build_auth_response(db, tenant, user)


@router.post("/auth/accept-invite", response_model=AuthResponse)
async def accept_invite(
    body: AcceptInviteRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Activate an invited employee account with their chosen name and password."""
    user_id, tenant_id = decode_invite_token(body.invite_token)

    tenant_res = await db.execute(select(Tenant).where(Tenant.id == tenant_id))
    tenant = tenant_res.scalar_one_or_none()
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found.")

    await set_tenant_context(db, tenant.id)

    user_res = await db.execute(
        select(User).where(User.id == user_id, User.tenant_id == tenant.id)
    )
    user = user_res.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invite not found.")
    if user.status == "REVOKED":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This invitation has been revoked.",
        )
    if user.status == "ACTIVE":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Invitation has already been accepted. Please log in.",
        )

    user.full_name = body.full_name.strip()
    user.password_hash = hash_password(body.password)
    user.status = "ACTIVE"
    invalidate_user_policy_cache(tenant.id, user.id)

    db.add(
        AuditLog(
            tenant_id=tenant.id,
            user_id=user.id,
            user_layer_id=user.layer_id,
            action="ACCEPT_INVITE",
            retrieved_doc_ids=[],
        )
    )
    await db.flush()
    return await _build_auth_response(db, tenant, user)


@router.get("/auth/me", response_model=MeResponse)
async def read_me(auth: AuthContext = Depends(get_current_user)) -> MeResponse:
    """Return the authenticated user's resolved layer rank and allowed layer IDs."""
    return MeResponse(
        user_id=auth.user_id,
        tenant_id=auth.tenant_id,
        email=auth.email,
        role=auth.role,
        layer_id=auth.layer_id,
        layer_rank=auth.layer_rank,
        allowed_layer_ids=list(auth.allowed_layer_ids),
    )
