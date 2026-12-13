"""Batch M5 模型：PC 本地只读同步助手配对设备 `sync_devices`。

对应文档：docs/06 §5.21、docs/67 §6.2、specs/14-pc-sync.md
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class SyncDevice(SQLModel, table=True):
    """PC 同步设备配对与最小权限令牌记录（仅存 SHA-256 哈希与前缀，不存明文令牌）。"""

    __tablename__ = "sync_devices"
    __table_args__ = (
        CheckConstraint("sync_scope IN ('core_only', 'all')", name="ck_sync_devices_scope"),
        Index("ix_sync_devices_user_active", "user_id", "revoked_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    name: str = Field(max_length=60, nullable=False)
    token_prefix: str = Field(max_length=16, nullable=False)
    token_hash: str = Field(
        sa_column=Column(String(64), nullable=False, unique=True),
    )
    sync_scope: str = Field(
        default="core_only",
        sa_column=Column(String(20), nullable=False, server_default=text("'core_only'")),
    )
    auto_discover_new: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    last_sync_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    last_stats: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )
    revoked_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=text("now()")),
    )
