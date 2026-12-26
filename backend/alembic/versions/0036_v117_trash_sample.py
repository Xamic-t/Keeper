"""v1.1.7: 30-day soft-delete trash + strict isolated sample workspace columns.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-25

对应文档：docs/技术架构/数据库设计.md（§5.3 / §5.7 / §5.9 / §5.10 / §5.12 / §5.20）
变更内容：
  1. 核心业务表 persons / facts / events / todos / products / ledger 各自新增 2 列：
     - deleted_at TIMESTAMPTZ NULL（30 天软删除回收站时间戳，NULL 表示未删除）
     - is_sample BOOLEAN NOT NULL DEFAULT false（严格隔离示例工作区标记）
  2. 上述 6 张表各自建立 2 个部分索引：
     - ix_{table}_deleted_at (deleted_at) WHERE deleted_at IS NOT NULL
     - ix_{table}_is_sample (is_sample) WHERE is_sample = true
回滚影响：删除上述 12 个部分索引与 12 列，纯增量字段不影响既有表结构与 RLS 策略。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TARGET_TABLES: tuple[str, ...] = (
    "persons",
    "facts",
    "events",
    "todos",
    "products",
    "ledger",
)


def upgrade() -> None:
    for table in TARGET_TABLES:
        op.add_column(
            table,
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.add_column(
            table,
            sa.Column(
                "is_sample",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )
        op.create_index(
            f"ix_{table}_deleted_at",
            table,
            ["deleted_at"],
            postgresql_where=sa.text("deleted_at IS NOT NULL"),
        )
        op.create_index(
            f"ix_{table}_is_sample",
            table,
            ["is_sample"],
            postgresql_where=sa.text("is_sample = true"),
        )


def downgrade() -> None:
    for table in reversed(TARGET_TABLES):
        op.drop_index(f"ix_{table}_is_sample", table_name=table)
        op.drop_index(f"ix_{table}_deleted_at", table_name=table)
        op.drop_column(table, "is_sample")
        op.drop_column(table, "deleted_at")
