"""admin_audit_logs：管理员操作审计（`docs/29` D-8，2026-12-08 拍板 B）。

**只记「谁在什么时候对谁做了什么」**，不记密码、令牌、任何隐私内容。
`detail` 里只允许放结构化摘要（改了哪些字段、是否停用），
不允许把 `password` / `password_hash` / token 写进去（`docs/06` §14.1）。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, DateTime, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

ADMIN_ACTIONS = (
    "create_user",
    "disable_user",
    "enable_user",
    "reset_password",
    "update_role",
    "update_user",
)


class AdminAuditLog(SQLModel, table=True):
    """一条管理员操作记录。RLS 与其它业务表一致（user_id = 操作人）。"""

    __tablename__ = "admin_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "action IN ('create_user', 'disable_user', 'enable_user', "
            "'reset_password', 'update_role', 'update_user')",
            name="ck_admin_audit_action",
        ),
        Index("ix_admin_audit_user_time", "user_id", "created_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    # 数据归属：记在**操作人**名下。管理员只能看到自己这个租户的审计行。
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    actor_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False)
    action: str = Field(max_length=32, nullable=False)
    target_id: int | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    detail: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
