"""SQLAlchemy ORM models for Users, Activation Codes, Services, Permission Grants, Notes, and Registration Invites."""
from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import relationship

from .database import Base


def utc_now():
    return datetime.now(timezone.utc)


class NotificationLog(Base):
    __tablename__ = "notification_logs"
    __table_args__ = (Index("ix_notification_logs_dedup_created", "dedup_key", "created_at"),)

    id = Column(Integer, primary_key=True)
    source = Column(String(128), nullable=False)
    level = Column(String(16), nullable=False)
    title = Column(Text, nullable=False)
    body = Column(Text, nullable=False)
    dedup_key = Column(String(256), nullable=True)
    channels_requested = Column(Text, nullable=False)
    delivery_results = Column(Text, nullable=False)
    status = Column(String(16), nullable=False)
    created_at = Column(DateTime, default=utc_now, nullable=False)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="user")  # 'admin' or 'user'
    # Circle classification tag: '初中', '高中', '大学', '家人', '验证码', '管理员'
    user_tag = Column(String(32), nullable=False, default="普通")
    created_at = Column(DateTime, default=utc_now, nullable=False)

    # AI Rate Limiting & Quotas
    ai_daily_limit = Column(Integer, nullable=False, default=50)  # -1 means unlimited
    ai_used_today = Column(Integer, nullable=False, default=0)
    ai_rpm_limit = Column(Integer, nullable=False, default=10)
    ai_last_reset = Column(DateTime, default=utc_now, nullable=False)

    permissions = relationship(
        "PermissionGrant", back_populates="user", cascade="all, delete-orphan"
    )


class RegistrationInvite(Base):
    __tablename__ = "registration_invites"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(32), unique=True, nullable=False, index=True)
    user_tag = Column(String(32), nullable=False, default="验证码")
    grant_tier = Column(String(32), nullable=False, default="<=9+")
    is_used = Column(Boolean, nullable=False, default=False)
    used_by = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)
    expires_at = Column(DateTime, nullable=False)


class ActivationCode(Base):
    __tablename__ = "activation_codes"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(64), unique=True, nullable=False, index=True)
    description = Column(String(200), nullable=True, default="")
    grant_tier = Column(String(64), nullable=True)
    grant_service_slug = Column(String(64), nullable=True)
    max_uses = Column(Integer, nullable=False, default=1)
    used_count = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)


class Service(Base):
    __tablename__ = "services"

    id = Column(Integer, primary_key=True, index=True)
    slug = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=False, default="")
    icon = Column(String(64), nullable=False, default="⚡")
    tier = Column(String(10), nullable=False, index=True, default="6+")
    target_url = Column(String(500), nullable=False)
    open_in_new_tab = Column(Boolean, nullable=False, default=True)
    sort_order = Column(Integer, nullable=False, default=0)
    status = Column(String(20), nullable=False, default="active")
    is_enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)


class PermissionGrant(Base):
    __tablename__ = "user_permissions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    session_token = Column(String(64), nullable=True, index=True)
    unlocked_tier = Column(String(10), nullable=True)
    unlocked_service_slug = Column(String(64), nullable=True)
    source_code = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)

    user = relationship("User", back_populates="permissions")


class Note(Base):
    __tablename__ = "node_notes"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(120), nullable=False)
    content = Column(Text, nullable=False, default="")
    category = Column(String(20), nullable=False, default="memo", index=True)
    priority = Column(String(20), nullable=False, default="normal")
    is_pinned = Column(Boolean, nullable=False, default=False)
    author = Column(String(50), nullable=False, default="节点管理员")
    created_at = Column(DateTime, default=utc_now, nullable=False)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)


class TunnelRoute(Base):
    """SQLite route ledger for Cloudflare Tunnel ingress and Access status."""

    __tablename__ = "tunnel_routes"

    id = Column(Integer, primary_key=True, index=True)
    hostname = Column(String(160), unique=True, nullable=False, index=True)
    service_url = Column(String(240), nullable=False)
    cf_access = Column(Boolean, nullable=False, default=True)
    wake_unit = Column(String(64), nullable=True, default="")
    category = Column(String(24), nullable=False, default="web")  # 'web' | 'proxy'
    note = Column(String(200), nullable=False, default="")
    source = Column(String(24), nullable=False, default="local")  # 'local' | 'cloudflare'
    created_at = Column(DateTime, default=utc_now, nullable=False)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)


class TunnelSetting(Base):
    """Key-value JSON settings store for Cloudflare API & Sydney sing-box proxy."""

    __tablename__ = "tunnel_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)


class ScheduledTask(Base):
    """Persisted scheduled tasks executed by APScheduler with WeChat-first / Bark-fallback delivery."""

    __tablename__ = "scheduled_tasks"

    id = Column(Integer, primary_key=True, index=True)
    trigger_type = Column(String(16), nullable=False)  # 'once' | 'cron'
    run_at = Column(String(64), nullable=False)
    timezone = Column(String(64), nullable=False, default="Australia/Sydney")
    room_id = Column(String(128), nullable=True, default="")
    room_name = Column(String(200), nullable=True, default="")
    task_type = Column(String(24), nullable=False, default="text")  # 'text' | 'ai_prompt'
    content = Column(Text, nullable=False)
    format_spec = Column(Text, nullable=True, default="")
    sources = Column(Text, nullable=True, default="")
    fallback_bark = Column(Boolean, nullable=False, default=True)
    status = Column(String(32), nullable=False, default="PENDING", index=True)
    created_at = Column(DateTime, default=utc_now, nullable=False)


class WxBotConfigMeta(Base):
    """Singleton metadata row storing global wxbot chat-config version and defaults."""

    __tablename__ = "wxbot_config_meta"

    id = Column(Integer, primary_key=True)
    version = Column(Integer, nullable=False, default=1)
    defaults_json = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)


class WxBotChatConfig(Base):
    """Per-chat override settings for Windows wxbot (Source of Truth on Pi)."""

    __tablename__ = "wxbot_chat_configs"

    room_id = Column(String(128), primary_key=True, index=True)
    display_name = Column(String(120), nullable=False, default="")
    chat_type = Column(String(16), nullable=False, default="")  # 'group' | 'private' | ''
    overrides_json = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)
