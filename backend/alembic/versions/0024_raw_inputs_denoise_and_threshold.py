"""Batch M2：raw_inputs 新增降噪状态/指纹/来源通道，users 新增小额往来阈值（docs/67 §4、docs/06 §5.5）

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-13

- `raw_inputs.denoise_status`：`none` / `skipped_noise` / `extracted_empty` / `extracted`
- `raw_inputs.sync_fingerprint` + 部分唯一索引 `uq_raw_user_sync_fp (user_id, sync_fingerprint)`
- `raw_inputs.source_channel`：`web` / `pc_sync`
- `users.small_ledger_threshold`：默认 200.00，用于日常零散小额碎账降噪分层
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "raw_inputs",
        sa.Column(
            "denoise_status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'none'"),
        ),
    )
    op.add_column(
        "raw_inputs",
        sa.Column("sync_fingerprint", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "raw_inputs",
        sa.Column(
            "source_channel",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'web'"),
        ),
    )
    op.create_check_constraint(
        "ck_raw_denoise_status",
        "raw_inputs",
        "denoise_status IN ('none', 'skipped_noise', 'extracted_empty', 'extracted')",
    )
    op.create_check_constraint(
        "ck_raw_source_channel",
        "raw_inputs",
        "source_channel IN ('web', 'pc_sync')",
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_raw_user_sync_fp "
        "ON raw_inputs (user_id, sync_fingerprint) "
        "WHERE sync_fingerprint IS NOT NULL"
    )

    op.add_column(
        "users",
        sa.Column(
            "small_ledger_threshold",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
            server_default=sa.text("200"),
        ),
    )
    op.create_check_constraint(
        "ck_users_small_ledger_threshold",
        "users",
        "small_ledger_threshold >= 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_users_small_ledger_threshold", "users", type_="check")
    op.drop_column("users", "small_ledger_threshold")
    op.execute("DROP INDEX IF EXISTS uq_raw_user_sync_fp")
    op.drop_constraint("ck_raw_source_channel", "raw_inputs", type_="check")
    op.drop_constraint("ck_raw_denoise_status", "raw_inputs", type_="check")
    op.drop_column("raw_inputs", "source_channel")
    op.drop_column("raw_inputs", "sync_fingerprint")
    op.drop_column("raw_inputs", "denoise_status")
