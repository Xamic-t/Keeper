"""M5: sync_devices table with ENABLE + FORCE RLS and keeper_app grants.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sync_devices",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("token_prefix", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column(
            "sync_scope",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'core_only'"),
        ),
        sa.Column(
            "auto_discover_new",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_stats", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "sync_scope IN ('core_only', 'all')",
            name="ck_sync_devices_scope",
        ),
    )
    op.create_index(
        "ix_sync_devices_user_active",
        "sync_devices",
        ["user_id", "revoked_at"],
    )

    op.execute("ALTER TABLE sync_devices ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE sync_devices FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON sync_devices
        USING (user_id = current_setting('app.user_id', true)::int)
        WITH CHECK (user_id = current_setting('app.user_id', true)::int)
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'keeper_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE sync_devices TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE sync_devices_id_seq TO keeper_app;
            END IF;
        END$$;
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON sync_devices")
    op.drop_index("ix_sync_devices_user_active", table_name="sync_devices")
    op.drop_table("sync_devices")
