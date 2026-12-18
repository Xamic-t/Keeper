"""invite_codes 表：一次性商业化邀请码（v1.5.0 · 迁移 0031）。

自助注册时用户尚未登录（无 app.user_id），需按 code 查询并加 FOR UPDATE 行锁核销，
因此与 users 同列为 RLS 白名单表，且只保存发码/核销元数据，不含任何客户隐私。
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, Index, func
from sqlmodel import Field, SQLModel


class InviteCode(SQLModel, table=True):
    """一次性邀请码：绑定套餐档位与有效期，核销后不可复用。"""

    __tablename__ = "invite_codes"
    __table_args__ = (
        CheckConstraint(
            "plan_tier IN ('trial', 'standard', 'pro')",
            name="ck_invite_codes_tier",
        ),
        Index("ix_invite_codes_created_at", "created_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    code: str = Field(max_length=32, unique=True, index=True, nullable=False)
    plan_tier: str = Field(
        default="standard", max_length=20, sa_column_kwargs={"server_default": "standard"}
    )
    note: str | None = Field(default=None, max_length=120)
    expires_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    created_by: int | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    used_by: int | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    used_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    revoked_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
