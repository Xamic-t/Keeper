"""Memory 2.0 表定义：情景记忆摘要（episodic_memories）与轻量关系图谱（person_relations）。

对应迁移：0037_v120_ai_engine_v2_metering.py
两张表均按 user_id 开启 ENABLE + FORCE RLS。
"""

from datetime import UTC, date, datetime

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class EpisodicMemory(SQLModel, table=True):
    """按时间窗巩固的情景记忆（Sleep Consolidation 产物）。"""

    __tablename__ = "episodic_memories"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "person_id",
            "period_start",
            "period_end",
            name="uq_episodic_memories_period",
        ),
        CheckConstraint("period_end >= period_start", name="ck_episodic_memories_period"),
        CheckConstraint("source_count >= 0", name="ck_episodic_memories_source_count"),
        Index("ix_episodic_memories_user_id", "user_id"),
        Index("ix_episodic_memories_person_period", "person_id", "period_start", "period_end"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False)
    person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    period_start: date = Field(sa_column=Column(Date, nullable=False))
    period_end: date = Field(sa_column=Column(Date, nullable=False))
    summary: str = Field(sa_column=Column(Text, nullable=False))
    key_topics: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    source_count: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default=text("0")),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        ),
    )


class PersonRelation(SQLModel, table=True):
    """联系人之间的轻量人际关系边（如推荐人、合伙人、配偶、同事、上下游）。"""

    __tablename__ = "person_relations"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "source_person_id",
            "target_person_id",
            "relation_type",
            name="uq_person_relations_edge",
        ),
        CheckConstraint("source_person_id <> target_person_id", name="ck_person_relations_no_self"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_person_relations_conf"),
        Index("ix_person_relations_source", "user_id", "source_person_id"),
        Index("ix_person_relations_target", "user_id", "target_person_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False)
    source_person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    target_person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    relation_type: str = Field(max_length=40, nullable=False)
    note: str = Field(
        default="",
        sa_column=Column(Text, nullable=False, server_default=text("''")),
    )
    confidence: float = Field(
        default=1.0,
        sa_column=Column(Float, nullable=False, server_default=text("1.0")),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
