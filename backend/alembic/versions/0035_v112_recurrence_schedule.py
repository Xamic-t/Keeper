"""v1.1.2: Calendar x Today x Todos unification + Apple-style recurrence rules.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-25

对应文档：docs/技术架构/数据库设计.md v1.10 (§5.12 / §5.12.1)
变更内容：
  1. todos 增 5 列：rrule, lunar, recur_end_on, parent_todo_id (FK todos.id SET NULL), due_time
     并建部分索引 ix_todos_parent_todo_id (parent_todo_id) WHERE parent_todo_id IS NOT NULL
  2. todo_templates 增 2 列：rrule (DEFAULT 'FREQ=DAILY'), person_id (FK persons.id SET NULL)
回滚影响：删除上述 7 列与 1 个部分索引，不破坏存量表结构与 RLS 策略。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. todos 重复规则与当日时间字段
    op.add_column("todos", sa.Column("rrule", sa.String(length=255), nullable=True))
    op.add_column(
        "todos",
        sa.Column("lunar", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("todos", sa.Column("recur_end_on", sa.Date(), nullable=True))
    op.add_column(
        "todos",
        sa.Column(
            "parent_todo_id",
            sa.BigInteger(),
            sa.ForeignKey("todos.id", name="fk_todos_parent_todo_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column("todos", sa.Column("due_time", sa.String(length=5), nullable=True))
    op.create_index(
        "ix_todos_parent_todo_id",
        "todos",
        ["parent_todo_id"],
        postgresql_where=sa.text("parent_todo_id IS NOT NULL"),
    )

    # 2. todo_templates 周期规则与可选关联联系人
    op.add_column(
        "todo_templates",
        sa.Column(
            "rrule",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("'FREQ=DAILY'"),
        ),
    )
    op.add_column(
        "todo_templates",
        sa.Column(
            "person_id",
            sa.BigInteger(),
            sa.ForeignKey("persons.id", name="fk_todo_templates_person_id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("todo_templates", "person_id")
    op.drop_column("todo_templates", "rrule")

    op.drop_index("ix_todos_parent_todo_id", table_name="todos")
    op.drop_column("todos", "due_time")
    op.drop_column("todos", "parent_todo_id")
    op.drop_column("todos", "recur_end_on")
    op.drop_column("todos", "lunar")
    op.drop_column("todos", "rrule")
