"""admin_audit_logs：管理员操作审计（D-8 B）

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-08

对应 `docs/29` D-8（用户 2026-12-08 拍板 B）、`ARCHITECTURE` v3.6 §23.5、`docs/06` §14.1。

**为什么要这张表**：现在只有账号级 `last_login_at`，谁在什么时候禁用了谁、
重置了谁的密码，**没有任何记录**。`detail` 只放结构化摘要，绝不记密码 / 令牌。
"""

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE admin_audit_logs (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            actor_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            action text NOT NULL,
            target_id bigint REFERENCES users(id) ON DELETE SET NULL,
            detail jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_admin_audit_action CHECK (
                action IN ('create_user', 'disable_user', 'enable_user',
                           'reset_password', 'update_role', 'update_user')
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_admin_audit_user_time ON admin_audit_logs (user_id, created_at)"
    )
    op.execute("ALTER TABLE admin_audit_logs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE admin_audit_logs FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON admin_audit_logs
            USING (user_id = current_setting('app.user_id')::bigint)
            WITH CHECK (user_id = current_setting('app.user_id')::bigint)
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON admin_audit_logs TO keeper_app"
    )
    op.execute("GRANT USAGE, SELECT ON SEQUENCE admin_audit_logs_id_seq TO keeper_app")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS admin_audit_logs")
