"""v1.2.0: AI Memory 2.0, Knowledge Base 2.0 & Real-Time Metering/Quota schema.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-25

变更内容：
  1. facts 增列 superseded_by BIGINT NULL REFERENCES facts(id) ON DELETE SET NULL + 索引
  2. 新建 episodic_memories（ENABLE + FORCE RLS，tenant_isolation，授权 keeper_app）
  3. 新建 person_relations（ENABLE + FORCE RLS，tenant_isolation，授权 keeper_app）
  4. 新建 knowledge_docs 与 knowledge_chunks（均 ENABLE + FORCE RLS，vector(1024) + HNSW）
  5. tenant_quotas（0031 已建并启用 FORCE RLS）增 7 列 v1.2.0 计量/熔断配额字段
  6. 新建 usage_ledger（ENABLE + FORCE RLS，tenant_isolation，授权 keeper_app）
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 1024


def _grant_keeper_app(table: str) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'keeper_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO keeper_app;
            END IF;
        END$$;
        """
    )


def _enable_force_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table}
        USING (user_id = current_setting('app.user_id', true)::int)
        WITH CHECK (user_id = current_setting('app.user_id', true)::int)
        """
    )


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # 1. facts.superseded_by + index
    op.add_column(
        "facts",
        sa.Column(
            "superseded_by",
            sa.BigInteger(),
            sa.ForeignKey("facts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_facts_superseded_by", "facts", ["superseded_by"])

    # 2. episodic_memories (FORCE RLS)
    op.create_table(
        "episodic_memories",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "person_id",
            sa.Integer(),
            sa.ForeignKey("persons.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "key_topics",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("source_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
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
        sa.UniqueConstraint(
            "user_id",
            "person_id",
            "period_start",
            "period_end",
            name="uq_episodic_memories_period",
        ),
        sa.CheckConstraint("period_end >= period_start", name="ck_episodic_memories_period"),
        sa.CheckConstraint("source_count >= 0", name="ck_episodic_memories_source_count"),
    )
    op.create_index("ix_episodic_memories_user_id", "episodic_memories", ["user_id"])
    op.create_index(
        "ix_episodic_memories_person_period",
        "episodic_memories",
        ["person_id", "period_start", "period_end"],
    )
    _enable_force_rls("episodic_memories")
    _grant_keeper_app("episodic_memories")

    # 3. person_relations (FORCE RLS)
    op.create_table(
        "person_relations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_person_id",
            sa.Integer(),
            sa.ForeignKey("persons.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_person_id",
            sa.Integer(),
            sa.ForeignKey("persons.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("relation_type", sa.String(length=40), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("confidence", sa.Float(), nullable=False, server_default=sa.text("1.0")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "user_id",
            "source_person_id",
            "target_person_id",
            "relation_type",
            name="uq_person_relations_edge",
        ),
        sa.CheckConstraint(
            "source_person_id <> target_person_id",
            name="ck_person_relations_no_self",
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_person_relations_conf",
        ),
    )
    op.create_index(
        "ix_person_relations_source",
        "person_relations",
        ["user_id", "source_person_id"],
    )
    op.create_index(
        "ix_person_relations_target",
        "person_relations",
        ["user_id", "target_person_id"],
    )
    _enable_force_rls("person_relations")
    _grant_keeper_app("person_relations")

    # 4. knowledge_docs (FORCE RLS)
    op.create_table(
        "knowledge_docs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column(
            "doc_type",
            sa.String(length=24),
            nullable=False,
            server_default=sa.text("'markdown'"),
        ),
        sa.Column("source_filename", sa.String(length=255), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("byte_size", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'ready'"),
        ),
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
            "doc_type IN ('markdown', 'txt', 'csv', 'pdf')",
            name="ck_knowledge_docs_type",
        ),
        sa.CheckConstraint(
            "status IN ('processing', 'ready', 'failed')",
            name="ck_knowledge_docs_status",
        ),
        sa.CheckConstraint("chunk_count >= 0", name="ck_knowledge_docs_chunk_count"),
        sa.CheckConstraint("byte_size >= 0", name="ck_knowledge_docs_byte_size"),
    )
    op.create_index(
        "ix_knowledge_docs_user_created",
        "knowledge_docs",
        ["user_id", "created_at"],
    )
    _enable_force_rls("knowledge_docs")
    _grant_keeper_app("knowledge_docs")

    # 5. knowledge_chunks (FORCE RLS + pgvector 1024)
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "doc_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_docs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column(
            "heading_path",
            sa.String(length=500),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("doc_id", "chunk_index", name="uq_knowledge_chunks_doc_idx"),
        sa.CheckConstraint("chunk_index >= 0", name="ck_knowledge_chunks_index"),
    )
    op.execute(
        f"ALTER TABLE knowledge_chunks ALTER COLUMN embedding TYPE vector({EMBEDDING_DIM}) USING NULL"
    )
    op.create_index("ix_knowledge_chunks_user_doc", "knowledge_chunks", ["user_id", "doc_id"])
    op.create_index(
        "ix_knowledge_chunks_user_hash",
        "knowledge_chunks",
        ["user_id", "content_hash"],
    )
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_embedding ON knowledge_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )
    _enable_force_rls("knowledge_chunks")
    _grant_keeper_app("knowledge_chunks")

    # 6. tenant_quotas: 0031 已建并开启 FORCE RLS，增量扩展 v1.2.0 计量与熔断配置列
    op.add_column(
        "tenant_quotas",
        sa.Column(
            "daily_token_limit",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("500000"),
        ),
    )
    op.add_column(
        "tenant_quotas",
        sa.Column(
            "monthly_token_limit",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("10000000"),
        ),
    )
    op.add_column(
        "tenant_quotas",
        sa.Column(
            "daily_vision_limit",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("100"),
        ),
    )
    op.add_column(
        "tenant_quotas",
        sa.Column(
            "monthly_asr_seconds_limit",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("7200"),
        ),
    )
    op.add_column(
        "tenant_quotas",
        sa.Column(
            "kb_max_bytes",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("52428800"),
        ),
    )
    op.add_column(
        "tenant_quotas",
        sa.Column(
            "soft_warn_ratio",
            sa.Float(),
            nullable=False,
            server_default=sa.text("0.8"),
        ),
    )
    op.add_column(
        "tenant_quotas",
        sa.Column(
            "hard_stop_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.create_check_constraint("ck_tq_daily_token", "tenant_quotas", "daily_token_limit >= 0")
    op.create_check_constraint("ck_tq_monthly_token", "tenant_quotas", "monthly_token_limit >= 0")
    op.create_check_constraint("ck_tq_daily_vision", "tenant_quotas", "daily_vision_limit >= 0")
    op.create_check_constraint(
        "ck_tq_monthly_asr_sec", "tenant_quotas", "monthly_asr_seconds_limit >= 0"
    )
    op.create_check_constraint("ck_tq_kb_max_bytes", "tenant_quotas", "kb_max_bytes >= 0")
    op.create_check_constraint(
        "ck_tq_soft_warn_ratio",
        "tenant_quotas",
        "soft_warn_ratio > 0 AND soft_warn_ratio <= 1.0",
    )

    # 7. usage_ledger (FORCE RLS)
    op.create_table(
        "usage_ledger",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("metric_type", sa.String(length=40), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column(
            "cache_read_tokens",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "cost_yuan",
            sa.Numeric(12, 6),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("model_name", sa.String(length=80), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("amount >= 0", name="ck_usage_ledger_amount"),
        sa.CheckConstraint("cache_read_tokens >= 0", name="ck_usage_ledger_cache_tokens"),
        sa.CheckConstraint("cost_yuan >= 0", name="ck_usage_ledger_cost"),
    )
    op.create_index(
        "ix_usage_ledger_user_metric_created",
        "usage_ledger",
        ["user_id", "metric_type", "created_at"],
    )
    op.create_index("ix_usage_ledger_created", "usage_ledger", ["created_at"])
    _enable_force_rls("usage_ledger")
    _grant_keeper_app("usage_ledger")


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON usage_ledger")
    op.drop_index("ix_usage_ledger_created", table_name="usage_ledger")
    op.drop_index("ix_usage_ledger_user_metric_created", table_name="usage_ledger")
    op.drop_table("usage_ledger")

    op.drop_constraint("ck_tq_soft_warn_ratio", "tenant_quotas", type_="check")
    op.drop_constraint("ck_tq_kb_max_bytes", "tenant_quotas", type_="check")
    op.drop_constraint("ck_tq_monthly_asr_sec", "tenant_quotas", type_="check")
    op.drop_constraint("ck_tq_daily_vision", "tenant_quotas", type_="check")
    op.drop_constraint("ck_tq_monthly_token", "tenant_quotas", type_="check")
    op.drop_constraint("ck_tq_daily_token", "tenant_quotas", type_="check")
    op.drop_column("tenant_quotas", "hard_stop_enabled")
    op.drop_column("tenant_quotas", "soft_warn_ratio")
    op.drop_column("tenant_quotas", "kb_max_bytes")
    op.drop_column("tenant_quotas", "monthly_asr_seconds_limit")
    op.drop_column("tenant_quotas", "daily_vision_limit")
    op.drop_column("tenant_quotas", "monthly_token_limit")
    op.drop_column("tenant_quotas", "daily_token_limit")

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON knowledge_chunks")
    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_embedding")
    op.drop_index("ix_knowledge_chunks_user_hash", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_user_doc", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON knowledge_docs")
    op.drop_index("ix_knowledge_docs_user_created", table_name="knowledge_docs")
    op.drop_table("knowledge_docs")

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON person_relations")
    op.drop_index("ix_person_relations_target", table_name="person_relations")
    op.drop_index("ix_person_relations_source", table_name="person_relations")
    op.drop_table("person_relations")

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON episodic_memories")
    op.drop_index("ix_episodic_memories_person_period", table_name="episodic_memories")
    op.drop_index("ix_episodic_memories_user_id", table_name="episodic_memories")
    op.drop_table("episodic_memories")

    op.drop_index("ix_facts_superseded_by", table_name="facts")
    op.drop_column("facts", "superseded_by")
