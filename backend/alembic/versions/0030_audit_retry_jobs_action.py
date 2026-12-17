"""Sprint 6 (v1.3.0): allow retry_failed_jobs in admin_audit_logs.action check constraint.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_admin_audit_action", "admin_audit_logs", type_="check")
    op.create_check_constraint(
        "ck_admin_audit_action",
        "admin_audit_logs",
        "action IN ('create_user', 'disable_user', 'enable_user', "
        "'reset_password', 'update_role', 'update_user', 'retry_failed_jobs')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_admin_audit_action", "admin_audit_logs", type_="check")
    op.create_check_constraint(
        "ck_admin_audit_action",
        "admin_audit_logs",
        "action IN ('create_user', 'disable_user', 'enable_user', "
        "'reset_password', 'update_role', 'update_user')",
    )
