"""待办模板 + 提醒策略（docs/50 B2 / E2 / E3）

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-09

对应 `docs/50` 第 2 轮、`ARCHITECTURE` v3.8 §23.10、`docs/06` §5.12 / §5.12.1 / §5.12.2。

- `todos.remind_policy` / `remind_offsets`：提醒频率与提前天数（`{3,0}` = 提前 3 天 + 当天）。
- `todo_templates`：把硬编码的 3 条每日模板变成用户可编辑的数据，**停用不删除**。
- `todo_reminders`：把「哪天提醒过哪条待办」落库，推送幂等靠
  `UNIQUE (user_id, todo_id, remind_on)`，不靠应用层先查后插。

存量用户播种：迁移里对每个已有 `users` 行插 3 条模板——
否则上线后打开今日页，老的固定 3 条会突然消失。
"""

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | None = None
depends_on: str | None = None

_RLS_TABLES = ("todo_templates", "todo_reminders")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE todos "
        "ADD COLUMN remind_policy text NOT NULL DEFAULT 'once', "
        "ADD COLUMN remind_offsets int[] NOT NULL DEFAULT '{0}'::int[]"
    )
    op.execute(
        "ALTER TABLE todos ADD CONSTRAINT ck_todo_remind_policy "
        "CHECK (remind_policy IN ('none', 'once', 'daily', 'weekly', 'custom'))"
    )

    op.execute(
        """
        CREATE TABLE todo_templates (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title text NOT NULL,
            detail text,
            position int NOT NULL DEFAULT 0,
            is_active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_todo_template_position CHECK (position >= 0)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_todo_templates_user_active_pos "
        "ON todo_templates (user_id, is_active, position)"
    )

    op.execute(
        """
        CREATE TABLE todo_reminders (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            todo_id bigint NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
            remind_on date NOT NULL,
            offset_days int NOT NULL,
            status text NOT NULL DEFAULT 'pending',
            sent_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_todo_reminder_day UNIQUE (user_id, todo_id, remind_on),
            CONSTRAINT ck_todo_reminder_status
                CHECK (status IN ('pending', 'sent', 'skipped'))
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_todo_reminders_user_day "
        "ON todo_reminders (user_id, remind_on, status)"
    )
    op.execute("CREATE INDEX ix_todo_reminders_todo ON todo_reminders (todo_id)")

    # 存量用户播种默认 3 条模板（与旧 DAILY_TEMPLATE 完全一致）
    op.execute(
        """
        INSERT INTO todo_templates (user_id, title, detail, position, is_active)
        SELECT u.id, v.title, v.detail, v.position, true
        FROM users u
        CROSS JOIN (VALUES
            ('复盘今日数据', '看一遍今天的互动量、涨粉、成交', 0),
            ('回复私信', '把还没回的私信清一遍，别过夜', 1),
            ('更新哥姐动态', '有没有该记的新情况，随手投喂', 2)
        ) AS v(title, detail, position)
        WHERE NOT EXISTS (
            SELECT 1 FROM todo_templates t WHERE t.user_id = u.id
        )
        """
    )

    for table in _RLS_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
                USING (user_id = current_setting('app.user_id')::bigint)
                WITH CHECK (user_id = current_setting('app.user_id')::bigint)
            """
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO keeper_app")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO keeper_app")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS todo_reminders")
    op.execute("DROP TABLE IF EXISTS todo_templates")
    op.execute("ALTER TABLE todos DROP CONSTRAINT IF EXISTS ck_todo_remind_policy")
    op.execute("ALTER TABLE todos DROP COLUMN IF EXISTS remind_offsets")
    op.execute("ALTER TABLE todos DROP COLUMN IF EXISTS remind_policy")
