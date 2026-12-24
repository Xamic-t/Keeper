"""agent_runs 表：助理每一轮的运行审计。

对应文档：docs/06-数据库设计.md §5.17、ARCHITECTURE 19.3 / 19.7.12

和 `chat_messages` 的分工：
  · `chat_messages` —— **给用户看的对话**，用户点「清空对话」会整段删掉
  · `agent_runs`    —— **给开发者看的运行记录**（session / 工具序列 / 耗时 / 状态），
                       不受清空影响，用来回答"这句话为什么答成这样"

token 三列刻意可空：`dsh --profile sdk` 的 `session.event` 目前不回传用量。
没数据就留 NULL，不填 0 假装统计到了——以后做对比实验要拿它算分母。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class AgentRun(SQLModel, table=True):
    """一轮助理对话的运行记录。"""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint("channel IN ('harness', 'native')", name="ck_agent_run_channel"),
        CheckConstraint("status IN ('ok', 'degraded', 'failed')", name="ck_agent_run_status"),
        UniqueConstraint("run_id", name="uq_agent_runs_run_id"),
        # 按用户 + 时间倒序翻最近几轮，是这张表唯一的高频查询
        Index("ix_agent_runs_user_started", "user_id", "started_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False, index=True)
    # 一轮一个 uuid；前端日志、agent_runs、异常上报都按它对齐
    run_id: str = Field(max_length=64, nullable=False)
    # dsh 侧会话 id（降级路径没有侧车，留 NULL）
    session_id: str | None = Field(default=None, max_length=128)
    # 'harness' = 走编排层；'native' = 降级到内置对话
    channel: str = Field(max_length=16, nullable=False)
    model: str | None = Field(default=None, max_length=64)
    prompt_version: str | None = Field(default=None, max_length=32)
    user_text: str = Field(sa_column=Column(Text, nullable=False))
    assistant_text: str = Field(
        default="", sa_column=Column(Text, nullable=False, server_default=text("''"))
    )
    # [{tool, label, ok, business_ok, ms, summary, reason}]（docs/06 §5.17 / docs/40 M5）
    tool_calls: list[dict[str, Any]] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    tool_count: int = Field(default=0, nullable=False)
    latency_ms: int = Field(default=0, nullable=False)
    prompt_tokens: int | None = Field(default=None)
    completion_tokens: int | None = Field(default=None)
    total_tokens: int | None = Field(default=None)
    cache_read_tokens: int | None = Field(default=None)
    llm_steps: int | None = Field(default=None)
    first_step_ms: int | None = Field(default=None)
    stop_reason: str | None = Field(default=None, max_length=32)
    status: str = Field(max_length=16, nullable=False)
    error: str | None = Field(default=None, sa_column=Column(Text))
    started_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    finished_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True))
    )
