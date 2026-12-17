"""Sprint 6 (v1.3.0): background_jobs table with SKIP LOCKED indexes, FORCE RLS, and keeper_app grants.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "background_jobs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("dedup_key", sa.String(length=120), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column(
            "run_after",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "kind IN ('extract', 'extract_batch', 'summary_refresh', 'preference_refresh')",
            name="ck_bg_jobs_kind",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')",
            name="ck_bg_jobs_status",
        ),
    )
    op.create_index("ix_bg_jobs_claim", "background_jobs", ["status", "run_after", "id"])
    op.create_index("ix_bg_jobs_user_status", "background_jobs", ["user_id", "status"])
    op.create_index(
        "uq_bg_jobs_active_dedup",
        "background_jobs",
        ["user_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL AND status IN ('pending', 'running')"),
    )

    op.execute("ALTER TABLE background_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE background_jobs FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON background_jobs
        USING (user_id = current_setting('app.user_id', true)::int)
        WITH CHECK (user_id = current_setting('app.user_id', true)::int)
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'keeper_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE background_jobs TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE background_jobs_id_seq TO keeper_app;
            END IF;
        END$$;
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON background_jobs")
    op.drop_index("uq_bg_jobs_active_dedup", table_name="background_jobs")
    op.drop_index("ix_bg_jobs_user_status", table_name="background_jobs")
    op.drop_index("ix_bg_jobs_claim", table_name="background_jobs")
    op.drop_table("background_jobs")
