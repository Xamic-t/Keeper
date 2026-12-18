"""rate_limit_buckets 表：登录与注册公开入口的持久化 IP 限流桶（v1.5.0 · 迁移 0032）。

在认证前执行（无 app.user_id），仅存限流键与计数器，零客户隐私；列入 RLS 白名单。
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, func, text
from sqlmodel import Field, SQLModel


class RateLimitBucket(SQLModel, table=True):
    """按 bucket_key 持久化的限流计数窗口，容器重启不丢防爆破状态。"""

    __tablename__ = "rate_limit_buckets"
    __table_args__ = (CheckConstraint("attempts >= 0", name="ck_rl_buckets_attempts"),)

    bucket_key: str = Field(primary_key=True, max_length=128)
    attempts: int = Field(default=0, sa_column_kwargs={"server_default": text("0")})
    window_started_at: datetime = Field(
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
