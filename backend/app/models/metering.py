"""实时计量与租户配额表定义（v1.2.0 · 迁移 0037）。

- `TenantQuota` 复用 `app.models.quota.TenantQuota`（已在 0031 建表并在 0037 扩展 v1.2.0 计量列，
  避免同一张 `tenant_quotas` 在 SQLModel.metadata 中重复注册）并在此统一导出。
- `UsageLedger` 为逐笔原子计量明细账本，开启 ENABLE + FORCE RLS。
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Numeric,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.quota import TenantQuota


class UsageLedger(SQLModel, table=True):
    """实时原子用量计量流水（仅存数值、模型名与脱敏元信息，零客户隐私原文）。"""

    __tablename__ = "usage_ledger"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_usage_ledger_amount"),
        CheckConstraint("cache_read_tokens >= 0", name="ck_usage_ledger_cache_tokens"),
        CheckConstraint("cost_yuan >= 0", name="ck_usage_ledger_cost"),
        Index("ix_usage_ledger_user_metric_created", "user_id", "metric_type", "created_at"),
        Index("ix_usage_ledger_created", "created_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False)
    metric_type: str = Field(max_length=40, nullable=False)
    amount: int = Field(sa_column=Column(BigInteger, nullable=False))
    cache_read_tokens: int = Field(
        default=0,
        sa_column=Column(BigInteger, nullable=False, server_default=text("0")),
    )
    cost_yuan: Decimal = Field(
        default=Decimal("0"),
        sa_column=Column(Numeric(12, 6), nullable=False, server_default=text("0")),
    )
    model_name: str | None = Field(default=None, max_length=80)
    meta: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )


__all__ = ["TenantQuota", "UsageLedger"]
