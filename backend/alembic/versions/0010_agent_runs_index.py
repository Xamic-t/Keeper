"""agent_runs 索引修正：按 started_at DESC，删冗余单列索引

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-06

对应 `docs/40` L2。0009 建了 `(user_id, started_at)` 复合索引 + 一个冗余的
`user_id` 单列索引，且复合索引是升序；而这张表唯一的高频查询是
「按用户翻最近几轮」（ORDER BY started_at DESC）。

**为什么不直接改 0009**：迁移一旦应用就不该再改（部署过的库不会重跑），
改文件只会让「新库」和「老库」不一致。用一条新迁移把两处都修正。
"""

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.drop_index("ix_agent_runs_user_id", table_name="agent_runs")
    op.drop_index("ix_agent_runs_user_started", table_name="agent_runs")
    op.execute(
        "CREATE INDEX ix_agent_runs_user_started "
        "ON agent_runs (user_id, started_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_agent_runs_user_started")
    op.create_index("ix_agent_runs_user_started", "agent_runs", ["user_id", "started_at"])
    op.create_index("ix_agent_runs_user_id", "agent_runs", ["user_id"])
