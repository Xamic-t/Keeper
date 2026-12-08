"""todos 加 (user_id, source, source_id) 唯一约束（D-18 A②）

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-08

对应 `docs/29` D-18（用户 2026-12-08 拍板 A）、`ARCHITECTURE` v3.6 §23.4、`docs/06` v1.3。

**为什么要改**：`to_todo`（提醒转待办）靠应用层「先查后插」防重复，手机连点两下
就转出两条。项目既有纪律是「幂等靠唯一约束，不靠应用层判断」。

**存量数据怎么办**：加约束前先把已经重复的行清掉——每组 `(user_id, source, source_id)`
只保留 `id` 最小的一条，其余置 `status='dropped'`（不物理删，保留痕迹）。
`source_id IS NULL` 的行不参与唯一性比较（Postgres 默认 NULL 不相等），手工待办不受影响。
"""

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | None = None
depends_on: str | None = None

CONSTRAINT = "uq_todo_user_source"


def upgrade() -> None:
    # 先把存量重复行置 dropped，否则加唯一约束会直接失败
    op.execute(
        """
        UPDATE todos
        SET status = 'dropped'
        WHERE source_id IS NOT NULL
          AND status <> 'dropped'
          AND id NOT IN (
            SELECT MIN(id) FROM todos
            WHERE source_id IS NOT NULL
            GROUP BY user_id, source, source_id
          )
        """
    )
    op.execute(
        f"ALTER TABLE todos ADD CONSTRAINT {CONSTRAINT} "
        "UNIQUE (user_id, source, source_id)"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE todos DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
