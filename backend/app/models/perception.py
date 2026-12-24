"""perception_states：需求感知状态与静默观察队列（v1.1.0 · 迁移 0033）。

对应文档：docs/技术架构/数据库设计.md v1.9 §16.1、docs/产品设计/需求感知方案.md
"""

from datetime import date, datetime

from sqlalchemy import (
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
from sqlmodel import Field, SQLModel


class PerceptionState(SQLModel, table=True):
    """一人一行的当前需求感知状态（支持静默观察队列与冷却降频）。"""

    __tablename__ = "perception_states"
    __table_args__ = (
        UniqueConstraint("person_id", name="uq_perception_states_person"),
        CheckConstraint(
            "state IN ('active', 'silent_watch', 'cooldown', 'expired')",
            name="ck_perception_states_state",
        ),
        CheckConstraint("ignore_streak >= 0", name="ck_perception_states_ignore_streak"),
        Index("ix_perception_states_user_recheck", "user_id", "state", "recheck_on"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    )
    person_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("persons.id", ondelete="CASCADE"), nullable=False
        )
    )
    state: str = Field(
        default="active",
        sa_column=Column(String(24), nullable=False, server_default=text("'active'")),
    )
    source_fact_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("facts.id", ondelete="SET NULL"), nullable=True),
    )
    reason_code: str | None = Field(
        default=None,
        sa_column=Column(String(40), nullable=True),
    )
    recheck_on: date | None = Field(
        default=None,
        sa_column=Column(Date, nullable=True),
    )
    ignore_streak: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default=text("0")),
    )
    cooldown_until: date | None = Field(
        default=None,
        sa_column=Column(Date, nullable=True),
    )
    last_notified_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    last_responded_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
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
