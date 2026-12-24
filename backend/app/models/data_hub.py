"""数据中台与只读排障授权表（v1.1.0 · 迁移 0034，均启用 ENABLE + FORCE RLS）。

对应文档：docs/技术架构/数据库设计.md v1.9 §16.2
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class TelemetryDailyRollup(SQLModel, table=True):
    """零隐私遥测日度预聚合（逐租户 scoped_session 写入与聚合，零 RLS 旁路）。"""

    __tablename__ = "telemetry_daily_rollups"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "rollup_date",
            "channel",
            "prompt_version",
            "model",
            name="uq_telemetry_rollups_key",
        ),
        CheckConstraint(
            "channel IN ('harness', 'native', 'extract', 'rag', 'recommend')",
            name="ck_telemetry_rollups_channel",
        ),
        CheckConstraint(
            "run_count >= 0 AND ok_count >= 0 AND degraded_count >= 0 AND failed_count >= 0 "
            "AND accepted_count >= 0 AND edited_count >= 0 AND rejected_count >= 0 "
            "AND revoked_count >= 0",
            name="ck_telemetry_rollups_counts_nonneg",
        ),
        Index("ix_telemetry_rollups_user_date", "user_id", text("rollup_date DESC")),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    rollup_date: date = Field(sa_column=Column(Date, nullable=False))
    channel: str = Field(sa_column=Column(String(24), nullable=False))
    prompt_version: str = Field(
        default="",
        sa_column=Column(String(32), nullable=False, server_default=text("''")),
    )
    model: str = Field(
        default="",
        sa_column=Column(String(64), nullable=False, server_default=text("''")),
    )
    run_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    ok_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    degraded_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    failed_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    accepted_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    edited_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    rejected_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    revoked_count: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    total_tokens: int | None = Field(
        default=None, sa_column=Column(BigInteger, nullable=True)
    )
    cache_read_tokens: int | None = Field(
        default=None, sa_column=Column(BigInteger, nullable=True)
    )
    avg_latency_ms: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    p95_latency_ms: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    extra_metrics: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )
    )


class SupportAccessGrant(SQLModel, table=True):
    """用户主动授权的 24h 临时只读排障记录（可随时撤销，留痕透明）。"""

    __tablename__ = "support_access_grants"
    __table_args__ = (
        CheckConstraint("scope IN ('diagnostics_readonly')", name="ck_support_grants_scope"),
        CheckConstraint(
            "expires_at > created_at", name="ck_support_grants_expires_after_created"
        ),
        Index("ix_support_grants_user_active", "user_id", text("expires_at DESC")),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    scope: str = Field(
        default="diagnostics_readonly",
        sa_column=Column(
            String(40), nullable=False, server_default=text("'diagnostics_readonly'")
        ),
    )
    note: str | None = Field(default=None, sa_column=Column(String(160), nullable=True))
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    revoked_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_inspected_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_inspected_by: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
