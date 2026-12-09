"""temperature_snapshots：关系温度历史（v3.9，`ARCHITECTURE` §23.12）。

对应文档：docs/06 §temperature_snapshots、docs/03 §5.4（五维口径）

温度**不是模型打的分**，是五维加权算出来的，所以可复现、可解释、可答辩。
这张表只存历史：让"78 分怎么来的""上个月多少分"能被解释。
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Index,
    SmallInteger,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class TemperatureSnapshot(SQLModel, table=True):
    """某人某一天的温度快照。"""

    __tablename__ = "temperature_snapshots"
    __table_args__ = (
        # 幂等：调度器重跑当天不会多出一条
        UniqueConstraint("person_id", "day", name="uq_temperature_person_day"),
        CheckConstraint(
            "score IS NULL OR (score >= 0 AND score <= 100)", name="ck_temperature_score"
        ),
        Index("ix_temperature_person_day", "person_id", "day"),
        Index("ix_temperature_user_day", "user_id", "day"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    day: date = Field(sa_column=Column(Date, nullable=False))
    # 冷启动（互动 < 2 次）不评分：存 NULL，不给编出来的分
    score: int | None = Field(default=None, sa_column=Column(SmallInteger))
    factors: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=" '{}'::jsonb"),
    )
    # 与上一次快照的分差；第一次没有历史，为 NULL
    trend: int | None = Field(default=None, sa_column=Column(SmallInteger))
    computed_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
