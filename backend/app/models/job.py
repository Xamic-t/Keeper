"""background_jobs：PostgreSQL SKIP LOCKED 持久化后台任务队列（迁移 0029）。

对应文档：docs/技术架构/数据库设计.md 5.22、specs/03-ingest.md
payload 只存 ID 与布尔开关，严禁写入原文、姓名或密钥。
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class BackgroundJob(SQLModel, table=True):
    """持久化后台异步任务（抽取 / 多图串联 / 综述刷新 / 偏好推断）。"""

    __tablename__ = "background_jobs"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('extract', 'extract_batch', 'summary_refresh', 'preference_refresh')",
            name="ck_bg_jobs_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')",
            name="ck_bg_jobs_status",
        ),
        Index("ix_bg_jobs_claim", "status", "run_after", "id"),
        Index("ix_bg_jobs_user_status", "user_id", "status"),
        Index(
            "uq_bg_jobs_active_dedup",
            "user_id",
            "dedup_key",
            unique=True,
            postgresql_where=text("dedup_key IS NOT NULL AND status IN ('pending', 'running')"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    kind: str = Field(max_length=32, nullable=False)
    payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    dedup_key: str | None = Field(default=None, max_length=120)
    status: str = Field(
        default="pending",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": text("'pending'")},
    )
    attempts: int = Field(
        default=0,
        nullable=False,
        sa_column_kwargs={"server_default": text("0")},
    )
    max_attempts: int = Field(
        default=3,
        nullable=False,
        sa_column_kwargs={"server_default": text("3")},
    )
    run_after: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    locked_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    finished_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    last_error: str | None = Field(default=None, max_length=300)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
