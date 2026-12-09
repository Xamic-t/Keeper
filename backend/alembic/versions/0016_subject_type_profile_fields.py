"""主体类型 + 自定义字段（D-27 / D-29）

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-09

对应 `docs/29` D-27 A / D-29 A，`ARCHITECTURE` v3.6 §23.6，`docs/06` §14.2。

- `persons.subject_type`：个人 / 企业客户 / 终端用户 / 决策团队（默认 personal，
  存量人一律 personal —— 它们是按「私域关系」建的）。
- `persons.profile`：自定义字段的值（JSONB）。**固定字段 + 自定义属性**双层，
  定义在 `profile_fields`，值在这里。
- `profile_fields`：每用户一套定义；≤30 个启用字段、必填 ≤5、**停用不删除**。
"""

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE persons "
        "ADD COLUMN subject_type text NOT NULL DEFAULT 'personal', "
        "ADD COLUMN profile jsonb NOT NULL DEFAULT '{}'::jsonb"
    )
    op.execute(
        "ALTER TABLE persons ADD CONSTRAINT ck_person_subject_type "
        "CHECK (subject_type IN ('personal', 'company', 'end_user', 'decision_team'))"
    )

    op.execute(
        """
        CREATE TABLE profile_fields (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            key text NOT NULL,
            label text NOT NULL,
            type text NOT NULL,
            options jsonb NOT NULL DEFAULT '[]'::jsonb,
            layer text NOT NULL DEFAULT 'meta',
            subject_type text,
            required boolean NOT NULL DEFAULT false,
            is_active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_profile_field_type CHECK (
                type IN ('text', 'number', 'date', 'select', 'multi_select', 'bool')
            ),
            CONSTRAINT ck_profile_field_layer CHECK (layer IN ('meta', 'behavior', 'attitude')),
            CONSTRAINT ck_profile_field_subject CHECK (
                subject_type IS NULL
                OR subject_type IN ('personal', 'company', 'end_user', 'decision_team')
            ),
            CONSTRAINT uq_profile_field_user_key UNIQUE (user_id, key)
        )
        """
    )
    op.execute("CREATE INDEX ix_profile_field_user ON profile_fields (user_id, is_active)")
    op.execute("ALTER TABLE profile_fields ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE profile_fields FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON profile_fields
            USING (user_id = current_setting('app.user_id')::bigint)
            WITH CHECK (user_id = current_setting('app.user_id')::bigint)
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON profile_fields TO keeper_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE profile_fields_id_seq TO keeper_app")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS profile_fields")
    op.execute("ALTER TABLE persons DROP CONSTRAINT IF EXISTS ck_person_subject_type")
    op.execute("ALTER TABLE persons DROP COLUMN IF EXISTS profile")
    op.execute("ALTER TABLE persons DROP COLUMN IF EXISTS subject_type")
