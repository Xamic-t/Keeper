"""profile_fields：自定义字段定义（`docs/29` D-29 A）。

固定字段 + 自定义属性双层：**加字段不改表**，否则档案很快就会停止更新
（CRM 落地最常见的失败模式）。上限由 service 守：每用户 ≤30 个启用字段、必填 ≤5。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, DateTime, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

PROFILE_FIELD_TYPES = ("text", "number", "date", "select", "multi_select", "bool")
PROFILE_FIELD_LAYERS = ("meta", "behavior", "attitude")
SUBJECT_TYPES = ("personal", "company", "end_user", "decision_team")

MAX_PROFILE_FIELDS = 30
MAX_REQUIRED_FIELDS = 5


class ProfileField(SQLModel, table=True):
    """一个自定义字段的定义。停用而非删除，保住历史值。"""

    __tablename__ = "profile_fields"
    __table_args__ = (
        CheckConstraint(
            "type IN ('text', 'number', 'date', 'select', 'multi_select', 'bool')",
            name="ck_profile_field_type",
        ),
        CheckConstraint(
            "layer IN ('meta', 'behavior', 'attitude')", name="ck_profile_field_layer"
        ),
        CheckConstraint(
            "subject_type IS NULL OR subject_type IN "
            "('personal', 'company', 'end_user', 'decision_team')",
            name="ck_profile_field_subject",
        ),
        Index("ix_profile_field_user", "user_id", "is_active"),
        Index("uq_profile_field_user_key", "user_id", "key", unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", nullable=False)
    key: str = Field(max_length=50, nullable=False)
    label: str = Field(max_length=100, nullable=False)
    type: str = Field(max_length=20, nullable=False)
    options: list[Any] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    layer: str = Field(
        default="meta", max_length=20, nullable=False, sa_column_kwargs={"server_default": "meta"}
    )
    subject_type: str | None = Field(default=None, max_length=20)
    required: bool = Field(
        default=False, nullable=False, sa_column_kwargs={"server_default": text("false")}
    )
    is_active: bool = Field(
        default=True, nullable=False, sa_column_kwargs={"server_default": text("true")}
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
