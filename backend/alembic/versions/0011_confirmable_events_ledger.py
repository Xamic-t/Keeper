"""events / ledger 加待确认态（D-16 · P0 红线）

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-08

对应 `docs/29` D-16（用户 2026-12-08 拍板 A）、`ARCHITECTURE` v3.6 §23.1、`docs/06` v1.3。

**为什么要改**：抽取链路里 facts 写 `pending` 进确认队列，但 events / ledger 没有任何
待确认态；而 `reminder` 会扫所有 `is_done=false` 的事件生成推送 ——
**抽错一个生日就等于给用户发一条假提醒**，直接违反「生日、金额这类抽错代价高的字段
不能抽完直接落库」。

**怎么改**：两张表各加 `status`（pending/confirmed/rejected）+ `confirmed_at`。
存量行一律 `confirmed`（它们已经参与过提醒，不能突然消失），之后抽取只写 `pending`。

**查询侧配套**（不在迁移里，见各 service）：提醒、日历、今日、时间线、往来列表、
助理快照**全部加 `status='confirmed'` 过滤**。
"""

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    for table in ("events", "ledger"):
        op.execute(
            f"ALTER TABLE {table} "
            "ADD COLUMN status text NOT NULL DEFAULT 'confirmed', "
            "ADD COLUMN confirmed_at timestamptz"
        )
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_status "
            "CHECK (status IN ('pending', 'confirmed', 'rejected'))"
        )
        op.execute(f"CREATE INDEX ix_{table}_user_status ON {table} (user_id, status)")


def downgrade() -> None:
    for table in ("events", "ledger"):
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_user_status")
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_status")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS confirmed_at")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS status")
