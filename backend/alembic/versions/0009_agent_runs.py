"""助理运行审计：agent_runs 表 + RLS

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-05

对应文档：docs/06 §5.17、ARCHITECTURE 19.3 / 19.7.12、docs/38 T7

为什么现在建：Harness 常驻进程上线后，"这句话为什么答成这样"只能翻应用日志——
日志会滚、不带结构、也没法按用户/耗时/工具序列查。这张表是 V2 已规划的
`agent_runs`（§19.3 第三张表），不引入新依赖、不改交互、不需要用户拍板。

三件事，缺一不可（和 0007 / 0008 完全同一套）：
  1. 建表（channel / status 的 CHECK、run_id 唯一、user_id 外键级联）
  2. **ENABLE + FORCE RLS + USING/WITH CHECK**——审计表带用户原文，漏了就是全库越权读
  3. 给 keeper_app 授权（新表默认没权限，应用会直接 500）

token 三列可空：dsh sdk 目前不回传用量，没数据就留 NULL，不填 0 假装统计到了。

downgrade 直接删表：这张表只有运行记录，删掉不影响任何业务数据。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=128), nullable=True),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("user_text", sa.Text(), nullable=False),
        sa.Column("assistant_text", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "tool_calls",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("tool_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "channel IN ('harness', 'native')", name="ck_agent_run_channel"
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'degraded', 'failed')", name="ck_agent_run_status"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_agent_runs_run_id"),
    )
    op.create_index("ix_agent_runs_user_id", "agent_runs", ["user_id"])
    op.create_index(
        "ix_agent_runs_user_started", "agent_runs", ["user_id", "started_at"]
    )

    op.execute("ALTER TABLE agent_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON agent_runs
            USING (user_id = current_setting('app.user_id')::bigint)
            WITH CHECK (user_id = current_setting('app.user_id')::bigint)
        """
    )

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON agent_runs TO keeper_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE agent_runs_id_seq TO keeper_app")


def downgrade() -> None:
    op.drop_index("ix_agent_runs_user_started", table_name="agent_runs")
    op.drop_index("ix_agent_runs_user_id", table_name="agent_runs")
    op.drop_table("agent_runs")
