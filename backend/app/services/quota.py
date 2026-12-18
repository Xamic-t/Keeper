"""租户级 AI 配额闸门与用量账本（v1.5.0 Day 8）。

设计要点：
  1. 双表均开启 ENABLE + FORCE RLS，不写 `WHERE user_id = ...`，全走 `scoped_session`。
  2. 80% 软预警（返回人话提醒，不阻断）+ 100% 硬拦截（429 `QUOTA_EXCEEDED`）。
  3. 原子累加使用 PostgreSQL `INSERT ... ON CONFLICT (user_id, usage_date) DO UPDATE`，
     避免并发请求覆盖写入。
  4. `owner` 账号自动配 `unlimited` 档位；普通存量账号首次访问时懒初始化为 `standard`。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.db import scoped_session
from app.models.quota import AiUsageDaily, TenantQuota
from app.models.user import User

logger = logging.getLogger(__name__)

QuotaKind = Literal["extract", "chat", "asr"]
PlanTier = Literal["trial", "standard", "pro", "unlimited"]

QUOTA_WARN_RATIO = 0.80

PLAN_LIMITS: dict[str, dict[str, int]] = {
    "trial": {
        "daily_extract_limit": 20,
        "monthly_extract_limit": 200,
        "daily_chat_limit": 30,
        "monthly_chat_limit": 300,
        "daily_asr_limit": 10,
        "monthly_asr_limit": 60,
        "monthly_asr_minutes_limit": 30,
    },
    "standard": {
        "daily_extract_limit": 100,
        "monthly_extract_limit": 1500,
        "daily_chat_limit": 150,
        "monthly_chat_limit": 3000,
        "daily_asr_limit": 30,
        "monthly_asr_limit": 500,
        "monthly_asr_minutes_limit": 120,
    },
    "pro": {
        "daily_extract_limit": 300,
        "monthly_extract_limit": 5000,
        "daily_chat_limit": 500,
        "monthly_chat_limit": 10000,
        "daily_asr_limit": 100,
        "monthly_asr_limit": 1500,
        "monthly_asr_minutes_limit": 360,
    },
    "unlimited": {
        "daily_extract_limit": 100000,
        "monthly_extract_limit": 1000000,
        "daily_chat_limit": 100000,
        "monthly_chat_limit": 1000000,
        "daily_asr_limit": 10000,
        "monthly_asr_limit": 100000,
        "monthly_asr_minutes_limit": 100000,
    },
}

_KIND_LABELS: dict[str, str] = {
    "extract": "AI 抽取",
    "chat": "助理对话",
    "asr": "语音转写",
}


@dataclass(slots=True)
class QuotaConsumeResult:
    """一次配额扣减后的结果与软预警信息。"""

    plan_tier: str
    warning: str | None = None
    ratio_daily: float = 0.0
    ratio_monthly: float = 0.0


def _tier_defaults(tier: str) -> dict[str, int]:
    return PLAN_LIMITS.get(tier, PLAN_LIMITS["standard"])


async def ensure_quota(
    session: AsyncSession,
    *,
    user_id: int,
    plan_tier: str | None = None,
) -> TenantQuota:
    """获取当前租户配额；不存在时按角色或指定套餐自动初始化。"""
    existing = (await session.execute(select(TenantQuota).limit(1))).scalar_one_or_none()
    if existing is not None:
        return existing

    tier = plan_tier
    if tier is None:
        user = await session.get(User, user_id)
        tier = "unlimited" if (user is not None and user.role == "owner") else "standard"
    if tier not in PLAN_LIMITS:
        tier = "standard"

    defaults = _tier_defaults(tier)
    stmt = (
        pg_insert(TenantQuota)
        .values(user_id=user_id, plan_tier=tier, **defaults)
        .on_conflict_do_nothing(constraint="uq_tenant_quotas_user")
    )
    await session.execute(stmt)
    await session.flush()
    row = (await session.execute(select(TenantQuota).limit(1))).scalar_one()
    return row


async def _load_usage(
    session: AsyncSession, today: date
) -> tuple[dict[str, int], dict[str, int]]:
    """读取当前租户当日与当月累计用量（RLS 自动限定当前 user_id）。"""
    month_start = today.replace(day=1)
    daily_row = (
        await session.execute(select(AiUsageDaily).where(AiUsageDaily.usage_date == today))
    ).scalar_one_or_none()
    daily = {
        "extract": daily_row.extract_count if daily_row else 0,
        "chat": daily_row.chat_turns if daily_row else 0,
        "asr": daily_row.asr_count if daily_row else 0,
        "asr_seconds": daily_row.asr_seconds if daily_row else 0,
    }

    agg = (
        await session.execute(
            select(
                func.coalesce(func.sum(AiUsageDaily.extract_count), 0),
                func.coalesce(func.sum(AiUsageDaily.chat_turns), 0),
                func.coalesce(func.sum(AiUsageDaily.asr_count), 0),
                func.coalesce(func.sum(AiUsageDaily.asr_seconds), 0),
            ).where(
                AiUsageDaily.usage_date >= month_start,
                AiUsageDaily.usage_date <= today,
            )
        )
    ).one()
    monthly = {
        "extract": int(agg[0] or 0),
        "chat": int(agg[1] or 0),
        "asr": int(agg[2] or 0),
        "asr_seconds": int(agg[3] or 0),
    }
    return daily, monthly


def _ratio(used: int, limit: int) -> float:
    if limit <= 0:
        return 1.0 if used > 0 else 0.0
    return round(used / limit, 4)


def _metric_block(used: int, limit: int) -> dict[str, Any]:
    r = _ratio(used, limit)
    return {
        "used": used,
        "limit": limit,
        "remaining": max(0, limit - used),
        "ratio": r,
        "warning": limit > 0 and r >= QUOTA_WARN_RATIO,
        "exceeded": used >= limit if limit > 0 else used > 0,
    }


def _build_warnings(
    quota: TenantQuota, daily: dict[str, int], monthly: dict[str, int]
) -> list[str]:
    if quota.plan_tier == "unlimited":
        return []
    warnings: list[str] = []
    checks: list[tuple[str, int, int]] = [
        ("今日 AI 抽取", daily["extract"], quota.daily_extract_limit),
        ("本月 AI 抽取", monthly["extract"], quota.monthly_extract_limit),
        ("今日助理对话", daily["chat"], quota.daily_chat_limit),
        ("本月助理对话", monthly["chat"], quota.monthly_chat_limit),
        ("今日语音转写", daily["asr"], quota.daily_asr_limit),
        ("本月语音转写", monthly["asr"], quota.monthly_asr_limit),
        (
            "本月语音时长（分钟）",
            math.ceil(monthly["asr_seconds"] / 60),
            quota.monthly_asr_minutes_limit,
        ),
    ]
    for label, used, limit in checks:
        if limit <= 0:
            continue
        ratio = used / limit
        if ratio >= 1.0:
            warnings.append(f"{label}额度已用尽（{used}/{limit}）")
        elif ratio >= QUOTA_WARN_RATIO:
            pct = int(round(ratio * 100))
            warnings.append(f"{label}额度已使用 {pct}%（{used}/{limit}）")
    return warnings


async def get_quota_status(session: AsyncSession, *, user_id: int) -> dict[str, Any]:
    """返回当前账号的完整配额状态、当日/当月已用量与软预警列表。"""
    today = local_today()
    quota = await ensure_quota(session, user_id=user_id)
    daily, monthly = await _load_usage(session, today)
    asr_minutes_used = math.ceil(monthly["asr_seconds"] / 60)
    return {
        "plan_tier": quota.plan_tier,
        "date": today.isoformat(),
        "month": today.strftime("%Y-%m"),
        "warn_ratio": QUOTA_WARN_RATIO,
        "extract": {
            "daily": _metric_block(daily["extract"], quota.daily_extract_limit),
            "monthly": _metric_block(monthly["extract"], quota.monthly_extract_limit),
        },
        "chat": {
            "daily": _metric_block(daily["chat"], quota.daily_chat_limit),
            "monthly": _metric_block(monthly["chat"], quota.monthly_chat_limit),
        },
        "asr": {
            "daily": _metric_block(daily["asr"], quota.daily_asr_limit),
            "monthly": _metric_block(monthly["asr"], quota.monthly_asr_limit),
            "monthly_minutes": _metric_block(asr_minutes_used, quota.monthly_asr_minutes_limit),
        },
        "warnings": _build_warnings(quota, daily, monthly),
    }


async def check_and_consume(
    session: AsyncSession,
    *,
    user_id: int,
    kind: QuotaKind,
    amount: int = 1,
    audio_seconds: int = 0,
    commit: bool = False,
) -> QuotaConsumeResult:
    """校验并原子扣减租户配额；超限抛 429 `QUOTA_EXCEEDED`，≥80% 返回软预警文案。"""
    if amount <= 0:
        return QuotaConsumeResult(plan_tier="standard")

    today = local_today()
    quota = await ensure_quota(session, user_id=user_id)
    daily, monthly = await _load_usage(session, today)
    label = _KIND_LABELS[kind]

    if quota.plan_tier != "unlimited":
        daily_limit = {
            "extract": quota.daily_extract_limit,
            "chat": quota.daily_chat_limit,
            "asr": quota.daily_asr_limit,
        }[kind]
        monthly_limit = {
            "extract": quota.monthly_extract_limit,
            "chat": quota.monthly_chat_limit,
            "asr": quota.monthly_asr_limit,
        }[kind]

        if daily[kind] + amount > daily_limit:
            logger.info("quota daily exceeded user_id=%s kind=%s", user_id, kind)
            raise AppError(
                ErrorCode.QUOTA_EXCEEDED,
                f"今日{label}额度已用满（{daily[kind]}/{daily_limit}），"
                "明天 00:00 自动重置；如需扩容请联系管理员。",
                status_code=429,
                detail={
                    "kind": kind,
                    "scope": "daily",
                    "used": daily[kind],
                    "limit": daily_limit,
                    "plan_tier": quota.plan_tier,
                },
            )
        if monthly[kind] + amount > monthly_limit:
            logger.info("quota monthly exceeded user_id=%s kind=%s", user_id, kind)
            raise AppError(
                ErrorCode.QUOTA_EXCEEDED,
                f"本月{label}额度已用满（{monthly[kind]}/{monthly_limit}），"
                "下月 1 日自动重置；如需升级套餐请联系管理员。",
                status_code=429,
                detail={
                    "kind": kind,
                    "scope": "monthly",
                    "used": monthly[kind],
                    "limit": monthly_limit,
                    "plan_tier": quota.plan_tier,
                },
            )
        if kind == "asr":
            add_sec = max(1, int(audio_seconds)) if audio_seconds > 0 else 30
            next_minutes = math.ceil((monthly["asr_seconds"] + add_sec) / 60)
            if next_minutes > quota.monthly_asr_minutes_limit:
                cur_minutes = math.ceil(monthly["asr_seconds"] / 60)
                logger.info("quota asr minutes exceeded user_id=%s", user_id)
                raise AppError(
                    ErrorCode.QUOTA_EXCEEDED,
                    f"本月语音转写时长已达上限（{cur_minutes}/"
                    f"{quota.monthly_asr_minutes_limit} 分钟），"
                    "下月 1 日自动重置；如需扩容请联系管理员。",
                    status_code=429,
                    detail={
                        "kind": "asr_minutes",
                        "scope": "monthly",
                        "used": cur_minutes,
                        "limit": quota.monthly_asr_minutes_limit,
                        "plan_tier": quota.plan_tier,
                    },
                )

    add_extract = amount if kind == "extract" else 0
    add_chat = amount if kind == "chat" else 0
    add_asr = amount if kind == "asr" else 0
    add_sec_val = (max(1, int(audio_seconds)) if audio_seconds > 0 else 30) if kind == "asr" else 0

    stmt = (
        pg_insert(AiUsageDaily)
        .values(
            user_id=user_id,
            usage_date=today,
            extract_count=add_extract,
            chat_turns=add_chat,
            asr_count=add_asr,
            asr_seconds=add_sec_val,
        )
        .on_conflict_do_update(
            constraint="uq_ai_usage_daily_user_date",
            set_={
                "extract_count": AiUsageDaily.extract_count + add_extract,
                "chat_turns": AiUsageDaily.chat_turns + add_chat,
                "asr_count": AiUsageDaily.asr_count + add_asr,
                "asr_seconds": AiUsageDaily.asr_seconds + add_sec_val,
                "updated_at": func.now(),
            },
        )
    )
    await session.execute(stmt)
    if commit:
        await session.commit()

    if quota.plan_tier == "unlimited":
        return QuotaConsumeResult(plan_tier="unlimited")

    daily_limit = {
        "extract": quota.daily_extract_limit,
        "chat": quota.daily_chat_limit,
        "asr": quota.daily_asr_limit,
    }[kind]
    monthly_limit = {
        "extract": quota.monthly_extract_limit,
        "chat": quota.monthly_chat_limit,
        "asr": quota.monthly_asr_limit,
    }[kind]
    new_daily = daily[kind] + amount
    new_monthly = monthly[kind] + amount
    r_daily = _ratio(new_daily, daily_limit)
    r_monthly = _ratio(new_monthly, monthly_limit)

    warning: str | None = None
    if r_monthly >= QUOTA_WARN_RATIO:
        pct = min(100, int(round(r_monthly * 100)))
        warning = (
            f"本月{label}额度已使用 {pct}%（{new_monthly}/{monthly_limit}），"
            "请注意合理分配或提前联系管理员扩容。"
        )
    elif r_daily >= QUOTA_WARN_RATIO:
        pct = min(100, int(round(r_daily * 100)))
        warning = f"今日{label}额度已使用 {pct}%（{new_daily}/{daily_limit}），明日 00:00 重置。"
    elif kind == "asr":
        new_min = math.ceil((monthly["asr_seconds"] + add_sec_val) / 60)
        r_min = _ratio(new_min, quota.monthly_asr_minutes_limit)
        if r_min >= QUOTA_WARN_RATIO:
            pct = min(100, int(round(r_min * 100)))
            warning = (
                f"本月语音转写时长已使用 {pct}%（{new_min}/"
                f"{quota.monthly_asr_minutes_limit} 分钟）。"
            )

    return QuotaConsumeResult(
        plan_tier=quota.plan_tier,
        warning=warning,
        ratio_daily=r_daily,
        ratio_monthly=r_monthly,
    )


async def consume_in_scoped_session(
    user_id: int,
    *,
    kind: QuotaKind,
    amount: int = 1,
    audio_seconds: int = 0,
) -> QuotaConsumeResult:
    """脱离路由 session（如流式 SSE 启动前）扣减并提交配额。"""
    async with scoped_session(user_id) as session:
        return await check_and_consume(
            session,
            user_id=user_id,
            kind=kind,
            amount=amount,
            audio_seconds=audio_seconds,
            commit=True,
        )


async def provision_quota_for_new_user(user_id: int, plan_tier: str) -> TenantQuota:
    """新用户注册后在其 RLS 上下文下写入对应套餐配额行。"""
    async with scoped_session(user_id) as session:
        row = await ensure_quota(session, user_id=user_id, plan_tier=plan_tier)
        await session.commit()
        return row


async def update_user_quota(
    target_user_id: int,
    *,
    plan_tier: str | None = None,
    daily_extract_limit: int | None = None,
    monthly_extract_limit: int | None = None,
    daily_chat_limit: int | None = None,
    monthly_chat_limit: int | None = None,
    daily_asr_limit: int | None = None,
    monthly_asr_limit: int | None = None,
    monthly_asr_minutes_limit: int | None = None,
) -> TenantQuota:
    """在目标租户的 RLS 会话中更新配额配置（由 Owner 运营服务校验权限后调用）。"""
    if plan_tier is not None and plan_tier not in PLAN_LIMITS:
        raise AppError(ErrorCode.VALIDATION_ERROR, "套餐档位不支持", status_code=400)

    async with scoped_session(target_user_id) as scoped:
        row = await ensure_quota(scoped, user_id=target_user_id, plan_tier=plan_tier)
        if plan_tier is not None and plan_tier != row.plan_tier:
            defaults = _tier_defaults(plan_tier)
            row.plan_tier = plan_tier
            for key, val in defaults.items():
                setattr(row, key, val)

        overrides = {
            "daily_extract_limit": daily_extract_limit,
            "monthly_extract_limit": monthly_extract_limit,
            "daily_chat_limit": daily_chat_limit,
            "monthly_chat_limit": monthly_chat_limit,
            "daily_asr_limit": daily_asr_limit,
            "monthly_asr_limit": monthly_asr_limit,
            "monthly_asr_minutes_limit": monthly_asr_minutes_limit,
        }
        for key, val in overrides.items():
            if val is not None:
                setattr(row, key, int(val))

        scoped.add(row)
        await scoped.commit()
        await scoped.refresh(row)
        return row
