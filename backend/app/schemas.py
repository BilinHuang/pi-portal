"""Pydantic schemas for API request validation and response serialization."""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


NotifyLevel = Literal["info", "warning", "critical"]


class NotifyRequest(BaseModel):
    source: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1)
    body: str = Field(min_length=1)
    level: NotifyLevel = "info"
    channels: Optional[List[str]] = None
    dedup_key: Optional[str] = Field(default=None, min_length=1, max_length=256)
    cooldown_sec: int = Field(default=0, ge=0)
    bark_level: Optional[Literal["passive", "active", "timeSensitive", "critical"]] = None
    bark_id: Optional[str] = None
    bark_sound: Optional[str] = None
    bark_group: Optional[str] = None
    bark_url: Optional[str] = None
    bark_is_archive: Optional[bool] = None
    bark_call: Optional[bool] = None


class ChannelResult(BaseModel):
    status: Literal["sent", "failed", "skipped", "suppressed"]
    attempts: int = 0
    reason: Optional[str] = None


class NotifyResponse(BaseModel):
    log_id: int
    status: Literal["sent", "partial", "failed", "suppressed"]
    delivery_results: Dict[str, ChannelResult]
    error: Optional[str] = None


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=50)
    password: str = Field(..., min_length=1, max_length=128)


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=50)
    password: str = Field(..., min_length=4, max_length=128)
    q1_key: Optional[str] = Field(default=None, max_length=50)
    q1_answer: Optional[str] = Field(default=None, max_length=100)
    q2_key: Optional[str] = Field(default=None, max_length=50)
    q2_answer: Optional[str] = Field(default=None, max_length=100)
    invite_code: Optional[str] = Field(default=None, max_length=64)


class ActivateCodeRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=64)


class ActivateCodeResponse(BaseModel):
    success: bool
    message: str
    unlocked_tiers: List[str]
    unlocked_services: List[str]
    remaining_uses: Optional[int] = None
    guest_token: Optional[str] = None


class AuthStatusResponse(BaseModel):
    is_authenticated: bool
    is_guest_activated: bool
    username: Optional[str] = None
    role: str = "guest"
    user_tag: Optional[str] = None
    unlocked_tiers: List[str]
    unlocked_services: List[str]
    client_ip: str
    ai_daily_limit: Optional[int] = 50
    ai_used_today: Optional[int] = 0
    ai_rpm_limit: Optional[int] = 10
    session_token: Optional[str] = None
    guest_token: Optional[str] = None


class ServiceCardSchema(BaseModel):
    id: int
    slug: str
    name: str
    description: str
    icon: str
    sf_symbol: Optional[str] = None
    status: str
    status_label: str
    status_badge_class: str
    is_available: bool
    launch_url: str
    target_url: str
    open_in_new_tab: bool


class TierGroupSchema(BaseModel):
    group_id: str
    label: str
    subtitle: str
    services: List[ServiceCardSchema]


class DashboardServicesResponse(BaseModel):
    groups: List[TierGroupSchema]
    total_visible_services: int


# Admin Schemas
class CreateActivationCodeRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=64)
    description: str = Field(default="", max_length=200)
    grant_tier: Optional[str] = Field(default=None, max_length=64)
    grant_service_slug: Optional[str] = Field(default=None, max_length=64)
    max_uses: int = Field(default=1, ge=-1)


class ActivationCodeItemSchema(BaseModel):
    id: int
    code: str
    description: str
    grant_tier: Optional[str]
    grant_service_slug: Optional[str]
    max_uses: int
    used_count: int
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


class CreateServiceRequest(BaseModel):
    slug: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=300)
    icon: str = Field(default="⚡", max_length=64)
    tier: str = Field(..., pattern=r"^(6\+|9\+|12\+|15\+|18\+)$")
    target_url: str = Field(..., min_length=1, max_length=500)
    status: str = Field(default="active", pattern=r"^(active|standby|disabled|offline|wip)$")
    open_in_new_tab: bool = True
    sort_order: int = 1


class UpdateServiceStatusRequest(BaseModel):
    status: str = Field(..., pattern=r"^(active|standby|disabled|offline|wip)$")


class UpdateServicePlacementRequest(BaseModel):
    tier: Optional[str] = Field(default=None, pattern=r"^(6\+|9\+|12\+|15\+|18\+)$")
    sort_order: Optional[int] = Field(default=None, ge=0, le=999)
    direction: Optional[str] = Field(default=None, pattern=r"^(up|down)$")


class UpdateServiceRequest(BaseModel):
    slug: Optional[str] = Field(default=None, min_length=2, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=300)
    icon: Optional[str] = Field(default=None, max_length=64)
    tier: Optional[str] = Field(default=None, pattern=r"^(6\+|9\+|12\+|15\+|18\+)$")
    target_url: Optional[str] = Field(default=None, min_length=1, max_length=500)
    status: Optional[str] = Field(default=None, pattern=r"^(active|standby|disabled|offline|wip)$")
    open_in_new_tab: Optional[bool] = None
    sort_order: Optional[int] = Field(default=None, ge=0, le=999)


class UpdateActivationCodeRequest(BaseModel):
    code: Optional[str] = Field(default=None, min_length=2, max_length=64)
    description: Optional[str] = Field(default=None, max_length=200)
    grant_tier: Optional[str] = Field(default=None, max_length=64)
    grant_service_slug: Optional[str] = Field(default=None, max_length=64)
    max_uses: Optional[int] = Field(default=None, ge=-1)
    is_active: Optional[bool] = None


# Admin User & AI Quota Schemas
class AdminUserItemSchema(BaseModel):
    id: int
    username: str
    role: str
    user_tag: str = "普通"
    created_at: datetime
    unlocked_tiers: List[str]
    unlocked_services: List[str]
    ai_daily_limit: int
    ai_used_today: int
    ai_rpm_limit: int


class AdminCreateUserRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=50)
    password: str = Field(..., min_length=1, max_length=128)
    role: str = Field(default="user", pattern=r"^(admin|user)$")
    user_tag: str = Field(default="手动创建", max_length=32)
    ai_daily_limit: int = Field(default=50, ge=-1)
    ai_rpm_limit: int = Field(default=10, ge=1)


class AdminUpdateUserRequest(BaseModel):
    username: Optional[str] = Field(default=None, min_length=1, max_length=50)
    password: Optional[str] = Field(default=None, min_length=1, max_length=128)
    role: Optional[str] = Field(default=None, pattern=r"^(admin|user)$")
    user_tag: Optional[str] = Field(default=None, max_length=32)
    ai_daily_limit: Optional[int] = Field(default=None, ge=-1)
    ai_used_today: Optional[int] = Field(default=None, ge=0)
    ai_rpm_limit: Optional[int] = Field(default=None, ge=1)


class AdminResetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=1, max_length=128)


class AdminUpdateAiQuotaRequest(BaseModel):
    ai_daily_limit: int = Field(..., ge=-1)
    ai_rpm_limit: int = Field(default=10, ge=1)
    user_tag: Optional[str] = Field(default=None, max_length=32)


class RegistrationInviteItemSchema(BaseModel):
    id: int
    code: str
    user_tag: str
    grant_tier: str
    is_used: bool
    used_by: Optional[str]
    created_at: datetime
    expires_at: datetime
    is_expired: bool
