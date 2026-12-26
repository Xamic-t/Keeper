"""events + reminders：日历事件与提醒。

对应文档：docs/06-数据库设计.md 5.10 / 5.11
reminders 有 UNIQUE(event_id, remind_on, level) —— 定时任务重跑不会重复发。
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Index,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class Event(SQLModel, table=True):
    """一个日子。生日/节日/结款/自定义。"""

    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint(
            "type IN ('birthday', 'festival', 'payment_due', 'custom')",
            name="ck_event_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'rejected', 'revoked')",
            name="ck_events_status",
        ),
        Index("ix_event_user_date", "user_id", "occurs_on"),
        Index("ix_event_user_type", "user_id", "type"),
        Index("ix_event_person", "person_id"),
        Index("ix_event_user_status", "user_id", "status"),
        Index(
            "ix_events_extraction_log_id",
            "extraction_log_id",
            postgresql_where=text("extraction_log_id IS NOT NULL"),
        ),
        Index(
            "ix_events_deleted_at",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index(
            "ix_events_is_sample",
            "is_sample",
            postgresql_where=text("is_sample = true"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    # 节日不挂人，所以可空
    person_id: int | None = Field(default=None, foreign_key="persons.id", ondelete="CASCADE")
    type: str = Field(max_length=20, nullable=False)
    title: str = Field(max_length=100, nullable=False)
    occurs_on: date = Field(sa_column=Column(Date, nullable=False))
    rrule: str | None = Field(default=None, max_length=200)
    lunar: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB))
    source_type: str | None = Field(default=None, max_length=20)
    source_id: int | None = Field(default=None)
    # D-16（P0 红线）：抽取只写 pending。reminder 会扫所有 is_done=false 的事件，
    # 抽错一个生日就等于给用户发一条假提醒 —— 只有 confirmed 才参与提醒 / 日历 / 今日。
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
    is_done: bool = Field(
        default=False, nullable=False, sa_column_kwargs={"server_default": text("false")}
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


class Reminder(SQLModel, table=True):
    """一次推送记录。payload 存生成好的完整内容，保证不可变。"""

    __tablename__ = "reminders"
    __table_args__ = (
        CheckConstraint("level IN ('d7', 'd3', 'd0')", name="ck_reminder_level"),
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'clicked')",
            name="ck_reminder_status",
        ),
        Index(
            "uq_reminder_event_level",
            "event_id",
            "remind_on",
            "level",
            unique=True,
        ),
        Index("ix_reminder_status_date", "status", "remind_on"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    event_id: int = Field(foreign_key="events.id", ondelete="CASCADE", nullable=False)
    person_id: int | None = Field(default=None, foreign_key="persons.id", ondelete="CASCADE")
    remind_on: date = Field(sa_column=Column(Date, nullable=False))
    level: str = Field(max_length=5, nullable=False)
    channel: str | None = Field(default=None, max_length=30)
    payload: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB))
    status: str = Field(
        default="pending",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": "pending"},
    )
    sent_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    # 没发出去时写原因（没配通道 / 通道报错 / 内容生成失败）。
    # 只有 status 的 failed 是没法给用户交代的：既不知道发生了什么，也不知道要不要修。
    last_error: str | None = Field(default=None, sa_column=Column(Text))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
