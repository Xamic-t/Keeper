"""todo_reminders：待办提醒计划（v3.8，`docs/50` E2/E3）。

对应文档：docs/06-数据库设计.md 5.12.2

为什么单独一张表而不是查询时算：推送必须幂等。没有落库记录就只能靠应用层
"今天推过没有"判断，进程重启 / 多 worker 会重复推送——和 `reminders` 表同一条理由。
幂等判据是 `UNIQUE (user_id, todo_id, remind_on)`，不靠先查后插。
"""

from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    UniqueConstraint,
    func,
)
from sqlmodel import Field, SQLModel


class TodoReminder(SQLModel, table=True):
    """一条"某天要提醒这条待办"的计划。"""

    __tablename__ = "todo_reminders"
    __table_args__ = (
        UniqueConstraint("user_id", "todo_id", "remind_on", name="uq_todo_reminder_day"),
        CheckConstraint(
            "status IN ('pending', 'sent', 'skipped')", name="ck_todo_reminder_status"
        ),
        Index("ix_todo_reminders_user_day", "user_id", "remind_on", "status"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    todo_id: int = Field(foreign_key="todos.id", ondelete="CASCADE", nullable=False)
    remind_on: date = Field(sa_column=Column(Date, nullable=False))
    offset_days: int = Field(default=0, sa_column=Column(Integer, nullable=False))
    status: str = Field(
        default="pending",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "pending"},
    )
    sent_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
