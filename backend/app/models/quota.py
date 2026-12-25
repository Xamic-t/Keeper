"""租户级 AI 配额配置与按日用量账本（v1.0.6 · 迁移 0031）。

两张表均按 user_id 开启 ENABLE + FORCE RLS：
  · tenant_quotas   —— 每个账号一行，定义套餐档位与日/月抽取、对话、ASR 上限
  · ai_usage_daily  —— 每个账号每日一行，仅存整型计数器，零原文/零隐私
"""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    Index,
    UniqueConstraint,
    func,
    text,
)
from sqlmodel import Field, SQLModel


class TenantQuota(SQLModel, table=True):
    """租户 AI 配额配置（一户一行）。"""

    __tablename__ = "tenant_quotas"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_tenant_quotas_user"),
        CheckConstraint(
            "plan_tier IN ('trial', 'standard', 'pro', 'unlimited')",
            name="ck_tenant_quotas_tier",
        ),
        CheckConstraint("daily_extract_limit >= 0", name="ck_tq_daily_extract"),
        CheckConstraint("monthly_extract_limit >= 0", name="ck_tq_monthly_extract"),
        CheckConstraint("daily_chat_limit >= 0", name="ck_tq_daily_chat"),
        CheckConstraint("monthly_chat_limit >= 0", name="ck_tq_monthly_chat"),
        CheckConstraint("daily_asr_limit >= 0", name="ck_tq_daily_asr"),
        CheckConstraint("monthly_asr_limit >= 0", name="ck_tq_monthly_asr"),
        CheckConstraint("monthly_asr_minutes_limit >= 0", name="ck_tq_monthly_asr_min"),
        CheckConstraint("daily_token_limit >= 0", name="ck_tq_daily_token"),
        CheckConstraint("monthly_token_limit >= 0", name="ck_tq_monthly_token"),
        CheckConstraint("daily_vision_limit >= 0", name="ck_tq_daily_vision"),
        CheckConstraint("monthly_asr_seconds_limit >= 0", name="ck_tq_monthly_asr_sec"),
        CheckConstraint("kb_max_bytes >= 0", name="ck_tq_kb_max_bytes"),
        CheckConstraint(
            "soft_warn_ratio > 0 AND soft_warn_ratio <= 1.0",
            name="ck_tq_soft_warn_ratio",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False, index=True)
    plan_tier: str = Field(
        default="standard", max_length=20, sa_column_kwargs={"server_default": "standard"}
    )
    daily_extract_limit: int = Field(default=100, sa_column_kwargs={"server_default": text("100")})
    monthly_extract_limit: int = Field(
        default=1500, sa_column_kwargs={"server_default": text("1500")}
    )
    daily_chat_limit: int = Field(default=150, sa_column_kwargs={"server_default": text("150")})
    monthly_chat_limit: int = Field(default=3000, sa_column_kwargs={"server_default": text("3000")})
    daily_asr_limit: int = Field(default=30, sa_column_kwargs={"server_default": text("30")})
    monthly_asr_limit: int = Field(default=500, sa_column_kwargs={"server_default": text("500")})
    monthly_asr_minutes_limit: int = Field(
        default=120, sa_column_kwargs={"server_default": text("120")}
    )
    # v1.2.0（迁移 0037）：实时计量、Token/视觉/语音/知识库配额与热熔断开关
    daily_token_limit: int = Field(
        default=500_000,
        sa_column=Column(BigInteger, nullable=False, server_default=text("500000")),
    )
    monthly_token_limit: int = Field(
        default=10_000_000,
        sa_column=Column(BigInteger, nullable=False, server_default=text("10000000")),
    )
    daily_vision_limit: int = Field(default=100, sa_column_kwargs={"server_default": text("100")})
    monthly_asr_seconds_limit: int = Field(
        default=7200, sa_column_kwargs={"server_default": text("7200")}
    )
    kb_max_bytes: int = Field(
        default=52_428_800,
        sa_column=Column(BigInteger, nullable=False, server_default=text("52428800")),
    )
    soft_warn_ratio: float = Field(
        default=0.8,
        sa_column=Column(Float, nullable=False, server_default=text("0.8")),
    )
    hard_stop_enabled: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default=text("true")),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )
    )


class AiUsageDaily(SQLModel, table=True):
    """租户按日 AI 用量账本（仅存计数，零隐私原文）。"""

    __tablename__ = "ai_usage_daily"
    __table_args__ = (
        UniqueConstraint("user_id", "usage_date", name="uq_ai_usage_daily_user_date"),
        Index("ix_ai_usage_daily_user_date", "user_id", "usage_date"),
        CheckConstraint("extract_count >= 0", name="ck_aud_extract_count"),
        CheckConstraint("chat_turns >= 0", name="ck_aud_chat_turns"),
        CheckConstraint("asr_count >= 0", name="ck_aud_asr_count"),
        CheckConstraint("asr_seconds >= 0", name="ck_aud_asr_seconds"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False, index=True)
    usage_date: date = Field(sa_column=Column(Date, nullable=False))
    extract_count: int = Field(default=0, sa_column_kwargs={"server_default": text("0")})
    chat_turns: int = Field(default=0, sa_column_kwargs={"server_default": text("0")})
    asr_count: int = Field(default=0, sa_column_kwargs={"server_default": text("0")})
    asr_seconds: int = Field(default=0, sa_column_kwargs={"server_default": text("0")})
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )
    )
