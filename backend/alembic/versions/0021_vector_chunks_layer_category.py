"""vector_chunks 增加分层元数据 layer / category 与复合索引（Phase A，docs/63 §2.1）

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-11

- 仅新增当前有写入源的 `layer`、`category` 两列（不预留无写入源的 `domain` 空列）。
- 建复合索引 `ix_vector_chunks_person_filter (user_id, person_id, source_type, category, layer)`
  加速按人 + 来源 + 类目/层级下推过滤（兼容 RLS）。
- 零 Embedding 成本 SQL 回填已有 `source_type='fact'` 切片的 `layer` / `category`。
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("vector_chunks", sa.Column("layer", sa.String(length=32), nullable=True))
    op.add_column("vector_chunks", sa.Column("category", sa.String(length=32), nullable=True))
    op.create_index(
        "ix_vector_chunks_person_filter",
        "vector_chunks",
        ["user_id", "person_id", "source_type", "category", "layer"],
    )
    op.execute(
        """
        UPDATE vector_chunks vc
        SET
            layer = f.layer,
            category = f.category
        FROM facts f
        WHERE vc.source_type = 'fact'
          AND vc.source_id = f.id
          AND vc.user_id = f.user_id
        """
    )


def downgrade() -> None:
    op.drop_index("ix_vector_chunks_person_filter", table_name="vector_chunks")
    op.drop_column("vector_chunks", "category")
    op.drop_column("vector_chunks", "layer")
