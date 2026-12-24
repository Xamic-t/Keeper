"""评测中台 v3.0 五张全局无隐私表（v1.1.0 · 迁移 0034，RLS_EXEMPT）。

对应文档：docs/技术架构/数据库设计.md v1.9 §16.2
注意：eval_bad_case_reports 严禁存原始 user_id，仅存不可逆 reporter_hash 与 30d TTL expires_at。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlmodel import Field, SQLModel

_SUITES_CHECK = "suite IN ('harness', 'rag', 'extract', 'recommend', 'perception')"


class EvalDataset(SQLModel, table=True):
    """评测数据集元信息。"""

    __tablename__ = "eval_datasets"
    __table_args__ = (
        UniqueConstraint("suite", "name", "version", name="uq_eval_datasets_key"),
        CheckConstraint(_SUITES_CHECK, name="ck_eval_datasets_suite"),
        CheckConstraint("kind IN ('regression', 'capability')", name="ck_eval_datasets_kind"),
    )

    id: int | None = Field(default=None, primary_key=True)
    suite: str = Field(sa_column=Column(String(32), nullable=False))
    name: str = Field(sa_column=Column(String(80), nullable=False))
    version: str = Field(sa_column=Column(String(20), nullable=False))
    kind: str = Field(
        default="regression",
        sa_column=Column(String(20), nullable=False, server_default=text("'regression'")),
    )
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class EvalCase(SQLModel, table=True):
    """黄金测试用例。"""

    __tablename__ = "eval_cases"
    __table_args__ = (
        UniqueConstraint("dataset_id", "case_code", name="uq_eval_cases_dataset_code"),
        Index("ix_eval_cases_dataset_active", "dataset_id", "is_active"),
    )

    id: int | None = Field(default=None, primary_key=True)
    dataset_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False
        )
    )
    case_code: str = Field(sa_column=Column(String(64), nullable=False))
    title: str = Field(sa_column=Column(String(120), nullable=False))
    tags: list[str] = Field(
        default_factory=list,
        sa_column=Column(ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")),
    )
    fixture_seed: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    input_payload: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    assertions: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    judge_rubric: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    is_active: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default=text("true")),
    )


class EvalRun(SQLModel, table=True):
    """不可变离线实验快照（含 HITL 人工签核字段）。"""

    __tablename__ = "eval_runs"
    __table_args__ = (
        UniqueConstraint("external_run_id", name="uq_eval_runs_external_run_id"),
        CheckConstraint(_SUITES_CHECK, name="ck_eval_runs_suite"),
        CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')",
            name="ck_eval_runs_status",
        ),
        CheckConstraint(
            "signoff_status IN ('pending', 'approved', 'rejected')",
            name="ck_eval_runs_signoff_status",
        ),
        Index("ix_eval_runs_suite_created", "suite", text("created_at DESC")),
    )

    id: int | None = Field(default=None, primary_key=True)
    dataset_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("eval_datasets.id", ondelete="RESTRICT"), nullable=False
        )
    )
    suite: str = Field(sa_column=Column(String(32), nullable=False))
    label: str = Field(sa_column=Column(String(100), nullable=False))
    external_run_id: str | None = Field(
        default=None, sa_column=Column(String(128), nullable=True)
    )
    git_commit: str | None = Field(default=None, sa_column=Column(String(40), nullable=True))
    config_snapshot: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    status: str = Field(
        default="pending",
        sa_column=Column(String(20), nullable=False, server_default=text("'pending'")),
    )
    summary_metrics: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    signoff_status: str = Field(
        default="pending",
        sa_column=Column(String(20), nullable=False, server_default=text("'pending'")),
    )
    signoff_note: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    signed_off_by: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    signed_off_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    error_msg: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    started_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    finished_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class EvalCaseResult(SQLModel, table=True):
    """单用例评分与轨迹明细。"""

    __tablename__ = "eval_case_results"
    __table_args__ = (
        UniqueConstraint("run_id", "case_id", "trial_index", name="uq_eval_case_results_key"),
        CheckConstraint("trial_index >= 1", name="ck_eval_case_results_trial_pos"),
        CheckConstraint("latency_ms >= 0", name="ck_eval_case_results_latency_nonneg"),
        Index("ix_eval_case_results_run_code", "run_id", "case_code"),
    )

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(
        sa_column=Column(Integer, ForeignKey("eval_runs.id", ondelete="CASCADE"), nullable=False)
    )
    case_id: int = Field(
        sa_column=Column(Integer, ForeignKey("eval_cases.id", ondelete="CASCADE"), nullable=False)
    )
    case_code: str = Field(sa_column=Column(String(64), nullable=False))
    trial_index: int = Field(
        default=1, sa_column=Column(Integer, nullable=False, server_default=text("1"))
    )
    passed: bool = Field(sa_column=Column(Boolean, nullable=False))
    code_scores: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    judge_score: float | None = Field(default=None, sa_column=Column(Float, nullable=True))
    judge_reason: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    transcript: list[dict[str, Any]] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    outcome_diff: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    latency_ms: int = Field(
        default=0, sa_column=Column(Integer, nullable=False, server_default=text("0"))
    )
    tokens_used: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))


class EvalBadCaseReport(SQLModel, table=True):
    """脱敏线上 Bad Case 候选池（零原始 user_id，附带 30d TTL）。"""

    __tablename__ = "eval_bad_case_reports"
    __table_args__ = (
        CheckConstraint(
            "source_channel IN ('assistant', 'extract', 'recommend', 'reminder')",
            name="ck_eval_bad_cases_channel",
        ),
        CheckConstraint(
            "feedback_type IN ('off_topic', 'missed_profile', 'hallucination', "
            "'taboo_hit', 'wrong_action', 'other')",
            name="ck_eval_bad_cases_feedback_type",
        ),
        CheckConstraint(
            "status IN ('new', 'promoted', 'ignored')",
            name="ck_eval_bad_cases_status",
        ),
        Index("ix_eval_bad_cases_status_created", "status", text("created_at DESC")),
        Index("ix_eval_bad_cases_expires_at", "expires_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    reporter_hash: str = Field(sa_column=Column(String(64), nullable=False))
    source_channel: str = Field(sa_column=Column(String(24), nullable=False))
    feedback_type: str = Field(sa_column=Column(String(32), nullable=False))
    redacted_input: str = Field(sa_column=Column(Text, nullable=False))
    redacted_output: str = Field(
        default="", sa_column=Column(Text, nullable=False, server_default=text("''"))
    )
    note: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    tool_trace_summary: list[dict[str, Any]] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    )
    prompt_version: str | None = Field(default=None, sa_column=Column(String(32), nullable=True))
    model: str | None = Field(default=None, sa_column=Column(String(64), nullable=True))
    status: str = Field(
        default="new",
        sa_column=Column(String(20), nullable=False, server_default=text("'new'")),
    )
    promoted_case_id: int | None = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("eval_cases.id", ondelete="SET NULL"), nullable=True),
    )
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
