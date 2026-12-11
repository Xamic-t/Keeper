"""Phase B：新增软建议表 inferred_preferences 与公共礼赠知识库 catalog_chunks（docs/63 §3.2–3.3）

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-11

- `catalog_chunks`：公共静态只读词典表（无用户数据、无 RLS），仅授予 `keeper_app` `SELECT` 权限；
  写入由运维脚本 `scripts/seed_catalog.py` 使用 owner 角色执行。
- `inferred_preferences`：独立偏好软建议表（ENABLE + FORCE RLS），严禁污染 `facts` 主表。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | None = None
depends_on: str | None = None

DIM = 1024


def upgrade() -> None:
    op.create_table(
        "catalog_chunks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("embedding", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", name="uq_catalog_chunks_code"),
    )
    op.execute(f"ALTER TABLE catalog_chunks ALTER COLUMN embedding TYPE vector({DIM}) USING NULL")
    op.execute(
        "CREATE INDEX ix_catalog_chunks_embedding ON catalog_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )
    # 公共只读字典：keeper_app 仅授予 SELECT
    op.execute("GRANT SELECT ON catalog_chunks TO keeper_app")

    op.create_table(
        "inferred_preferences",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("person_id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("cluster_summary", sa.String(length=120), nullable=True),
        sa.Column(
            "evidence_fact_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("catalog_code", sa.String(length=64), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_inferred_pref_conf"),
        sa.CheckConstraint(
            "status IN ('active', 'dismissed')",
            name="ck_inferred_pref_status",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["person_id"], ["persons.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_inferred_pref_person_status",
        "inferred_preferences",
        ["person_id", "status"],
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_inferred_pref_person_label "
        "ON inferred_preferences (person_id, lower(label))"
    )

    op.execute("ALTER TABLE inferred_preferences ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE inferred_preferences FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON inferred_preferences
            USING (user_id = current_setting('app.user_id')::bigint)
            WITH CHECK (user_id = current_setting('app.user_id')::bigint)
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON inferred_preferences TO keeper_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE inferred_preferences_id_seq TO keeper_app")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_inferred_pref_person_label")
    op.drop_index("ix_inferred_pref_person_status", table_name="inferred_preferences")
    op.drop_table("inferred_preferences")
    op.execute("DROP INDEX IF EXISTS ix_catalog_chunks_embedding")
    op.drop_table("catalog_chunks")
