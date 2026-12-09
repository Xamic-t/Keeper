"""person_tags：人设标签（v3.8，`docs/50` C1/C2/D4/D6）。

对应文档：docs/06-数据库设计.md 5.8.1

与 `tags`（事实派生、只做检索）的区别：这一张是**人工维护**的画像标签——
角色 / 职业 / 年龄段 / 财富层级 / 任何用户自己写的词。列表主视觉只显示它。
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, Index, UniqueConstraint, func
from sqlmodel import Field, SQLModel

TAG_CATEGORIES = ("role", "career", "age", "wealth", "custom")


class PersonTag(SQLModel, table=True):
    """一个人身上的一条人设标签。"""

    __tablename__ = "person_tags"
    __table_args__ = (
        UniqueConstraint("person_id", "label", name="uq_person_tag_label"),
        CheckConstraint(
            "category IN ('role', 'career', 'age', 'wealth', 'custom')",
            name="ck_person_tag_category",
        ),
        Index("ix_person_tags_user_person", "user_id", "person_id", "is_pinned"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    person_id: int = Field(foreign_key="persons.id", ondelete="CASCADE", nullable=False)
    label: str = Field(max_length=30, nullable=False)
    category: str = Field(
        default="custom",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "custom"},
    )
    # 置顶：列表与档案页优先显示（用户说"核心应是标签"）
    is_pinned: bool = Field(
        default=False, nullable=False, sa_column_kwargs={"server_default": "false"}
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
