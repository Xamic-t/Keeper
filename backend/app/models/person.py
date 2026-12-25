"""persons 表：人的客观身份。

对应文档：docs/06-数据库设计.md 5.3
"""

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, Column, DateTime, Index, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class Person(SQLModel, table=True):
    """被维护的人。只放客观信息，关系状态放 relationships。"""

    __tablename__ = "persons"
    __table_args__ = (
        Index("ix_persons_user_nickname", "user_id", "nickname"),
        Index("ix_persons_aliases_gin", "aliases", postgresql_using="gin"),
        Index("ix_persons_platform_ids_gin", "platform_ids", postgresql_using="gin"),
        Index(
            "ix_persons_persona_tags_gin",
            "persona_tags",
            postgresql_using="gin",
            postgresql_ops={"persona_tags": "jsonb_path_ops"},
        ),
        Index(
            "ix_persons_deleted_at",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_persons_is_sample",
            "is_sample",
            postgresql_where=text("is_sample = true"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    nickname: str = Field(max_length=50, nullable=False)
    aliases: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    platform_ids: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    contact: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    note: str | None = Field(default=None, max_length=2000)
    # D-11：AI 抽出来的新人先 pending，人确认后才进档案（列表/档案/助理都只认 confirmed）
    status: str = Field(
        default="confirmed",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "confirmed"},
    )
    # 模型对「这是谁」的把握，供确认页展示；人工建的人为 null
    detected_name_confidence: float | None = Field(default=None)
    # D-27：主体类型。个人关系 / 企业客户 / 终端用户 / 决策团队
    subject_type: str = Field(
        default="personal",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "personal"},
    )
    # D-29：自定义字段的值（定义在 profile_fields）
    profile: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    # v1.1.0（迁移 0033）：人群/身份小标签（如「公司老板娘」「企业老板」「宝妈」）
    persona_tags: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    # 画像综述（W7 起懒生成，≤150 字）。stale=True 表示"事实变了，该重写"
    summary: str | None = Field(default=None, sa_column=Column(Text))
    summary_stale: bool = Field(
        default=True, nullable=False, sa_column_kwargs={"server_default": text("true")}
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
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )
    )
