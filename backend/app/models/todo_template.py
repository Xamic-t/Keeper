"""todo_templates：每日待办模板（v3.8，`docs/50` B2）。

对应文档：docs/06-数据库设计.md 5.12.1

三条规则：
  ① **停用不删除**：用户把模板关掉，只是 `is_active=false`，行还在。
     真删会变成"清空 → 下次打开今日页又被种回默认 3 条"，等于关不掉。
  ② **只在零行时播种**：默认 3 条（复盘/回复私信/更新动态）只在"这个用户一条都没有"时插入。
  ③ 模板只决定"今天生成哪几条"，生成幂等仍看 `(source='template', due_date=今天)`。
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlmodel import Field, SQLModel


class TodoTemplate(SQLModel, table=True):
    """一条每日固定动作。"""

    __tablename__ = "todo_templates"
    __table_args__ = (
        Index("ix_todo_templates_user_active_pos", "user_id", "is_active", "position"),
        CheckConstraint("position >= 0", name="ck_todo_template_position"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", ondelete="CASCADE", index=True, nullable=False)
    title: str = Field(max_length=200, nullable=False)
    detail: str | None = Field(default=None, sa_column=Column(Text))
    position: int = Field(default=0, nullable=False, sa_column_kwargs={"server_default": "0"})
    # 停用不删除：DELETE 接口只改这一列
    is_active: bool = Field(
        default=True, nullable=False, sa_column_kwargs={"server_default": "true"}
    )
    # v1.1.2（迁移 0035）：周期规则（默认每天）与可选关联联系人
    rrule: str = Field(
        default="FREQ=DAILY",
        sa_column=Column(String(255), nullable=False, server_default=text("'FREQ=DAILY'")),
    )
    person_id: int | None = Field(
        default=None,
        sa_column=Column(
            BigInteger,
            ForeignKey("persons.id", name="fk_todo_templates_person_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(
            DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
        )
    )
