"""v1.1.0 Phase 2: Data Hub, Support Access, Eval Platform v3.0.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-24

对应文档：docs/技术架构/数据库设计.md v1.9 (§5.17 / §14.1 / §16.2)
变更内容：
  1. agent_runs 增 4 列：cache_read_tokens / llm_steps / first_step_ms / stop_reason
  2. admin_audit_logs.ck_admin_audit_action 扩 'support_inspect'
  3. 新建 2 张 RLS 表（ENABLE + FORCE RLS，tenant_isolation USING/WITH CHECK，授权 keeper_app）：
     telemetry_daily_rollups, support_access_grants
  4. 新建 5 张 RLS_EXEMPT 表（授权 keeper_app）：
     eval_datasets, eval_cases, eval_runs, eval_case_results, eval_bad_case_reports
     （eval_bad_case_reports 严禁存原始 user_id，仅存不可逆 reporter_hash + expires_at 30d TTL）
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_AUDIT_ACTIONS = (
    "action IN ('create_user', 'disable_user', 'enable_user', "
    "'reset_password', 'update_role', 'update_user', 'retry_failed_jobs', "
    "'create_invite', 'revoke_invite', 'update_quota')"
)
_NEW_AUDIT_ACTIONS = (
    "action IN ('create_user', 'disable_user', 'enable_user', "
    "'reset_password', 'update_role', 'update_user', 'retry_failed_jobs', "
    "'create_invite', 'revoke_invite', 'update_quota', 'support_inspect')"
)
_SUITES_CHECK = "suite IN ('harness', 'rag', 'extract', 'recommend', 'perception')"


def _grant_keeper_app(table: str) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'keeper_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO keeper_app;
                GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO keeper_app;
            END IF;
        END$$;
        """
    )


def _enable_force_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table}
        USING (user_id = current_setting('app.user_id', true)::int)
        WITH CHECK (user_id = current_setting('app.user_id', true)::int)
        """
    )


def upgrade() -> None:
    # 1. agent_runs 增量 4 列
    op.add_column("agent_runs", sa.Column("cache_read_tokens", sa.Integer(), nullable=True))
    op.add_column("agent_runs", sa.Column("llm_steps", sa.Integer(), nullable=True))
    op.add_column("agent_runs", sa.Column("first_step_ms", sa.Integer(), nullable=True))
    op.add_column("agent_runs", sa.Column("stop_reason", sa.String(length=32), nullable=True))

    # 2. admin_audit_logs.ck_admin_audit_action 扩 'support_inspect'
    op.execute("ALTER TABLE admin_audit_logs DROP CONSTRAINT IF EXISTS ck_admin_audit_action")
    op.create_check_constraint("ck_admin_audit_action", "admin_audit_logs", _NEW_AUDIT_ACTIONS)

    # 3. RLS 表 ①: telemetry_daily_rollups
    op.create_table(
        "telemetry_daily_rollups",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rollup_date", sa.Date(), nullable=False),
        sa.Column("channel", sa.String(length=24), nullable=False),
        sa.Column(
            "prompt_version",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("model", sa.String(length=64), nullable=False, server_default=sa.text("''")),
        sa.Column("run_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("ok_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("degraded_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("accepted_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("edited_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rejected_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("revoked_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_read_tokens", sa.BigInteger(), nullable=True),
        sa.Column("avg_latency_ms", sa.Integer(), nullable=True),
        sa.Column("p95_latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "extra_metrics",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "user_id",
            "rollup_date",
            "channel",
            "prompt_version",
            "model",
            name="uq_telemetry_rollups_key",
        ),
        sa.CheckConstraint(
            "channel IN ('harness', 'native', 'extract', 'rag', 'recommend')",
            name="ck_telemetry_rollups_channel",
        ),
        sa.CheckConstraint(
            "run_count >= 0 AND ok_count >= 0 AND degraded_count >= 0 AND failed_count >= 0 "
            "AND accepted_count >= 0 AND edited_count >= 0 AND rejected_count >= 0 "
            "AND revoked_count >= 0",
            name="ck_telemetry_rollups_counts_nonneg",
        ),
    )
    op.execute(
        "CREATE INDEX ix_telemetry_rollups_user_date "
        "ON telemetry_daily_rollups (user_id, rollup_date DESC)"
    )
    _enable_force_rls("telemetry_daily_rollups")
    _grant_keeper_app("telemetry_daily_rollups")

    # 4. RLS 表 ②: support_access_grants
    op.create_table(
        "support_access_grants",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "scope",
            sa.String(length=40),
            nullable=False,
            server_default=sa.text("'diagnostics_readonly'"),
        ),
        sa.Column("note", sa.String(length=160), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_inspected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_inspected_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "scope IN ('diagnostics_readonly')",
            name="ck_support_grants_scope",
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name="ck_support_grants_expires_after_created",
        ),
    )
    op.execute(
        "CREATE INDEX ix_support_grants_user_active "
        "ON support_access_grants (user_id, expires_at DESC)"
    )
    _enable_force_rls("support_access_grants")
    _grant_keeper_app("support_access_grants")

    # 5. RLS_EXEMPT 表 ③: eval_datasets
    op.create_table(
        "eval_datasets",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("suite", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("version", sa.String(length=20), nullable=False),
        sa.Column(
            "kind",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'regression'"),
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("suite", "name", "version", name="uq_eval_datasets_key"),
        sa.CheckConstraint(_SUITES_CHECK, name="ck_eval_datasets_suite"),
        sa.CheckConstraint(
            "kind IN ('regression', 'capability')",
            name="ck_eval_datasets_kind",
        ),
    )
    _grant_keeper_app("eval_datasets")

    # 6. RLS_EXEMPT 表 ④: eval_cases
    op.create_table(
        "eval_cases",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "dataset_id",
            sa.Integer(),
            sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column(
            "tags",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "fixture_seed",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("input_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("assertions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("judge_rubric", sa.Text(), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.UniqueConstraint("dataset_id", "case_code", name="uq_eval_cases_dataset_code"),
    )
    op.create_index("ix_eval_cases_dataset_active", "eval_cases", ["dataset_id", "is_active"])
    _grant_keeper_app("eval_cases")

    # 7. RLS_EXEMPT 表 ⑤: eval_runs
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "dataset_id",
            sa.Integer(),
            sa.ForeignKey("eval_datasets.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("suite", sa.String(length=32), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("external_run_id", sa.String(length=128), nullable=True),
        sa.Column("git_commit", sa.String(length=40), nullable=True),
        sa.Column("config_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "summary_metrics",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "signoff_status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("signoff_note", sa.Text(), nullable=True),
        sa.Column(
            "signed_off_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("signed_off_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("external_run_id", name="uq_eval_runs_external_run_id"),
        sa.CheckConstraint(_SUITES_CHECK, name="ck_eval_runs_suite"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')",
            name="ck_eval_runs_status",
        ),
        sa.CheckConstraint(
            "signoff_status IN ('pending', 'approved', 'rejected')",
            name="ck_eval_runs_signoff_status",
        ),
    )
    op.execute(
        "CREATE INDEX ix_eval_runs_suite_created ON eval_runs (suite, created_at DESC)"
    )
    _grant_keeper_app("eval_runs")

    # 8. RLS_EXEMPT 表 ⑥: eval_case_results
    op.create_table(
        "eval_case_results",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "run_id",
            sa.Integer(),
            sa.ForeignKey("eval_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "case_id",
            sa.Integer(),
            sa.ForeignKey("eval_cases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_code", sa.String(length=64), nullable=False),
        sa.Column("trial_index", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column(
            "code_scores",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("judge_score", sa.Float(), nullable=True),
        sa.Column("judge_reason", sa.Text(), nullable=True),
        sa.Column(
            "transcript",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "outcome_diff",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("tokens_used", sa.Integer(), nullable=True),
        sa.UniqueConstraint("run_id", "case_id", "trial_index", name="uq_eval_case_results_key"),
        sa.CheckConstraint("trial_index >= 1", name="ck_eval_case_results_trial_pos"),
        sa.CheckConstraint("latency_ms >= 0", name="ck_eval_case_results_latency_nonneg"),
    )
    op.create_index("ix_eval_case_results_run_code", "eval_case_results", ["run_id", "case_code"])
    _grant_keeper_app("eval_case_results")

    # 9. RLS_EXEMPT 表 ⑦: eval_bad_case_reports（严禁存原始 user_id，仅存 reporter_hash + 30d TTL）
    op.create_table(
        "eval_bad_case_reports",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("reporter_hash", sa.String(length=64), nullable=False),
        sa.Column("source_channel", sa.String(length=24), nullable=False),
        sa.Column("feedback_type", sa.String(length=32), nullable=False),
        sa.Column("redacted_input", sa.Text(), nullable=False),
        sa.Column(
            "redacted_output",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "tool_trace_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'new'"),
        ),
        sa.Column(
            "promoted_case_id",
            sa.Integer(),
            sa.ForeignKey("eval_cases.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "source_channel IN ('assistant', 'extract', 'recommend', 'reminder')",
            name="ck_eval_bad_cases_channel",
        ),
        sa.CheckConstraint(
            "feedback_type IN ('off_topic', 'missed_profile', 'hallucination', "
            "'taboo_hit', 'wrong_action', 'other')",
            name="ck_eval_bad_cases_feedback_type",
        ),
        sa.CheckConstraint(
            "status IN ('new', 'promoted', 'ignored')",
            name="ck_eval_bad_cases_status",
        ),
    )
    op.execute(
        "CREATE INDEX ix_eval_bad_cases_status_created "
        "ON eval_bad_case_reports (status, created_at DESC)"
    )
    op.create_index("ix_eval_bad_cases_expires_at", "eval_bad_case_reports", ["expires_at"])
    _grant_keeper_app("eval_bad_case_reports")


def downgrade() -> None:
    op.drop_index("ix_eval_bad_cases_expires_at", table_name="eval_bad_case_reports")
    op.execute("DROP INDEX IF EXISTS ix_eval_bad_cases_status_created")
    op.drop_table("eval_bad_case_reports")

    op.drop_index("ix_eval_case_results_run_code", table_name="eval_case_results")
    op.drop_table("eval_case_results")

    op.execute("DROP INDEX IF EXISTS ix_eval_runs_suite_created")
    op.drop_table("eval_runs")

    op.drop_index("ix_eval_cases_dataset_active", table_name="eval_cases")
    op.drop_table("eval_cases")

    op.drop_table("eval_datasets")

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON support_access_grants")
    op.execute("DROP INDEX IF EXISTS ix_support_grants_user_active")
    op.drop_table("support_access_grants")

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON telemetry_daily_rollups")
    op.execute("DROP INDEX IF EXISTS ix_telemetry_rollups_user_date")
    op.drop_table("telemetry_daily_rollups")

    op.execute("ALTER TABLE admin_audit_logs DROP CONSTRAINT IF EXISTS ck_admin_audit_action")
    op.create_check_constraint("ck_admin_audit_action", "admin_audit_logs", _OLD_AUDIT_ACTIONS)

    op.drop_column("agent_runs", "stop_reason")
    op.drop_column("agent_runs", "first_step_ms")
    op.drop_column("agent_runs", "llm_steps")
    op.drop_column("agent_runs", "cache_read_tokens")
