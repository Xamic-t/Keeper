"""Batch M3：新增轻量产品库 products 表（ENABLE + FORCE RLS，docs/06 §5.20）

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-13

- 同用户非 pending 商品忽略大小写唯一（`uq_products_user_lower_name WHERE status <> 'pending'`），
  允许导入预览阶段暂存同名候选供用户决定「覆盖更新」或「跳过」。
- HNSW 向量索引支撑 Batch M4「以人找货」单客推品检索。
- 强制开启 RLS（ENABLE + FORCE）并授予 keeper_app 完整读写与序列权限。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | None = None
depends_on: str | None = None

DIM = 1024


def upgrade() -> None:
    op.create_table(
        "products",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column(
            "category",
            sa.String(length=50),
            nullable=False,
            server_default=sa.text("'未分类'"),
        ),
        sa.Column("price_min", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("price_max", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column("selling_points", sa.Text(), nullable=True),
        sa.Column(
            "scene_tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("target_audience", sa.String(length=300), nullable=True),
        sa.Column(
            "avoid_taboos",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("import_batch_id", sa.String(length=64), nullable=True),
        sa.Column("embedding", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active', 'seasonal', 'archived')",
            name="ck_products_status",
        ),
        sa.CheckConstraint("price_min IS NULL OR price_min >= 0", name="ck_products_price_min"),
        sa.CheckConstraint("price_max IS NULL OR price_max >= 0", name="ck_products_price_max"),
        sa.CheckConstraint(
            "price_min IS NULL OR price_max IS NULL OR price_min <= price_max",
            name="ck_products_price_range",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(f"ALTER TABLE products ALTER COLUMN embedding TYPE vector({DIM}) USING NULL")
    op.create_index("ix_products_user_status", "products", ["user_id", "status"])
    op.execute(
        "CREATE UNIQUE INDEX uq_products_user_lower_name "
        "ON products (user_id, lower(name)) "
        "WHERE status <> 'pending'"
    )
    op.execute(
        "CREATE INDEX ix_products_embedding ON products "
        "USING hnsw (embedding vector_cosine_ops)"
    )

    op.execute("ALTER TABLE products ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE products FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON products
            USING (user_id = current_setting('app.user_id')::bigint)
            WITH CHECK (user_id = current_setting('app.user_id')::bigint)
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON products TO keeper_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE products_id_seq TO keeper_app")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_products_embedding")
    op.execute("DROP INDEX IF EXISTS uq_products_user_lower_name")
    op.drop_index("ix_products_user_status", table_name="products")
    op.drop_table("products")
