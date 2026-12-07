"""Schemas for organization onboarding, login, invite acceptance, and session info."""

import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.schemas.layers import LayerResponse


class OrgSignupRequest(BaseModel):
    org_name: str = Field(min_length=2, max_length=255)
    org_slug: str = Field(min_length=2, max_length=100, pattern=r"^[a-z0-9-]+$")
    domain: str = Field(min_length=3, max_length=255)
    owner_email: EmailStr
    owner_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    org_slug: str = Field(min_length=2, max_length=100, pattern=r"^[a-z0-9-]+$")
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AcceptInviteRequest(BaseModel):
    invite_token: str = Field(min_length=10)
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=8, max_length=128)


class TenantSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    domain: str
    plan_tier: str


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: str
    status: str
    layer_id: uuid.UUID


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    tenant: TenantSummary
    user: UserSummary
    layers: list[LayerResponse]


class MeResponse(BaseModel):
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: EmailStr
    role: str
    layer_id: uuid.UUID
    layer_rank: int
    allowed_layer_ids: list[uuid.UUID]
