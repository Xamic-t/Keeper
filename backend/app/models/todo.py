"""todos：待办。

对应文档：docs/06-数据库设计.md 5.12
注意：person_id 用 SET NULL —— 删人时任务保留，只是失去归属。
这是唯一不跟着人一起删的业务表。
"""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import Field, SQLModel


class Todo(SQLModel, table=True):
    """一件要做的事。"""

    __tablename__ = "todos"
    __table_args__ = (
        CheckConstraint(
            "source IN ('template', 'ai', 'reminder', 'manual')", name="ck_todo_source"
        ),
        CheckConstraint("status IN ('open', 'done', 'dropped')", name="ck_todo_status"),
        # v3.8（docs/50 E2/E3）：提醒频率。CHECK 写在库里，写错值直接报错，
        # 不像 roles 那样"写错不报错"。
        CheckConstraint(
            "remind_policy IN ('none', 'once', 'daily', 'weekly', 'custom')",
            name="ck_todo_remind_policy",
        ),
        Index("ix_todo_user_status_due", "user_id", "status", "due_date"),
        Index("ix_todo_person", "person_id"),
        Index(
            "ix_todos_parent_todo_id",
            "parent_todo_id",
            postgresql_where=text("parent_todo_id IS NOT NULL"),
        ),
        Index(
            "ix_todos_deleted_at",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_todos_is_sample",
            "is_sample",
            postgresql_where=text("is_sample = true"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    # SET NULL：删人不删任务
    person_id: int | None = Field(default=None, foreign_key="persons.id", ondelete="SET NULL")
    title: str = Field(max_length=200, nullable=False)
    detail: str | None = Field(default=None, sa_column=Column(Text))
    source: str = Field(max_length=20, nullable=False)
    source_id: int | None = Field(default=None)
    ai_reason: str | None = Field(default=None, sa_column=Column(Text))
    due_date: date | None = Field(default=None, sa_column=Column(Date))
    status: str = Field(
        default="open",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "open"},
    )
    # v3.8：提醒策略。none 不提醒；once 按 remind_offsets 各提醒一次；
    # daily 从今天到截止日每天提醒；weekly 每周一次（最多 4 次）；
    # custom 与 once 同算法，只是 offsets 用户自己填。
    remind_policy: str = Field(
        default="once",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "once"},
    )
    # 提前几天提醒：{3, 0} = 提前 3 天 + 当天各一次
    remind_offsets: list[int] = Field(
        default_factory=lambda: [0],
        sa_column=Column(
            ARRAY(Integer), nullable=False, server_default=text("'{0}'::int[]")
        ),
    )
    # v1.1.2（迁移 0035）：Apple 风格重复规则、农历年重复、重复截止日、系列根 ID 与当日时间
    rrule: str | None = Field(default=None, sa_column=Column(String(255), nullable=True))
    lunar: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    recur_end_on: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    parent_todo_id: int | None = Field(
        default=None,
        sa_column=Column(
            BigInteger,
            ForeignKey("todos.id", name="fk_todos_parent_todo_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    due_time: str | None = Field(default=None, sa_column=Column(String(5), nullable=True))
    done_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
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
