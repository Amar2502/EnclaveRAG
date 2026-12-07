"""Schemas for employee invitations, layer assignments, and revocation."""

from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, EmailStr, Field


class UserInviteRequest(BaseModel):
    email: EmailStr
    full_name: str = Field(default="", max_length=255)
    layer_id: uuid.UUID
    role: Literal["ADMIN", "MEMBER"] = "MEMBER"


class UserLayerUpdateRequest(BaseModel):
    layer_id: uuid.UUID


class UserStatusUpdateRequest(BaseModel):
    status: Literal["ACTIVE", "REVOKED"]


class UserResponse(BaseModel):
    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: str
    status: str
    layer_id: uuid.UUID
    layer_name: str
    layer_rank: int
    created_at: datetime


class UserInviteResponse(BaseModel):
    user: UserResponse
    invite_token: str
    invite_url: str
