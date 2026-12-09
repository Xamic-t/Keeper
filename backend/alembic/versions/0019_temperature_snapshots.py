"""关系温度快照表（v3.9，`ARCHITECTURE` §23.12 / `docs/03` §5.4）

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-09

- 新表 `temperature_snapshots`：五维分解 + 分数 + 趋势，`UNIQUE (person_id, day)` 保证
  调度器重跑当天不会多出一条。
- 冷启动（互动 < 2 次）`score` 为 NULL，不给编出来的分。
- `relationships.temp_score / temp_trend / temp_updated_at` 三个字段 V1 就预留了，
  本次不改结构，只开始实际写入。
"""

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE temperature_snapshots (
            id bigserial PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            person_id bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
            day date NOT NULL,
            score smallint,
            factors jsonb NOT NULL DEFAULT '{}'::jsonb,
            trend smallint,
            computed_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_temperature_person_day UNIQUE (person_id, day),
            CONSTRAINT ck_temperature_score
                CHECK (score IS NULL OR (score >= 0 AND score <= 100))
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_temperature_person_day ON temperature_snapshots (person_id, day DESC)"
    )
    op.execute(
        "CREATE INDEX ix_temperature_user_day ON temperature_snapshots (user_id, day DESC)"
    )
    op.execute("ALTER TABLE temperature_snapshots ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE temperature_snapshots FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON temperature_snapshots
            USING (user_id = current_setting('app.user_id')::bigint)
            WITH CHECK (user_id = current_setting('app.user_id')::bigint)
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON temperature_snapshots TO keeper_app"
    )
    op.execute("GRANT USAGE, SELECT ON SEQUENCE temperature_snapshots_id_seq TO keeper_app")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS temperature_snapshots")
