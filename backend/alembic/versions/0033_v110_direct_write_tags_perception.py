"""v1.1.0 Phase 1: persona_tags, direct-write revocation, scene_role/ends_at, perception_states.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-24

对应文档：docs/技术架构/数据库设计.md v1.9 (§5.3 / §5.7 / §5.9 / §5.10 / §16.1)
变更内容：
  1. persons 新增 persona_tags jsonb NOT NULL DEFAULT '[]'::jsonb + GIN 索引 (jsonb_path_ops)
  2. facts 新增 extraction_log_id / scene_role / ends_at，ck_fact_status 扩 'revoked'，ck_fact_captured_by 扩 'ai_auto'，加 ck_fact_scene_role 与部分索引
  3. events / ledger 新增 extraction_log_id，status CHECK 扩 'revoked' 与部分索引
  4. 新建 perception_states（ENABLE + FORCE RLS，tenant_isolation USING/WITH CHECK，授权 keeper_app）
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. persons.persona_tags + GIN(jsonb_path_ops)
    op.add_column(
        "persons",
        sa.Column(
            "persona_tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.execute(
        "CREATE INDEX ix_persons_persona_tags_gin ON persons "
        "USING gin (persona_tags jsonb_path_ops)"
    )

    # 2. facts 增量列 + status/scene_role 约束 + 部分索引
    op.add_column(
        "facts",
        sa.Column(
            "extraction_log_id",
            sa.Integer(),
            sa.ForeignKey("extraction_logs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column("facts", sa.Column("scene_role", sa.String(length=24), nullable=True))
    op.add_column("facts", sa.Column("ends_at", sa.Date(), nullable=True))
    op.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS ck_fact_status")
    op.create_check_constraint(
        "ck_fact_status",
        "facts",
        "status IN ('pending', 'confirmed', 'rejected', 'revoked')",
    )
    op.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS ck_fact_captured_by")
    op.create_check_constraint(
        "ck_fact_captured_by",
        "facts",
        "captured_by IS NULL OR captured_by IN ('ai_auto', 'ai_pending', 'manual', 'chat')",
    )
    op.create_check_constraint(
        "ck_fact_scene_role",
        "facts",
        "scene_role IS NULL OR scene_role IN "
        "('emotional_care', 'busy_hold', 'advice_seek', 'social_opening', 'none')",
    )
    op.execute(
        "CREATE INDEX ix_facts_extraction_log_id ON facts (extraction_log_id) "
        "WHERE extraction_log_id IS NOT NULL"
    )

    # 3. events & ledger 增量列 + status 约束 + 部分索引
    op.add_column(
        "events",
        sa.Column(
            "extraction_log_id",
            sa.Integer(),
            sa.ForeignKey("extraction_logs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.execute("ALTER TABLE events DROP CONSTRAINT IF EXISTS ck_events_status")
    op.execute("ALTER TABLE events DROP CONSTRAINT IF EXISTS ck_event_status")
    op.create_check_constraint(
        "ck_events_status",
        "events",
        "status IN ('pending', 'confirmed', 'rejected', 'revoked')",
    )
    op.execute(
        "CREATE INDEX ix_events_extraction_log_id ON events (extraction_log_id) "
        "WHERE extraction_log_id IS NOT NULL"
    )

    op.add_column(
        "ledger",
        sa.Column(
            "extraction_log_id",
            sa.Integer(),
            sa.ForeignKey("extraction_logs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.execute("ALTER TABLE ledger DROP CONSTRAINT IF EXISTS ck_ledger_status")
    op.create_check_constraint(
        "ck_ledger_status",
        "ledger",
        "status IN ('pending', 'confirmed', 'rejected', 'revoked')",
    )
    op.execute(
        "CREATE INDEX ix_ledger_extraction_log_id ON ledger (extraction_log_id) "
        "WHERE extraction_log_id IS NOT NULL"
    )

    # 4. 新建 perception_states（RLS + FORCE RLS + WITH CHECK + GRANT keeper_app）
    op.create_table(
        "perception_states",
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
        sa.Column(
            "state",
            sa.String(length=24),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column(
            "source_fact_id",
            sa.Integer(),
            sa.ForeignKey("facts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reason_code", sa.String(length=40), nullable=True),
        sa.Column("recheck_on", sa.Date(), nullable=True),
        sa.Column(
            "ignore_streak",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("cooldown_until", sa.Date(), nullable=True),
        sa.Column("last_notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_responded_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint("person_id", name="uq_perception_states_person"),
        sa.CheckConstraint(
            "state IN ('active', 'silent_watch', 'cooldown', 'expired')",
            name="ck_perception_states_state",
        ),
        sa.CheckConstraint("ignore_streak >= 0", name="ck_perception_states_ignore_streak"),
    )
    op.create_index(
        "ix_perception_states_user_recheck",
        "perception_states",
        ["user_id", "state", "recheck_on"],
    )
    op.execute("ALTER TABLE perception_states ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE perception_states FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON perception_states
        USING (user_id = current_setting('app.user_id', true)::int)
        WITH CHECK (user_id = current_setting('app.user_id', true)::int)
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'keeper_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE perception_states TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE perception_states_id_seq TO keeper_app;
            END IF;
        END$$;
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON perception_states")
    op.drop_index("ix_perception_states_user_recheck", table_name="perception_states")
    op.drop_table("perception_states")

    op.execute("DROP INDEX IF EXISTS ix_ledger_extraction_log_id")
    op.execute("ALTER TABLE ledger DROP CONSTRAINT IF EXISTS ck_ledger_status")
    op.create_check_constraint(
        "ck_ledger_status",
        "ledger",
        "status IN ('pending', 'confirmed', 'rejected')",
    )
    op.drop_column("ledger", "extraction_log_id")

    op.execute("DROP INDEX IF EXISTS ix_events_extraction_log_id")
    op.execute("ALTER TABLE events DROP CONSTRAINT IF EXISTS ck_events_status")
    op.create_check_constraint(
        "ck_events_status",
        "events",
        "status IN ('pending', 'confirmed', 'rejected')",
    )
    op.drop_column("events", "extraction_log_id")

    op.execute("DROP INDEX IF EXISTS ix_facts_extraction_log_id")
    op.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS ck_fact_scene_role")
    op.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS ck_fact_captured_by")
    op.create_check_constraint(
        "ck_fact_captured_by",
        "facts",
        "captured_by IS NULL OR captured_by IN ('ai_pending', 'manual', 'chat')",
    )
    op.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS ck_fact_status")
    op.create_check_constraint(
        "ck_fact_status",
        "facts",
        "status IN ('pending', 'confirmed', 'rejected')",
    )
    op.drop_column("facts", "ends_at")
    op.drop_column("facts", "scene_role")
    op.drop_column("facts", "extraction_log_id")

    op.execute("DROP INDEX IF EXISTS ix_persons_persona_tags_gin")
    op.drop_column("persons", "persona_tags")
