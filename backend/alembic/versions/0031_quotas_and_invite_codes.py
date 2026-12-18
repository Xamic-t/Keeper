"""v1.5.0 Day 8: tenant_quotas, ai_usage_daily (with FORCE RLS), invite_codes, audit actions.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenant_quotas",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "plan_tier",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'standard'"),
        ),
        sa.Column(
            "daily_extract_limit", sa.Integer(), nullable=False, server_default=sa.text("100")
        ),
        sa.Column(
            "monthly_extract_limit", sa.Integer(), nullable=False, server_default=sa.text("1500")
        ),
        sa.Column("daily_chat_limit", sa.Integer(), nullable=False, server_default=sa.text("150")),
        sa.Column(
            "monthly_chat_limit", sa.Integer(), nullable=False, server_default=sa.text("3000")
        ),
        sa.Column("daily_asr_limit", sa.Integer(), nullable=False, server_default=sa.text("30")),
        sa.Column(
            "monthly_asr_limit", sa.Integer(), nullable=False, server_default=sa.text("500")
        ),
        sa.Column(
            "monthly_asr_minutes_limit",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("120"),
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
        sa.UniqueConstraint("user_id", name="uq_tenant_quotas_user"),
        sa.CheckConstraint(
            "plan_tier IN ('trial', 'standard', 'pro', 'unlimited')",
            name="ck_tenant_quotas_tier",
        ),
        sa.CheckConstraint("daily_extract_limit >= 0", name="ck_tq_daily_extract"),
        sa.CheckConstraint("monthly_extract_limit >= 0", name="ck_tq_monthly_extract"),
        sa.CheckConstraint("daily_chat_limit >= 0", name="ck_tq_daily_chat"),
        sa.CheckConstraint("monthly_chat_limit >= 0", name="ck_tq_monthly_chat"),
        sa.CheckConstraint("daily_asr_limit >= 0", name="ck_tq_daily_asr"),
        sa.CheckConstraint("monthly_asr_limit >= 0", name="ck_tq_monthly_asr"),
        sa.CheckConstraint("monthly_asr_minutes_limit >= 0", name="ck_tq_monthly_asr_min"),
    )
    op.create_index("ix_tenant_quotas_user_id", "tenant_quotas", ["user_id"])

    op.create_table(
        "ai_usage_daily",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("usage_date", sa.Date(), nullable=False),
        sa.Column("extract_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("chat_turns", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("asr_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("asr_seconds", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("user_id", "usage_date", name="uq_ai_usage_daily_user_date"),
        sa.CheckConstraint("extract_count >= 0", name="ck_aud_extract_count"),
        sa.CheckConstraint("chat_turns >= 0", name="ck_aud_chat_turns"),
        sa.CheckConstraint("asr_count >= 0", name="ck_aud_asr_count"),
        sa.CheckConstraint("asr_seconds >= 0", name="ck_aud_asr_seconds"),
    )
    op.create_index("ix_ai_usage_daily_user_id", "ai_usage_daily", ["user_id"])
    op.create_index("ix_ai_usage_daily_user_date", "ai_usage_daily", ["user_id", "usage_date"])

    op.create_table(
        "invite_codes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column(
            "plan_tier",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'standard'"),
        ),
        sa.Column("note", sa.String(length=120), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "used_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("code", name="uq_invite_codes_code"),
        sa.CheckConstraint(
            "plan_tier IN ('trial', 'standard', 'pro')",
            name="ck_invite_codes_tier",
        ),
    )
    op.create_index("ix_invite_codes_code", "invite_codes", ["code"], unique=True)
    op.create_index("ix_invite_codes_created_at", "invite_codes", ["created_at"])

    for tbl in ("tenant_quotas", "ai_usage_daily"):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {tbl}
            USING (user_id = current_setting('app.user_id', true)::int)
            WITH CHECK (user_id = current_setting('app.user_id', true)::int)
            """
        )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'keeper_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE tenant_quotas TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE tenant_quotas_id_seq TO keeper_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ai_usage_daily TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE ai_usage_daily_id_seq TO keeper_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE invite_codes TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE invite_codes_id_seq TO keeper_app;
            END IF;
        END$$;
        """
    )

    op.drop_constraint("ck_admin_audit_action", "admin_audit_logs", type_="check")
    op.create_check_constraint(
        "ck_admin_audit_action",
        "admin_audit_logs",
        "action IN ('create_user', 'disable_user', 'enable_user', "
        "'reset_password', 'update_role', 'update_user', 'retry_failed_jobs', "
        "'create_invite', 'revoke_invite', 'update_quota')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_admin_audit_action", "admin_audit_logs", type_="check")
    op.create_check_constraint(
        "ck_admin_audit_action",
        "admin_audit_logs",
        "action IN ('create_user', 'disable_user', 'enable_user', "
        "'reset_password', 'update_role', 'update_user', 'retry_failed_jobs')",
    )
    for tbl in ("ai_usage_daily", "tenant_quotas"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}")
    op.drop_index("ix_invite_codes_created_at", table_name="invite_codes")
    op.drop_index("ix_invite_codes_code", table_name="invite_codes")
    op.drop_table("invite_codes")
    op.drop_index("ix_ai_usage_daily_user_date", table_name="ai_usage_daily")
    op.drop_index("ix_ai_usage_daily_user_id", table_name="ai_usage_daily")
    op.drop_table("ai_usage_daily")
    op.drop_index("ix_tenant_quotas_user_id", table_name="tenant_quotas")
    op.drop_table("tenant_quotas")
