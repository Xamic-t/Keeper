"""新人待确认 + 事实三层预置（D-11 / D-28 合并迁移）

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-09

对应 `docs/29` D-11（用户 2026-12-08 拍板 B「加」）与 D-28（三层数据），
`ARCHITECTURE` v3.6 §23.6 / §23.7，`docs/06` §14.2。

**为什么两件事放一条迁移**：D-11 的 prompt 升级与 D-28 的 `layer` 决定合并成
一次 `v3_extract.md`（用户 2026-12-08 拍板「合并」），所以模型从这一版起就会
同时输出 `detected_name` 与 `layer`；字段必须同一批就位，否则新 prompt 无处落。

- `persons.status`：`pending`（AI 抽出来的新人，等人确认）/ `confirmed`（正式档案）。
  确认前不出现在人列表、档案页与助理找人结果里。
- `facts.layer`：`meta`（元数据）/ `behavior`（行为）/ `attitude`（态度）。
  态度层额外带 `captured_by`（ai_pending / manual / chat）与 `captured_at`。
"""

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # ① 新人待确认：存量人一律 confirmed（它们已经存在、已经在用）
    op.execute(
        "ALTER TABLE persons "
        "ADD COLUMN status text NOT NULL DEFAULT 'confirmed', "
        "ADD COLUMN detected_name_confidence real"
    )
    op.execute(
        "ALTER TABLE persons ADD CONSTRAINT ck_person_status "
        "CHECK (status IN ('pending', 'confirmed'))"
    )
    op.execute("CREATE INDEX ix_person_user_status ON persons (user_id, status)")

    # ② 事实三层：存量事实按 category 推断 layer，避免全变 null
    op.execute(
        "ALTER TABLE facts "
        "ADD COLUMN layer text, "
        "ADD COLUMN captured_by text, "
        "ADD COLUMN captured_at timestamptz"
    )
    op.execute(
        """
        UPDATE facts SET layer = CASE
            WHEN category IN ('permanent', 'structure', 'taboo') THEN 'meta'
            WHEN category IN ('preference', 'situation', 'mood') THEN 'behavior'
            ELSE NULL
        END
        """
    )
    op.execute(
        "ALTER TABLE facts ADD CONSTRAINT ck_fact_layer "
        "CHECK (layer IS NULL OR layer IN ('meta', 'behavior', 'attitude'))"
    )
    op.execute(
        "ALTER TABLE facts ADD CONSTRAINT ck_fact_captured_by "
        "CHECK (captured_by IS NULL OR captured_by IN ('ai_pending', 'manual', 'chat'))"
    )
    op.execute("CREATE INDEX ix_fact_person_layer ON facts (person_id, layer)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_fact_person_layer")
    op.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS ck_fact_captured_by")
    op.execute("ALTER TABLE facts DROP CONSTRAINT IF EXISTS ck_fact_layer")
    op.execute("ALTER TABLE facts DROP COLUMN IF EXISTS captured_at")
    op.execute("ALTER TABLE facts DROP COLUMN IF EXISTS captured_by")
    op.execute("ALTER TABLE facts DROP COLUMN IF EXISTS layer")
    op.execute("DROP INDEX IF EXISTS ix_person_user_status")
    op.execute("ALTER TABLE persons DROP CONSTRAINT IF EXISTS ck_person_status")
    op.execute("ALTER TABLE persons DROP COLUMN IF EXISTS detected_name_confidence")
    op.execute("ALTER TABLE persons DROP COLUMN IF EXISTS status")
