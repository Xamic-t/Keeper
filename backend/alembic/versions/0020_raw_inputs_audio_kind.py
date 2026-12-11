"""raw_inputs.kind 增加 audio（批次 5 · 语音输入，`ARCHITECTURE` §23.14）

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-11

- 放开 `ck_raw_kind` 约束：`kind IN ('screenshot', 'text', 'audio')`。
- 转写文本复写进既有 `raw_text` 列、音频路径复用 `file_path`、去重复用 `file_hash`，
  不新增冗余表与冗余列。
"""

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE raw_inputs DROP CONSTRAINT IF EXISTS ck_raw_kind")
    op.execute(
        "ALTER TABLE raw_inputs ADD CONSTRAINT ck_raw_kind "
        "CHECK (kind IN ('screenshot', 'text', 'audio'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE raw_inputs DROP CONSTRAINT IF EXISTS ck_raw_kind")
    op.execute(
        "ALTER TABLE raw_inputs ADD CONSTRAINT ck_raw_kind "
        "CHECK (kind IN ('screenshot', 'text'))"
    )
