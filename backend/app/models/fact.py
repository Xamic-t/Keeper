"""facts + tags：事实与标签。

对应文档：docs/06-数据库设计.md 5.7 / 5.8
tags 是派生表，可从 facts 重算，允许丢失。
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
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlmodel import Field, SQLModel


class Fact(SQLModel, table=True):
    """从材料里抽出来的一条事实，带半衰期。"""

    __tablename__ = "facts"
    __table_args__ = (
        CheckConstraint(
            "category IN ('permanent', 'taboo', 'structure', 'preference', 'situation', 'mood')",
            name="ck_fact_category",
        ),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'rejected', 'revoked')", name="ck_fact_status"
        ),
        CheckConstraint(
            "scene_role IS NULL OR scene_role IN "
            "('emotional_care', 'busy_hold', 'advice_seek', 'social_opening', 'none')",
            name="ck_fact_scene_role",
        ),
        CheckConstraint(
            "captured_by IS NULL OR captured_by IN ('ai_auto', 'ai_pending', 'manual', 'chat')",
            name="ck_fact_captured_by",
        ),
        CheckConstraint(
            "source_type IN ('screenshot', 'text', 'manual')",
            name="ck_fact_source_type",
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_fact_conf"),
        CheckConstraint("weight >= 0 AND weight <= 1", name="ck_fact_weight"),
        Index("ix_fact_person_status", "person_id", "status"),
        Index("ix_fact_person_category", "person_id", "category"),
        Index("ix_fact_user_status", "user_id", "status"),
        Index("ix_fact_person_weight", "person_id", "weight"),
        Index(
            "ix_facts_extraction_log_id",
            "extraction_log_id",
            postgresql_where=text("extraction_log_id IS NOT NULL"),
        ),
        Index(
            "ix_facts_deleted_at",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_facts_is_sample",
            "is_sample",
            postgresql_where=text("is_sample = true"),
        ),
        Index("ix_facts_superseded_by", "superseded_by"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    content: str = Field(sa_column=Column(Text, nullable=False))
    category: str = Field(max_length=20, nullable=False)
    half_life_days: int | None = Field(default=None, sa_column=Column(Integer))
    weight: float = Field(
        default=1.0,
        sa_column=Column(Float, nullable=False, server_default=text("1.0")),
    )
    confidence: float = Field(sa_column=Column(Float, nullable=False))
    source_type: str = Field(max_length=20, nullable=False)
    source_id: int | None = Field(default=None, description="多态引用，无外键")
    evidence: str | None = Field(default=None, sa_column=Column(Text))
    status: str = Field(
        default="pending",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "pending"},
    )
    # D-28：三层数据（元数据 / 行为 / 态度）。态度层必须带采集方式与时间。
    layer: str | None = Field(default=None, max_length=20)
    captured_by: str | None = Field(default=None, max_length=20)
    captured_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    # v1.2（迁移 0028）：v7 抽取短词标签提示（≤8 字）与潜在旧事实冲突指针
    tag_hint: str | None = Field(default=None, max_length=32)
    conflicts_with_fact_id: int | None = Field(
        default=None, foreign_key="facts.id", ondelete="SET NULL"
    )
    # v1.2.0（迁移 0037）：习惯演化与事实冲突自动迭代指针（指向替代它的新事实 ID，保留审计链）
    superseded_by: int | None = Field(
        default=None,
        sa_column=Column(BigInteger, ForeignKey("facts.id", ondelete="SET NULL"), nullable=True),
    )
    # v1.1.0（迁移 0033）：关联抽取批次以支持整批撤销，以及需求感知子角色与预计结束日
    extraction_log_id: int | None = Field(
        default=None, foreign_key="extraction_logs.id", ondelete="SET NULL"
    )
    scene_role: str | None = Field(default=None, max_length=24)
    ends_at: date | None = Field(default=None, sa_column=Column(Date))
    last_confirmed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )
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


class Tag(SQLModel, table=True):
    """事实的结构化摘要，用于跨人筛选。派生表，可全量重建。"""

    __tablename__ = "tags"
    __table_args__ = (
        CheckConstraint(
            "key IN ('industry', 'family', 'preference', 'situation', 'value', 'stage')",
            name="ck_tag_key",
        ),
        Index("ix_tag_user_key_value", "user_id", "key", "value"),
        Index("ix_tag_person", "person_id"),
        Index("ix_tag_expires", "expires_at"),
        # 派生标签靠它做 ON CONFLICT DO NOTHING，重复确认不会堆出一堆同义标签
        Index("uq_tag_person_key_value", "person_id", "key", "value", unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    key: str = Field(max_length=20, nullable=False)
    value: str = Field(max_length=100, nullable=False)
    source_fact_id: int | None = Field(default=None, foreign_key="facts.id", ondelete="SET NULL")
    expires_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    confidence: float | None = Field(default=None, sa_column=Column(Float))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
