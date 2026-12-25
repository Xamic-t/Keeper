"""实时计量与租户配额熔断引擎（v1.2.0）。

定位：纯企业级 AI 资源计量与运行配额治理基础设施（零商业定价/套餐推销逻辑）。

红线纪律：
  1. 绝不 import fastapi；
  2. 所有业务表查询不写 `where user_id`，隔离由 PostgreSQL RLS + `db.scoped_session` 强制执行；
  3. 跨租户 `/admin` 汇总严格逐用户开 `scoped_session(user_id)`，零 RLS 旁路；
  4. 日志中严禁打印用户名或业务原文，仅允许 `user_id`、指标类型与数值。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db import SessionLocal, scoped_session
from app.models.user import User

try:
    from app.models.knowledge_base import KnowledgeDoc as KnowledgeDocModel
except ImportError:  # pragma: no cover - 并行分支尚未合入 models/knowledge_base.py 时的类型兜底
    KnowledgeDocModel = None  # type: ignore[assignment]

try:
    from app.models.metering import TenantQuota as MeteringQuotaModel
    from app.models.metering import UsageLedger as UsageLedgerModel
except ImportError:  # pragma: no cover - 并行分支尚未合入 models/metering.py 时的类型兜底
    MeteringQuotaModel = None  # type: ignore[assignment]
    UsageLedgerModel = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

MetricType = Literal["tokens", "vision", "asr_seconds", "kb_bytes"]

VALID_METRIC_TYPES: frozenset[str] = frozenset({"tokens", "vision", "asr_seconds", "kb_bytes"})

# 默认企业运行配额上限（与 0037 迁移及 TenantQuota 模型默认值严格一致，非商业套餐）
DEFAULT_DAILY_TOKEN_LIMIT = 500_000
DEFAULT_MONTHLY_TOKEN_LIMIT = 10_000_000
DEFAULT_DAILY_VISION_LIMIT = 100
DEFAULT_MONTHLY_ASR_SECONDS_LIMIT = 7_200
DEFAULT_KB_MAX_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_SOFT_WARN_RATIO = 0.80
DEFAULT_HARD_STOP_ENABLED = True

_METRIC_LABELS: dict[str, str] = {
    "tokens": "Token 算力",
    "vision": "多模态识图",
    "asr_seconds": "语音转写时长",
    "kb_bytes": "私有知识库存储",
}


@dataclass(slots=True)
class QuotaConfigSnapshot:
    """租户配额阈值快照（兼容 ORM 模型与单测 duck-typed 对象）。"""

    user_id: int
    daily_token_limit: int = DEFAULT_DAILY_TOKEN_LIMIT
    monthly_token_limit: int = DEFAULT_MONTHLY_TOKEN_LIMIT
    daily_vision_limit: int = DEFAULT_DAILY_VISION_LIMIT
    monthly_asr_seconds_limit: int = DEFAULT_MONTHLY_ASR_SECONDS_LIMIT
    kb_max_bytes: int = DEFAULT_KB_MAX_BYTES
    soft_warn_ratio: float = DEFAULT_SOFT_WARN_RATIO
    hard_stop_enabled: bool = DEFAULT_HARD_STOP_ENABLED
    updated_at: datetime | None = None

    @classmethod
    def from_obj(cls, obj: Any, *, user_id: int) -> QuotaConfigSnapshot:
        if isinstance(obj, cls):
            return obj
        return cls(
            user_id=int(getattr(obj, "user_id", user_id) or user_id),
            daily_token_limit=int(
                getattr(obj, "daily_token_limit", DEFAULT_DAILY_TOKEN_LIMIT) or 0
            ),
            monthly_token_limit=int(
                getattr(obj, "monthly_token_limit", DEFAULT_MONTHLY_TOKEN_LIMIT) or 0
            ),
            daily_vision_limit=int(
                getattr(obj, "daily_vision_limit", DEFAULT_DAILY_VISION_LIMIT) or 0
            ),
            monthly_asr_seconds_limit=int(
                getattr(obj, "monthly_asr_seconds_limit", DEFAULT_MONTHLY_ASR_SECONDS_LIMIT) or 0
            ),
            kb_max_bytes=int(getattr(obj, "kb_max_bytes", DEFAULT_KB_MAX_BYTES) or 0),
            soft_warn_ratio=float(getattr(obj, "soft_warn_ratio", DEFAULT_SOFT_WARN_RATIO)),
            hard_stop_enabled=bool(getattr(obj, "hard_stop_enabled", DEFAULT_HARD_STOP_ENABLED)),
            updated_at=getattr(obj, "updated_at", None),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "daily_token_limit": self.daily_token_limit,
            "monthly_token_limit": self.monthly_token_limit,
            "daily_vision_limit": self.daily_vision_limit,
            "monthly_asr_seconds_limit": self.monthly_asr_seconds_limit,
            "kb_max_bytes": self.kb_max_bytes,
            "soft_warn_ratio": round(self.soft_warn_ratio, 4),
            "hard_stop_enabled": self.hard_stop_enabled,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


@dataclass(slots=True)
class SlidingWindowUsage:
    """滑动时间窗用量聚合（近 24h / 近 30d + 累计知识库占用）。"""

    daily_tokens: int = 0
    monthly_tokens: int = 0
    daily_vision: int = 0
    monthly_vision: int = 0
    daily_asr_seconds: int = 0
    monthly_asr_seconds: int = 0
    kb_bytes: int = 0
    cache_read_tokens: int = 0
    cost_yuan: float = 0.0


def _ratio(used: int, limit: int) -> float:
    if limit <= 0:
        return 1.0 if used > 0 else 0.0
    return round(used / limit, 4)


def _metric_summary(used: int, limit: int, soft_warn_ratio: float) -> dict[str, Any]:
    r = _ratio(used, limit)
    return {
        "used": used,
        "limit": limit,
        "remaining": max(0, limit - used),
        "ratio": r,
        "soft_warn": limit > 0 and r >= soft_warn_ratio,
        "exceeded": used >= limit if limit > 0 else used > 0,
    }


def evaluate_quota_status(
    quota: QuotaConfigSnapshot,
    usage: SlidingWindowUsage,
) -> dict[str, Any]:
    """根据配额阈值与滑动窗用量计算各维度占比、软预警与健康状态。"""
    warn_r = max(0.05, min(1.0, float(quota.soft_warn_ratio)))
    metrics = {
        "daily_tokens": _metric_summary(usage.daily_tokens, quota.daily_token_limit, warn_r),
        "monthly_tokens": _metric_summary(usage.monthly_tokens, quota.monthly_token_limit, warn_r),
        "daily_vision": _metric_summary(usage.daily_vision, quota.daily_vision_limit, warn_r),
        "monthly_asr_seconds": _metric_summary(
            usage.monthly_asr_seconds, quota.monthly_asr_seconds_limit, warn_r
        ),
        "kb_bytes": _metric_summary(usage.kb_bytes, quota.kb_max_bytes, warn_r),
    }

    warnings: list[str] = []
    checks: tuple[tuple[str, str], ...] = (
        ("daily_tokens", "24h Token 算力"),
        ("monthly_tokens", "30d Token 算力"),
        ("daily_vision", "24h 多模态识图"),
        ("monthly_asr_seconds", "30d 语音转写时长"),
        ("kb_bytes", "私有知识库存储"),
    )
    for key, label in checks:
        block = metrics[key]
        if block["exceeded"]:
            warnings.append(f"{label}已达上限（{block['used']}/{block['limit']}）")
        elif block["soft_warn"]:
            pct = int(round(block["ratio"] * 100))
            warnings.append(f"{label}已使用 {pct}%（{block['used']}/{block['limit']}）")

    max_ratio = max((m["ratio"] for m in metrics.values()), default=0.0)
    if any(m["exceeded"] for m in metrics.values()):
        status = "exceeded" if quota.hard_stop_enabled else "warning"
    elif any(m["soft_warn"] for m in metrics.values()):
        status = "warning"
    else:
        status = "normal"

    cache_hit_rate = (
        round(min(1.0, usage.cache_read_tokens / usage.monthly_tokens), 4)
        if usage.monthly_tokens > 0
        else 0.0
    )
    unit_cost = (
        round((usage.cost_yuan / usage.monthly_tokens) * 1000.0, 6)
        if usage.monthly_tokens > 0
        else 0.0
    )

    return {
        "status": status,
        "max_ratio": max_ratio,
        "soft_warn_ratio": round(warn_r, 4),
        "hard_stop_enabled": quota.hard_stop_enabled,
        "metrics": metrics,
        "warnings": warnings,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_hit_rate": cache_hit_rate,
        "cost_yuan": round(usage.cost_yuan, 6),
        "unit_cost_per_1k_tokens": unit_cost,
        "quota": quota.to_dict(),
    }


def check_quota_gate(
    quota: QuotaConfigSnapshot,
    usage: SlidingWindowUsage,
    *,
    metric_type: str,
    amount: int,
) -> tuple[str | None, float]:
    """在写入用量前执行软预警 / 硬熔断检查。

    返回 `(soft_warning, projected_max_ratio)`；
    当 `hard_stop_enabled=True` 且预计占比 >= 1.0 时抛出 429 `QUOTA_EXCEEDED`。
    """
    if amount <= 0:
        return None, 0.0

    warn_r = max(0.05, min(1.0, float(quota.soft_warn_ratio)))
    checks: list[tuple[str, int, int]] = []
    if metric_type == "tokens":
        checks.append(("24h", usage.daily_tokens + amount, quota.daily_token_limit))
        checks.append(("30d", usage.monthly_tokens + amount, quota.monthly_token_limit))
    elif metric_type == "vision":
        checks.append(("24h", usage.daily_vision + amount, quota.daily_vision_limit))
    elif metric_type == "asr_seconds":
        checks.append(("30d", usage.monthly_asr_seconds + amount, quota.monthly_asr_seconds_limit))
    elif metric_type == "kb_bytes":
        checks.append(("total", usage.kb_bytes + amount, quota.kb_max_bytes))

    label = _METRIC_LABELS.get(metric_type, metric_type)
    projected_max = 0.0
    warning: str | None = None

    for scope, projected, limit in checks:
        ratio = _ratio(projected, limit)
        projected_max = max(projected_max, ratio)
        # 统一零上限语义：limit == 0 时任何正向增量均视为超额（与 _metric_summary 一致）
        if projected > limit:
            if quota.hard_stop_enabled:
                logger.info(
                    "metering hard stop user_id=%s metric=%s scope=%s projected=%s limit=%s",
                    quota.user_id,
                    metric_type,
                    scope,
                    projected,
                    limit,
                )
                raise AppError(
                    ErrorCode.QUOTA_EXCEEDED,
                    (
                        f"{scope} {label}配额已触达硬熔断上限（{projected}/{limit}），"
                        "请等待滑动窗恢复或联系管理员调整配额。"
                    ),
                    status_code=429,
                    detail={
                        "metric_type": metric_type,
                        "scope": scope,
                        "projected": projected,
                        "limit": limit,
                        "hard_stop_enabled": True,
                    },
                )
            warning = (
                f"{scope} {label}已超配额阈值（{projected}/{limit}），当前处于软限流观察模式。"
            )
        elif limit > 0 and ratio >= warn_r and warning is None:
            pct = min(100, int(round(ratio * 100)))
            warning = f"{scope} {label}已使用 {pct}%（{projected}/{limit}），接近配额阈值。"

    return warning, projected_max


def _require_models() -> tuple[Any, Any]:
    if MeteringQuotaModel is None or UsageLedgerModel is None:
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            "计量数据模型尚未就绪，请先合入并执行 0037 数据库迁移",
            status_code=500,
        )
    return MeteringQuotaModel, UsageLedgerModel


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, Decimal):
        return float(val)
    return float(val)


async def ensure_metering_quota(
    session: AsyncSession,
    *,
    user_id: int,
    quota_model: Any | None = None,
    for_update: bool = False,
) -> Any:
    """获取当前 RLS 会话下的租户配额行，不存在时按默认阈值懒初始化（不写 where user_id）。

    `for_update=True` 时执行 `SELECT ... FOR UPDATE` 串行化并发配额校验与扣减。
    """
    model = quota_model or _require_models()[0]
    stmt = select(model).limit(1)
    if for_update:
        stmt = stmt.with_for_update()
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        return existing

    insert_stmt = (
        pg_insert(model)
        .values(
            user_id=user_id,
            daily_token_limit=DEFAULT_DAILY_TOKEN_LIMIT,
            monthly_token_limit=DEFAULT_MONTHLY_TOKEN_LIMIT,
            daily_vision_limit=DEFAULT_DAILY_VISION_LIMIT,
            monthly_asr_seconds_limit=DEFAULT_MONTHLY_ASR_SECONDS_LIMIT,
            kb_max_bytes=DEFAULT_KB_MAX_BYTES,
            soft_warn_ratio=DEFAULT_SOFT_WARN_RATIO,
            hard_stop_enabled=DEFAULT_HARD_STOP_ENABLED,
        )
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    await session.execute(insert_stmt)
    await session.flush()
    retry_stmt = select(model).limit(1)
    if for_update:
        retry_stmt = retry_stmt.with_for_update()
    return (await session.execute(retry_stmt)).scalar_one()


async def aggregate_sliding_window(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    window_hours: int = 24,
    month_days: int = 30,
    ledger_model: Any | None = None,
    kb_doc_model: Any | None = None,
) -> tuple[SlidingWindowUsage, list[dict[str, Any]]]:
    """聚合当前 RLS 租户在滑动 24h / 30d 时间窗内的用量与全时段知识库存储（零 where user_id）。"""
    model = ledger_model or _require_models()[1]
    ref_now = now or datetime.now(UTC)
    since_daily = ref_now - timedelta(hours=window_hours)
    since_monthly = ref_now - timedelta(days=month_days)

    rows = list(
        (
            await session.execute(
                select(model).where(model.created_at >= since_monthly)
            )
        ).scalars()
    )

    usage = SlidingWindowUsage()
    model_buckets: dict[str, dict[str, Any]] = {}

    for row in rows:
        mtype = str(getattr(row, "metric_type", "") or "")
        amt = int(getattr(row, "amount", 0) or 0)
        cached = int(getattr(row, "cache_read_tokens", 0) or 0)
        cost = _to_float(getattr(row, "cost_yuan", 0.0))
        created_at = getattr(row, "created_at", ref_now)
        if created_at is not None and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        in_daily = created_at is not None and created_at >= since_daily

        usage.cost_yuan += cost
        usage.cache_read_tokens += max(0, cached)

        if mtype == "tokens":
            usage.monthly_tokens += amt
            if in_daily:
                usage.daily_tokens += amt
            mname = str(getattr(row, "model_name", None) or "unknown")
            bucket = model_buckets.setdefault(
                mname,
                {"model_name": mname, "tokens": 0, "cache_read_tokens": 0, "cost_yuan": 0.0},
            )
            bucket["tokens"] += amt
            bucket["cache_read_tokens"] += max(0, cached)
            bucket["cost_yuan"] += cost
        elif mtype == "vision":
            usage.monthly_vision += amt
            if in_daily:
                usage.daily_vision += amt
        elif mtype == "asr_seconds":
            usage.monthly_asr_seconds += amt
            if in_daily:
                usage.daily_asr_seconds += amt

    # kb_bytes 为全量存量占用：直接汇总 knowledge_docs.byte_size（不按 30d 滑动窗截断）
    doc_model = kb_doc_model if kb_doc_model is not None else (
        KnowledgeDocModel if ledger_model is None else None
    )
    if doc_model is not None:
        kb_sum = (
            await session.execute(select(func.coalesce(func.sum(doc_model.byte_size), 0)))
        ).scalar()
        usage.kb_bytes = max(0, int(kb_sum or 0))
    else:
        # 仅离线单测传入 duck-typed ledger_model 且未传 kb_doc_model 时兜底：全时段查账本
        all_kb_rows = list(
            (await session.execute(select(model).where(model.metric_type == "kb_bytes"))).scalars()
        )
        usage.kb_bytes = max(0, sum(int(getattr(r, "amount", 0) or 0) for r in all_kb_rows))

    model_dist = sorted(model_buckets.values(), key=lambda x: (-x["tokens"], x["model_name"]))
    for entry in model_dist:
        entry["cost_yuan"] = round(entry["cost_yuan"], 6)
        entry["cache_hit_rate"] = (
            round(min(1.0, entry["cache_read_tokens"] / entry["tokens"]), 4)
            if entry["tokens"] > 0
            else 0.0
        )
    return usage, model_dist


async def get_window_usage(
    session: AsyncSession,
    *,
    user_id: int,
    now: datetime | None = None,
    window_hours: int = 24,
    month_days: int = 30,
    quota_model: Any | None = None,
    ledger_model: Any | None = None,
    kb_doc_model: Any | None = None,
) -> dict[str, Any]:
    """查询当前租户的滑动窗口实时用量、配额占比、缓存命中率与单位成本。"""
    ref_now = now or datetime.now(UTC)
    quota_row = await ensure_metering_quota(session, user_id=user_id, quota_model=quota_model)
    quota = QuotaConfigSnapshot.from_obj(quota_row, user_id=user_id)
    usage, model_dist = await aggregate_sliding_window(
        session,
        now=ref_now,
        window_hours=window_hours,
        month_days=month_days,
        ledger_model=ledger_model,
        kb_doc_model=kb_doc_model,
    )
    summary = evaluate_quota_status(quota, usage)
    summary["window_hours"] = window_hours
    summary["month_days"] = month_days
    summary["as_of"] = ref_now.isoformat()
    summary["model_distribution"] = model_dist
    return summary


async def record_usage(
    session: AsyncSession,
    *,
    user_id: int,
    metric_type: str,
    amount: int,
    cache_read_tokens: int = 0,
    cost_yuan: float = 0.0,
    model_name: str | None = None,
    meta: dict[str, Any] | None = None,
    enforce_quota: bool = True,
    commit: bool = False,
    now: datetime | None = None,
    quota_model: Any | None = None,
    ledger_model: Any | None = None,
    kb_doc_model: Any | None = None,
) -> dict[str, Any]:
    """原子记录一次 AI / 存储用量，并按配置触发软预警或 429 硬熔断。"""
    normalized_type = (metric_type or "").strip().lower()
    if normalized_type not in VALID_METRIC_TYPES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"不支持的计量指标类型：{metric_type}",
            status_code=400,
        )
    if amount < 0:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "计量数量不能为负数",
            status_code=400,
        )

    ref_now = now or datetime.now(UTC)
    q_model = quota_model or _require_models()[0]
    l_model = ledger_model or _require_models()[1]

    # 先对 tenant_quotas 加 FOR UPDATE 行锁，消除并发校验/写入导致的超配额竞态
    quota_row = await ensure_metering_quota(
        session,
        user_id=user_id,
        quota_model=q_model,
        for_update=True,
    )
    quota = QuotaConfigSnapshot.from_obj(quota_row, user_id=user_id)
    usage, _ = await aggregate_sliding_window(
        session,
        now=ref_now,
        ledger_model=l_model,
        kb_doc_model=kb_doc_model,
    )

    soft_warning: str | None = None
    projected_ratio = 0.0
    if enforce_quota and amount > 0:
        soft_warning, projected_ratio = check_quota_gate(
            quota,
            usage,
            metric_type=normalized_type,
            amount=int(amount),
        )

    entry = l_model(
        user_id=user_id,
        metric_type=normalized_type,
        amount=int(amount),
        cache_read_tokens=max(0, int(cache_read_tokens)),
        cost_yuan=Decimal(str(round(float(cost_yuan), 6))),
        model_name=(model_name or None),
        meta=dict(meta or {}),
        created_at=ref_now,
    )
    session.add(entry)
    await session.flush()
    if commit:
        await session.commit()

    logger.info(
        "metering.recorded user_id=%s metric=%s amount=%s cache_read=%s ratio=%.4f",
        user_id,
        normalized_type,
        amount,
        cache_read_tokens,
        projected_ratio,
    )
    return {
        "user_id": user_id,
        "metric_type": normalized_type,
        "amount": int(amount),
        "cache_read_tokens": max(0, int(cache_read_tokens)),
        "cost_yuan": round(float(cost_yuan), 6),
        "model_name": model_name,
        "projected_ratio": projected_ratio,
        "soft_warning": soft_warning,
        "recorded_at": ref_now.isoformat(),
    }


async def update_tenant_quota(
    target_user_id: int,
    *,
    daily_token_limit: int | None = None,
    monthly_token_limit: int | None = None,
    daily_vision_limit: int | None = None,
    monthly_asr_seconds_limit: int | None = None,
    kb_max_bytes: int | None = None,
    soft_warn_ratio: float | None = None,
    hard_stop_enabled: bool | None = None,
) -> dict[str, Any]:
    """在目标租户的 RLS 会话中热更新软预警与硬熔断阈值（Owner 管理操作）。"""
    if soft_warn_ratio is not None and not (0.05 <= soft_warn_ratio <= 1.0):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "软预警阈值须在 0.05 到 1.00 之间",
            status_code=400,
        )

    async with SessionLocal() as raw_session:
        user = await raw_session.get(User, target_user_id)
        if user is None:
            raise AppError(ErrorCode.NOT_FOUND, "目标账号不存在", status_code=404)

    async with scoped_session(target_user_id) as scoped:
        row = await ensure_metering_quota(scoped, user_id=target_user_id, for_update=True)
        overrides: dict[str, Any] = {
            "daily_token_limit": daily_token_limit,
            "monthly_token_limit": monthly_token_limit,
            "daily_vision_limit": daily_vision_limit,
            "monthly_asr_seconds_limit": monthly_asr_seconds_limit,
            "kb_max_bytes": kb_max_bytes,
            "soft_warn_ratio": soft_warn_ratio,
            "hard_stop_enabled": hard_stop_enabled,
        }
        for field_name, val in overrides.items():
            if val is None:
                continue
            if field_name.endswith("_limit") or field_name == "kb_max_bytes":
                if int(val) < 0:
                    raise AppError(
                        ErrorCode.VALIDATION_ERROR,
                        f"配额上限 {field_name} 不能为负数",
                        status_code=400,
                    )
                setattr(row, field_name, int(val))
            elif field_name == "soft_warn_ratio":
                setattr(row, field_name, float(val))
            else:
                setattr(row, field_name, bool(val))

        row.updated_at = datetime.now(UTC)
        scoped.add(row)
        await scoped.commit()
        await scoped.refresh(row)
        snap = QuotaConfigSnapshot.from_obj(row, user_id=target_user_id)
        logger.info("metering.quota_updated target_user_id=%s", target_user_id)
        return snap.to_dict()


async def get_admin_metering_overview(*, days: int = 30) -> dict[str, Any]:
    """Owner 跨租户实时计量、缓存命中率与单位成本总览（严格逐租户 scoped_session）。"""
    window_days = max(1, min(int(days), 90))
    ref_now = datetime.now(UTC)

    async with SessionLocal() as raw_session:
        users = list((await raw_session.execute(select(User).order_by(User.id))).scalars())

    total_tokens = 0
    total_cache_read = 0
    total_vision = 0
    total_asr_seconds = 0
    total_kb_bytes = 0
    total_cost = 0.0
    active_tenants = 0
    warning_tenants = 0
    exceeded_tenants = 0
    model_totals: dict[str, dict[str, Any]] = {}
    tenants: list[dict[str, Any]] = []

    for user in users:
        uid = int(user.id or 0)
        if uid <= 0:
            continue
        async with scoped_session(uid) as scoped:
            quota_row = await ensure_metering_quota(scoped, user_id=uid)
            quota = QuotaConfigSnapshot.from_obj(quota_row, user_id=uid)
            usage, model_dist = await aggregate_sliding_window(
                scoped,
                now=ref_now,
                window_hours=24,
                month_days=window_days,
            )
            evaluated = evaluate_quota_status(quota, usage)

        is_active = (
            usage.monthly_tokens > 0
            or usage.monthly_vision > 0
            or usage.monthly_asr_seconds > 0
            or usage.kb_bytes > 0
        )
        if is_active:
            active_tenants += 1
        if evaluated["status"] == "warning":
            warning_tenants += 1
        elif evaluated["status"] == "exceeded":
            exceeded_tenants += 1

        total_tokens += usage.monthly_tokens
        total_cache_read += usage.cache_read_tokens
        total_vision += usage.monthly_vision
        total_asr_seconds += usage.monthly_asr_seconds
        total_kb_bytes += usage.kb_bytes
        total_cost += usage.cost_yuan

        for m in model_dist:
            mname = m["model_name"]
            bucket = model_totals.setdefault(
                mname,
                {"model_name": mname, "tokens": 0, "cache_read_tokens": 0, "cost_yuan": 0.0},
            )
            bucket["tokens"] += m["tokens"]
            bucket["cache_read_tokens"] += m["cache_read_tokens"]
            bucket["cost_yuan"] += m["cost_yuan"]

        tenants.append(
            {
                "user_id": uid,
                "username": user.username,
                "role": user.role,
                "is_active": user.is_active,
                "status": evaluated["status"],
                "max_ratio": evaluated["max_ratio"],
                "daily_tokens": usage.daily_tokens,
                "daily_token_limit": quota.daily_token_limit,
                "monthly_tokens": usage.monthly_tokens,
                "monthly_token_limit": quota.monthly_token_limit,
                "daily_vision": usage.daily_vision,
                "daily_vision_limit": quota.daily_vision_limit,
                "monthly_asr_seconds": usage.monthly_asr_seconds,
                "monthly_asr_seconds_limit": quota.monthly_asr_seconds_limit,
                "kb_bytes": usage.kb_bytes,
                "kb_max_bytes": quota.kb_max_bytes,
                "cache_read_tokens": usage.cache_read_tokens,
                "cache_hit_rate": evaluated["cache_hit_rate"],
                "cost_yuan": round(usage.cost_yuan, 6),
                "unit_cost_per_1k_tokens": evaluated["unit_cost_per_1k_tokens"],
                "soft_warn_ratio": quota.soft_warn_ratio,
                "hard_stop_enabled": quota.hard_stop_enabled,
                "warnings": evaluated["warnings"],
            }
        )

    tenants.sort(key=lambda t: (-t["monthly_tokens"], -t["max_ratio"], t["user_id"]))
    models_out = sorted(model_totals.values(), key=lambda x: (-x["tokens"], x["model_name"]))
    for entry in models_out:
        entry["cost_yuan"] = round(entry["cost_yuan"], 6)
        entry["share"] = round(entry["tokens"] / total_tokens, 4) if total_tokens > 0 else 0.0
        entry["cache_hit_rate"] = (
            round(min(1.0, entry["cache_read_tokens"] / entry["tokens"]), 4)
            if entry["tokens"] > 0
            else 0.0
        )

    overall_cache_hit = (
        round(min(1.0, total_cache_read / total_tokens), 4) if total_tokens > 0 else 0.0
    )
    avg_unit_cost = (
        round((total_cost / total_tokens) * 1000.0, 6) if total_tokens > 0 else 0.0
    )
    avg_tenant_cost = round(total_cost / active_tenants, 6) if active_tenants > 0 else 0.0

    return {
        "window_days": window_days,
        "as_of": ref_now.isoformat(),
        "total_tenants": len(tenants),
        "active_tenants": active_tenants,
        "warning_tenants": warning_tenants,
        "exceeded_tenants": exceeded_tenants,
        "total_tokens": total_tokens,
        "total_cache_read_tokens": total_cache_read,
        "cache_hit_rate": overall_cache_hit,
        "total_vision_calls": total_vision,
        "total_asr_seconds": total_asr_seconds,
        "total_kb_bytes": total_kb_bytes,
        "total_cost_yuan": round(total_cost, 6),
        "avg_unit_cost_per_1k_tokens": avg_unit_cost,
        "avg_cost_per_active_tenant": avg_tenant_cost,
        "model_distribution": models_out,
        "tenants": tenants,
    }
