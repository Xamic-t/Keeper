"""ledger：往来账。

对应文档：docs/06-数据库设计.md 5.9
金额永远正数，方向由 direction 表达。
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Index,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlmodel import Field, SQLModel


class Ledger(SQLModel, table=True):
    """一笔钱的进出。"""

    __tablename__ = "ledger"
    __table_args__ = (
        CheckConstraint("direction IN ('in', 'out')", name="ck_ledger_direction"),
        CheckConstraint(
            "kind IN ('tip', 'order', 'gift', 'payment', 'refund')",
            name="ck_ledger_kind",
        ),
        CheckConstraint("amount > 0", name="ck_ledger_amount_positive"),
        CheckConstraint("due_date IS NULL OR due_date >= occurred_at", name="ck_ledger_due_date"),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'rejected', 'revoked')",
            name="ck_ledger_status",
        ),
        Index("ix_ledger_person_time", "person_id", "occurred_at"),
        Index("ix_ledger_user_time", "user_id", "occurred_at"),
        Index("ix_ledger_user_status", "user_id", "status"),
        Index(
            "ix_ledger_extraction_log_id",
            "extraction_log_id",
            postgresql_where=text("extraction_log_id IS NOT NULL"),
        ),
        Index(
            "ix_ledger_due",
            "user_id",
            "due_date",
            postgresql_where=text("due_date IS NOT NULL AND settled_at IS NULL"),
        ),
        Index(
            "ix_ledger_deleted_at",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_ledger_is_sample",
            "is_sample",
            postgresql_where=text("is_sample = true"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    direction: str = Field(max_length=10, nullable=False)
    kind: str = Field(max_length=20, nullable=False)
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    currency: str = Field(
        default="CNY", sa_column=Column(String(3), nullable=False, server_default="CNY")
    )
    occurred_at: date = Field(sa_column=Column(Date, nullable=False))
    due_date: date | None = Field(default=None, sa_column=Column(Date))
    settled_at: date | None = Field(default=None, sa_column=Column(Date))
    note: str | None = Field(default=None, sa_column=Column(Text))
    source_type: str | None = Field(default=None, max_length=20)
    source_id: int | None = Field(default=None)
    # D-16（P0 红线）：抽取只写 pending，人确认后才参与结款提醒 / 时间线 / 统计。
    # 手工录入（source_type='manual'）直接 confirmed。存量行由迁移填 confirmed。
    status: str = Field(
        default="confirmed",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "confirmed"},
    )
    # v1.1.0（迁移 0033）：关联抽取批次，支持一键整批撤销
    extraction_log_id: int | None = Field(
        default=None, foreign_key="extraction_logs.id", ondelete="SET NULL"
    )
    confirmed_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    # v1.1.7（迁移 0036）：30 天回收站软删除与严格隔离示例工作区标记
    deleted_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    is_sample: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
