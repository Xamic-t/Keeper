"""Batch M1：relationships 新增双圈层（core/pool）与升格冷却字段（docs/67 §3、docs/06 §5.4）

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-13

- `circle` 默认 `'core'`，存量联系人全部归入核心圈，老用户升级零感知。
- `promote_dismissed_at` / `promote_dismissed_max_amount` 支持泛客升格提示 30 天冷却与更高额收款破冷却。
- 联合索引 `ix_rel_user_circle (user_id, circle, is_active)` 支撑 300–400 人规模圈层筛选。
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "relationships",
        sa.Column(
            "circle",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'core'"),
        ),
    )
    op.add_column(
        "relationships",
        sa.Column("promote_dismissed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "relationships",
        sa.Column("promote_dismissed_max_amount", sa.Numeric(precision=12, scale=2), nullable=True),
    )
    op.create_check_constraint(
        "ck_rel_circle",
        "relationships",
        "circle IN ('core', 'pool')",
    )
    op.create_index(
        "ix_rel_user_circle",
        "relationships",
        ["user_id", "circle", "is_active"],
    )


def downgrade() -> None:
    op.drop_index("ix_rel_user_circle", table_name="relationships")
    op.drop_constraint("ck_rel_circle", "relationships", type_="check")
    op.drop_column("relationships", "promote_dismissed_max_amount")
    op.drop_column("relationships", "promote_dismissed_at")
    op.drop_column("relationships", "circle")
