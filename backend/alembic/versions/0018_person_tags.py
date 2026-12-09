"""标签分两类（v3.8，`docs/50` C1/C2/D4/D6）：人设标签 + 事实派生标签

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-09

对应 `docs/50` 第 3 轮、`ARCHITECTURE` v3.8 §23.11、`docs/06` §5.8.1。

- 新表 `person_tags`：人工维护的人设标签（角色/职业/年龄段/财富层级/自定义），
  可置顶；同人同标签唯一；每人 ≤20（服务层拦）。
- 派生收紧：删掉存量 `key='situation'` 的派生标签——短期状态不该升格成标签，
  代码侧 `derive_tags` 同步只从 `structure` / `preference` 派生。
"""

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE person_tags (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            person_id bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
            label text NOT NULL,
            category text NOT NULL DEFAULT 'custom',
            is_pinned boolean NOT NULL DEFAULT false,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_person_tag_label UNIQUE (person_id, label),
            CONSTRAINT ck_person_tag_category
                CHECK (category IN ('role', 'career', 'age', 'wealth', 'custom'))
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_person_tags_user_person "
        "ON person_tags (user_id, person_id, is_pinned DESC, created_at)"
    )
    op.execute("ALTER TABLE person_tags ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE person_tags FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON person_tags
            USING (user_id = current_setting('app.user_id')::bigint)
            WITH CHECK (user_id = current_setting('app.user_id')::bigint)
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON person_tags TO keeper_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE person_tags_id_seq TO keeper_app")

    # 短期状态不再当标签：「最近睡得晚」这类挂在人列表上会误导用户
    op.execute("DELETE FROM tags WHERE key = 'situation'")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS person_tags")
    # 删掉的 situation 标签是派生数据，重建时会自动重新派生，这里不需要恢复
