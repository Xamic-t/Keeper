"""数据中台服务（v1.1.0）：逐租户零隐私日度预聚合、TTL 清理、观测查询、Prompt 真源只读盘点。

严格红线：
  - 不 import fastapi；
  - 跨租户汇总一律逐用户开 `db.scoped_session(user_id)`，零 RLS 旁路；
  - 绝不读取或暴露人名、聊天原文、事实内容；
  - Prompt 文件严格只读盘点，绝不提供在线编辑接口。
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import subprocess
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import BUSINESS_TZ, local_today
from app.core.errors import AppError, ErrorCode
from app.db import SessionLocal, scoped_session
from app.models.agent_run import AgentRun
from app.models.data_hub import TelemetryDailyRollup
from app.models.eval_platform import EvalBadCaseReport, EvalCase, EvalDataset
from app.models.log import ExtractionLog
from app.models.user import User

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

# DeepSeek 公开参考单价（CNY / 1K tokens，用于观测成本估算）
COST_INPUT_PER_1K_CNY = 0.002
COST_CACHE_READ_PER_1K_CNY = 0.0005
COST_OUTPUT_PER_1K_CNY = 0.008

# 选礼 SOP：调推荐工具之前必须先查人/禁忌/事实/往来之一
_SOP_PREREQ_TOOLS = frozenset(
    {"keeper_find_person", "keeper_person", "keeper_facts", "keeper_ledger", "keeper_temperature"}
)


def _day_bounds_utc(target_date: date) -> tuple[datetime, datetime]:
    start_local = datetime.combine(target_date, time.min, tzinfo=BUSINESS_TZ)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def _percentile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1))
    return int(ordered[idx])


def _weighted_percentile(samples: list[tuple[int, int]], q: float) -> int | None:
    """按样本数加权计算近似分位数，缓解「对单日 P95 二次取 P95」的统计偏差。"""
    cleaned = [(int(v), max(1, int(w))) for v, w in samples if v is not None]
    if not cleaned:
        return None
    cleaned.sort(key=lambda pair: pair[0])
    total_weight = sum(w for _, w in cleaned)
    threshold = q * total_weight
    acc = 0
    for val, w in cleaned:
        acc += w
        if acc >= threshold:
            return val
    return cleaned[-1][0]


_EDIT_COUNT_ALIASES: dict[str, tuple[str, ...]] = {
    "accepted": ("accepted", "accept", "confirmed", "confirm"),
    "edited": ("edited", "edit"),
    "rejected": ("rejected", "reject"),
    "revoked": ("revoked", "revoke"),
}


def normalize_user_edit_counts(
    user_edits: dict[str, Any] | None, *, user_action: str | None = None
) -> dict[str, int]:
    """归一化 `extraction_logs.user_edits.counts`（兼容历史键名）。"""
    out = {"accepted": 0, "edited": 0, "rejected": 0, "revoked": 0}
    edits = user_edits if isinstance(user_edits, dict) else {}
    raw_counts = edits.get("counts") if isinstance(edits.get("counts"), dict) else {}
    if raw_counts:
        for canonical, aliases in _EDIT_COUNT_ALIASES.items():
            for key in aliases:
                val = raw_counts.get(key)
                if isinstance(val, int | float) and not isinstance(val, bool) and val > 0:
                    out[canonical] += int(val)
    if sum(out.values()) == 0 and user_action:
        act = user_action.lower()
        for canonical, aliases in _EDIT_COUNT_ALIASES.items():
            if act in aliases:
                out[canonical] = 1
                break
    return out


def _accumulate_diff_entries(raw: Any, target: Counter[str]) -> None:
    """兼容 `category_diffs` / `layer_diffs` 两种写入格式：`list[{from,to}]` 与 `dict[str,int]`。"""
    if isinstance(raw, dict):
        for pair, cnt in raw.items():
            if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0:
                target[str(pair)[:64]] += cnt
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            src = item.get("from")
            dst = item.get("to")
            src_s = str(src).strip() if src not in (None, "") else "none"
            dst_s = str(dst).strip() if dst not in (None, "") else "none"
            if src_s == dst_s:
                continue
            target[f"{src_s} -> {dst_s}"[:64]] += 1


def _is_sop_compliant(tool_calls: list[dict[str, Any]] | None) -> bool | None:
    if not tool_calls:
        return None
    names = [str(item.get("tool") or "") for item in tool_calls if isinstance(item, dict)]
    if "keeper_recommendations" not in names:
        return None
    rec_idx = names.index("keeper_recommendations")
    return any(t in _SOP_PREREQ_TOOLS for t in names[:rec_idx])


async def _upsert_rollup(session: AsyncSession, row: dict[str, Any]) -> None:
    stmt = pg_insert(TelemetryDailyRollup).values(**row)
    update_cols = {
        key: getattr(stmt.excluded, key)
        for key in row
        if key not in {"user_id", "rollup_date", "channel", "prompt_version", "model"}
    }
    update_cols["updated_at"] = func.now()
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "rollup_date", "channel", "prompt_version", "model"],
        set_=update_cols,
    )
    await session.execute(stmt)


async def _rollup_user_day(session: AsyncSession, user_id: int, target_date: date) -> int:
    start_utc, end_utc = _day_bounds_utc(target_date)
    written = 0

    # ① agent_runs → harness / native 切片
    runs = list(
        (
            await session.execute(
                select(AgentRun).where(
                    AgentRun.started_at >= start_utc,
                    AgentRun.started_at < end_utc,
                )
            )
        )
        .scalars()
        .all()
    )
    run_groups: dict[tuple[str, str, str], list[AgentRun]] = defaultdict(list)
    for r in runs:
        ch = r.channel if r.channel in {"harness", "native"} else "native"
        run_groups[(ch, (r.prompt_version or "")[:32], (r.model or "")[:64])].append(r)

    for (channel, prompt_version, model), items in run_groups.items():
        latencies = [max(0, int(x.latency_ms or 0)) for x in items]
        first_steps = [int(x.first_step_ms) for x in items if x.first_step_ms is not None]
        llm_steps_vals = [int(x.llm_steps) for x in items if x.llm_steps is not None]
        tok_vals = [int(x.total_tokens) for x in items if x.total_tokens is not None]
        cache_vals = [int(x.cache_read_tokens) for x in items if x.cache_read_tokens is not None]
        prompt_tok_vals = [int(x.prompt_tokens) for x in items if x.prompt_tokens is not None]
        comp_tok_vals = [int(x.completion_tokens) for x in items if x.completion_tokens is not None]
        stop_counts: Counter[str] = Counter()
        sop_eligible = 0
        sop_ok = 0
        tool_total = 0
        tool_biz_ok = 0
        for x in items:
            if x.stop_reason:
                stop_counts[x.stop_reason] += 1
            sop = _is_sop_compliant(x.tool_calls)
            if sop is not None:
                sop_eligible += 1
                if sop:
                    sop_ok += 1
            for tc in x.tool_calls or []:
                if isinstance(tc, dict):
                    tool_total += 1
                    biz = tc.get("business_ok")
                    if biz is True or (biz is None and tc.get("ok") is True):
                        tool_biz_ok += 1

        await _upsert_rollup(
            session,
            {
                "user_id": user_id,
                "rollup_date": target_date,
                "channel": channel,
                "prompt_version": prompt_version,
                "model": model,
                "run_count": len(items),
                "ok_count": sum(1 for x in items if x.status == "ok"),
                "degraded_count": sum(1 for x in items if x.status == "degraded"),
                "failed_count": sum(1 for x in items if x.status == "failed"),
                "accepted_count": 0,
                "edited_count": 0,
                "rejected_count": 0,
                "revoked_count": 0,
                "total_tokens": sum(tok_vals) if tok_vals else None,
                "cache_read_tokens": sum(cache_vals) if cache_vals else None,
                "avg_latency_ms": round(sum(latencies) / len(latencies)) if latencies else None,
                "p95_latency_ms": _percentile(latencies, 0.95),
                "extra_metrics": {
                    "prompt_tokens": sum(prompt_tok_vals) if prompt_tok_vals else 0,
                    "completion_tokens": sum(comp_tok_vals) if comp_tok_vals else 0,
                    "llm_steps_sum": sum(llm_steps_vals),
                    "llm_steps_count": len(llm_steps_vals),
                    "first_step_ms_p95": _percentile(first_steps, 0.95),
                    "first_step_count": len(first_steps),
                    "first_step_ms_avg": (
                        round(sum(first_steps) / len(first_steps)) if first_steps else None
                    ),
                    "sop_eligible": sop_eligible,
                    "sop_compliant": sop_ok,
                    "tool_total": tool_total,
                    "tool_business_ok": tool_biz_ok,
                    "stop_reasons": dict(stop_counts),
                },
            },
        )
        written += 1

    # ② extraction_logs → extract 切片（仅聚合计数与纠偏枚举，严禁原文/人名）
    ext_logs = list(
        (
            await session.execute(
                select(ExtractionLog).where(
                    ExtractionLog.created_at >= start_utc,
                    ExtractionLog.created_at < end_utc,
                )
            )
        )
        .scalars()
        .all()
    )
    ext_groups: dict[tuple[str, str], list[ExtractionLog]] = defaultdict(list)
    for log in ext_logs:
        ext_groups[((log.prompt_version or "")[:32], (log.model_name or "")[:64])].append(log)

    for (prompt_version, model), items in ext_groups.items():
        latencies = [max(0, int(x.latency_ms)) for x in items if x.latency_ms is not None]
        conf_vals = [float(x.confidence_avg) for x in items if x.confidence_avg is not None]
        accepted = 0
        edited = 0
        rejected = 0
        revoked = 0
        category_diffs: Counter[str] = Counter()
        layer_diffs: Counter[str] = Counter()

        for x in items:
            edits = x.user_edits if isinstance(x.user_edits, dict) else {}
            norm_counts = normalize_user_edit_counts(edits, user_action=x.user_action)
            accepted += norm_counts["accepted"]
            edited += norm_counts["edited"]
            rejected += norm_counts["rejected"]
            revoked += norm_counts["revoked"]

            _accumulate_diff_entries(edits.get("category_diffs"), category_diffs)
            _accumulate_diff_entries(edits.get("layer_diffs"), layer_diffs)

        await _upsert_rollup(
            session,
            {
                "user_id": user_id,
                "rollup_date": target_date,
                "channel": "extract",
                "prompt_version": prompt_version,
                "model": model,
                "run_count": len(items),
                "ok_count": sum(1 for x in items if (x.user_action or "") != "failed"),
                "degraded_count": 0,
                "failed_count": sum(1 for x in items if (x.user_action or "") == "failed"),
                "accepted_count": accepted,
                "edited_count": edited,
                "rejected_count": rejected,
                "revoked_count": revoked,
                "total_tokens": None,
                "cache_read_tokens": None,
                "avg_latency_ms": round(sum(latencies) / len(latencies)) if latencies else None,
                "p95_latency_ms": _percentile(latencies, 0.95),
                "extra_metrics": {
                    "category_diffs": dict(category_diffs),
                    "layer_diffs": dict(layer_diffs),
                    "confidence_sum": round(sum(conf_vals), 4),
                    "confidence_count": len(conf_vals),
                },
            },
        )
        written += 1

    await session.commit()
    return written


async def rollup_daily_telemetry(target_date: date | None = None) -> dict[str, Any]:
    """逐租户汇总指定自然日（默认今日）的零隐私遥测数据至 `telemetry_daily_rollups`。"""
    ref_date = target_date or local_today()
    async with SessionLocal() as probe:
        user_ids = list(
            (await probe.execute(select(User.id).where(User.is_active.is_(True)))).scalars().all()
        )

    rows_written = 0
    failed_users = 0
    for user_id in user_ids:
        try:
            async with scoped_session(user_id) as session:
                rows_written += await _rollup_user_day(session, user_id, ref_date)
        except Exception as exc:  # noqa: BLE001 - 单租户失败隔离
            failed_users += 1
            logger.warning(
                "telemetry rollup failed user_id=%s date=%s error=%s",
                user_id,
                ref_date,
                type(exc).__name__,
            )
    logger.info(
        "telemetry rollup done date=%s users=%s rows=%s failed_users=%s",
        ref_date,
        len(user_ids),
        rows_written,
        failed_users,
    )
    return {
        "date": ref_date.isoformat(),
        "users_scanned": len(user_ids),
        "rows_written": rows_written,
        "failed_users": failed_users,
    }


async def purge_expired_telemetry_and_bad_cases(
    *, now: datetime | None = None, rollup_retention_days: int = 365
) -> dict[str, int]:
    """清理超过 30d TTL 的脱敏 Bad Case 以及超期日度聚合行。"""
    ref_now = now or datetime.now(UTC)
    cutoff_date = local_today() - timedelta(days=max(30, rollup_retention_days))

    async with SessionLocal() as probe:
        del_bad = await probe.execute(
            delete(EvalBadCaseReport).where(EvalBadCaseReport.expires_at <= ref_now)
        )
        bad_deleted = int(del_bad.rowcount or 0)
        user_ids = list((await probe.execute(select(User.id))).scalars().all())
        await probe.commit()

    rollups_deleted = 0
    for user_id in user_ids:
        try:
            async with scoped_session(user_id) as session:
                res = await session.execute(
                    delete(TelemetryDailyRollup).where(
                        TelemetryDailyRollup.rollup_date < cutoff_date
                    )
                )
                rollups_deleted += int(res.rowcount or 0)
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "telemetry purge failed user_id=%s error=%s", user_id, type(exc).__name__
            )

    logger.info(
        "telemetry purge done bad_cases_deleted=%s rollups_deleted=%s",
        bad_deleted,
        rollups_deleted,
    )
    return {"bad_cases_deleted": bad_deleted, "rollups_deleted": rollups_deleted}


def _estimate_cost_cny(
    *, prompt_tokens: int, cache_read_tokens: int, completion_tokens: int
) -> float:
    non_cached_input = max(0, prompt_tokens - cache_read_tokens)
    cost = (
        (non_cached_input / 1000.0) * COST_INPUT_PER_1K_CNY
        + (cache_read_tokens / 1000.0) * COST_CACHE_READ_PER_1K_CNY
        + (completion_tokens / 1000.0) * COST_OUTPUT_PER_1K_CNY
    )
    return round(cost, 4)


async def get_data_hub_overview(*, days: int = 14) -> dict[str, Any]:
    """跨租户聚合数据中台总览（逐租户 `scoped_session`，零原文、零 RLS 旁路）。"""
    safe_days = max(1, min(90, int(days)))
    end_date = local_today()
    start_date = end_date - timedelta(days=safe_days - 1)

    async with SessionLocal() as probe:
        user_ids = list((await probe.execute(select(User.id))).scalars().all())

    daily_users: dict[date, set[int]] = defaultdict(set)
    daily_runs: Counter[date] = Counter()
    agent_slices: dict[tuple[str, str, str], dict[str, Any]] = {}
    extract_slices: dict[tuple[str, str], dict[str, Any]] = {}
    category_diffs: Counter[str] = Counter()
    layer_diffs: Counter[str] = Counter()

    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_tokens = 0
    total_cache_read_tokens = 0
    total_llm_steps_sum = 0
    total_llm_steps_count = 0
    first_step_samples: list[tuple[int, int]] = []
    rollup_rows_total = 0

    for uid in user_ids:
        async with scoped_session(uid) as session:
            rows = list(
                (
                    await session.execute(
                        select(TelemetryDailyRollup).where(
                            TelemetryDailyRollup.rollup_date >= start_date,
                            TelemetryDailyRollup.rollup_date <= end_date,
                        )
                    )
                )
                .scalars()
                .all()
            )
            for r in rows:
                rollup_rows_total += 1
                if r.run_count > 0:
                    daily_users[r.rollup_date].add(uid)
                    daily_runs[r.rollup_date] += r.run_count
                extra = r.extra_metrics if isinstance(r.extra_metrics, dict) else {}

                if r.channel in {"harness", "native"}:
                    key = (r.channel, r.prompt_version, r.model)
                    bucket = agent_slices.setdefault(
                        key,
                        {
                            "channel": r.channel,
                            "prompt_version": r.prompt_version or "-",
                            "model": r.model or "-",
                            "run_count": 0,
                            "ok_count": 0,
                            "degraded_count": 0,
                            "failed_count": 0,
                            "total_tokens": 0,
                            "prompt_tokens": 0,
                            "completion_tokens": 0,
                            "cache_read_tokens": 0,
                            "llm_steps_sum": 0,
                            "llm_steps_count": 0,
                            "first_step_p95_samples": [],
                            "latency_weighted": 0,
                            "latency_weight": 0,
                            "sop_eligible": 0,
                            "sop_compliant": 0,
                            "tool_total": 0,
                            "tool_business_ok": 0,
                        },
                    )
                    bucket["run_count"] += r.run_count
                    bucket["ok_count"] += r.ok_count
                    bucket["degraded_count"] += r.degraded_count
                    bucket["failed_count"] += r.failed_count
                    bucket["total_tokens"] += int(r.total_tokens or 0)
                    p_tok = int(extra.get("prompt_tokens") or 0)
                    c_tok = int(extra.get("completion_tokens") or 0)
                    cr_tok = int(r.cache_read_tokens or 0)
                    bucket["prompt_tokens"] += p_tok
                    bucket["completion_tokens"] += c_tok
                    bucket["cache_read_tokens"] += cr_tok
                    total_tokens += int(r.total_tokens or 0)
                    total_prompt_tokens += p_tok
                    total_completion_tokens += c_tok
                    total_cache_read_tokens += cr_tok
                    steps_sum = int(extra.get("llm_steps_sum") or 0)
                    steps_cnt = int(extra.get("llm_steps_count") or 0)
                    bucket["llm_steps_sum"] += steps_sum
                    bucket["llm_steps_count"] += steps_cnt
                    total_llm_steps_sum += steps_sum
                    total_llm_steps_count += steps_cnt
                    if extra.get("first_step_ms_p95") is not None:
                        val = int(extra["first_step_ms_p95"])
                        weight = int(extra.get("first_step_count") or r.run_count or 1)
                        bucket["first_step_p95_samples"].append((val, max(1, weight)))
                        first_step_samples.append((val, max(1, weight)))
                    if r.avg_latency_ms is not None and r.run_count > 0:
                        bucket["latency_weighted"] += r.avg_latency_ms * r.run_count
                        bucket["latency_weight"] += r.run_count
                    bucket["sop_eligible"] += int(extra.get("sop_eligible") or 0)
                    bucket["sop_compliant"] += int(extra.get("sop_compliant") or 0)
                    bucket["tool_total"] += int(extra.get("tool_total") or 0)
                    bucket["tool_business_ok"] += int(extra.get("tool_business_ok") or 0)

                elif r.channel == "extract":
                    ekey = (r.prompt_version, r.model)
                    eb = extract_slices.setdefault(
                        ekey,
                        {
                            "prompt_version": r.prompt_version or "-",
                            "model": r.model or "-",
                            "run_count": 0,
                            "accepted_count": 0,
                            "edited_count": 0,
                            "rejected_count": 0,
                            "revoked_count": 0,
                            "latency_weighted": 0,
                            "latency_weight": 0,
                            "confidence_sum": 0.0,
                            "confidence_count": 0,
                        },
                    )
                    eb["run_count"] += r.run_count
                    eb["accepted_count"] += r.accepted_count
                    eb["edited_count"] += r.edited_count
                    eb["rejected_count"] += r.rejected_count
                    eb["revoked_count"] += r.revoked_count
                    if r.avg_latency_ms is not None and r.run_count > 0:
                        eb["latency_weighted"] += r.avg_latency_ms * r.run_count
                        eb["latency_weight"] += r.run_count
                    eb["confidence_sum"] += float(extra.get("confidence_sum") or 0.0)
                    eb["confidence_count"] += int(extra.get("confidence_count") or 0)
                    for k, v in (extra.get("category_diffs") or {}).items():
                        category_diffs[str(k)] += int(v)
                    for k, v in (extra.get("layer_diffs") or {}).items():
                        layer_diffs[str(k)] += int(v)

    # 整理输出切片
    agent_out: list[dict[str, Any]] = []
    for b in sorted(agent_slices.values(), key=lambda x: (-x["run_count"], x["channel"])):
        denom = b["prompt_tokens"] if b["prompt_tokens"] > 0 else 0
        agent_out.append(
            {
                "channel": b["channel"],
                "prompt_version": b["prompt_version"],
                "model": b["model"],
                "run_count": b["run_count"],
                "ok_count": b["ok_count"],
                "degraded_count": b["degraded_count"],
                "failed_count": b["failed_count"],
                "total_tokens": b["total_tokens"],
                "cache_read_tokens": b["cache_read_tokens"],
                "cache_hit_rate": round(b["cache_read_tokens"] / denom, 4) if denom else None,
                "avg_llm_steps": (
                    round(b["llm_steps_sum"] / b["llm_steps_count"], 2)
                    if b["llm_steps_count"]
                    else None
                ),
                "first_step_ms_p95": _weighted_percentile(b["first_step_p95_samples"], 0.95),
                "avg_latency_ms": (
                    round(b["latency_weighted"] / b["latency_weight"])
                    if b["latency_weight"]
                    else None
                ),
                "sop_compliance_rate": (
                    round(b["sop_compliant"] / b["sop_eligible"], 4)
                    if b["sop_eligible"]
                    else None
                ),
                "tool_business_ok_rate": (
                    round(b["tool_business_ok"] / b["tool_total"], 4)
                    if b["tool_total"]
                    else None
                ),
                "est_cost_cny": _estimate_cost_cny(
                    prompt_tokens=b["prompt_tokens"],
                    cache_read_tokens=b["cache_read_tokens"],
                    completion_tokens=b["completion_tokens"],
                ),
            }
        )

    extract_out: list[dict[str, Any]] = []
    for eb in sorted(extract_slices.values(), key=lambda x: -x["run_count"]):
        total_fb = (
            eb["accepted_count"] + eb["edited_count"] + eb["rejected_count"] + eb["revoked_count"]
        )
        extract_out.append(
            {
                "prompt_version": eb["prompt_version"],
                "model": eb["model"],
                "run_count": eb["run_count"],
                "accepted_count": eb["accepted_count"],
                "edited_count": eb["edited_count"],
                "rejected_count": eb["rejected_count"],
                "revoked_count": eb["revoked_count"],
                "accept_rate": round(eb["accepted_count"] / total_fb, 4) if total_fb else None,
                "edit_rate": round(eb["edited_count"] / total_fb, 4) if total_fb else None,
                "reject_rate": round(eb["rejected_count"] / total_fb, 4) if total_fb else None,
                "revoke_rate": round(eb["revoked_count"] / total_fb, 4) if total_fb else None,
                "avg_confidence": (
                    round(eb["confidence_sum"] / eb["confidence_count"], 4)
                    if eb["confidence_count"]
                    else None
                ),
                "avg_latency_ms": (
                    round(eb["latency_weighted"] / eb["latency_weight"])
                    if eb["latency_weight"]
                    else None
                ),
            }
        )

    trend = [
        {
            "date": (start_date + timedelta(days=i)).isoformat(),
            "dau": len(daily_users.get(start_date + timedelta(days=i), set())),
            "runs": int(daily_runs.get(start_date + timedelta(days=i), 0)),
        }
        for i in range(safe_days)
    ]

    cache_hit_rate = (
        round(total_cache_read_tokens / total_prompt_tokens, 4)
        if total_prompt_tokens > 0
        else None
    )
    return {
        "window_days": safe_days,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "rollup_rows": rollup_rows_total,
        "dau_trend": trend,
        "ai_cost": {
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "total_tokens": total_tokens,
            "cache_read_tokens": total_cache_read_tokens,
            "cache_hit_rate": cache_hit_rate,
            "avg_llm_steps": (
                round(total_llm_steps_sum / total_llm_steps_count, 2)
                if total_llm_steps_count
                else None
            ),
            "first_step_ms_p95": _weighted_percentile(first_step_samples, 0.95),
            "est_cost_cny": _estimate_cost_cny(
                prompt_tokens=total_prompt_tokens,
                cache_read_tokens=total_cache_read_tokens,
                completion_tokens=total_completion_tokens,
            ),
        },
        "agent_slices": agent_out,
        "extract_slices": extract_out,
        "confusion_matrix": {
            "category_diffs": [
                {"transition": k, "count": v} for k, v in category_diffs.most_common(20)
            ],
            "layer_diffs": [
                {"transition": k, "count": v} for k, v in layer_diffs.most_common(20)
            ],
        },
    }


def _git_last_commit(path: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "log", "-1", "--format=%H", "--", str(path)],
            cwd=str(path.parent),
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0:
            sha = proc.stdout.strip()
            return sha or None
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def list_prompt_versions() -> list[dict[str, Any]]:
    """只读盘点 `backend/prompts/*.md` Git 真源（绝不提供在线编辑）。"""
    if not PROMPTS_DIR.exists():
        return []
    items: list[dict[str, Any]] = []
    for file_path in sorted(PROMPTS_DIR.glob("*.md")):
        content = file_path.read_bytes()
        stem = file_path.stem
        parts = stem.split("_", 1)
        version = parts[0] if parts and parts[0].startswith("v") else "unknown"
        group = parts[1] if len(parts) > 1 else stem
        items.append(
            {
                "filename": file_path.name,
                "prompt_version": version,
                "group": group,
                "sha256_hash": hashlib.sha256(content).hexdigest(),
                "size_bytes": len(content),
                "git_commit": _git_last_commit(file_path),
                "readonly": True,
            }
        )
    return items


# ── v1.1.6 评测飞轮自动化：高频 user_edits 聚类与一键升格 ────────────────────

_FLYWHEEL_VALID_SUITES = frozenset({"harness", "rag", "extract", "recommend", "perception"})
_FLYWHEEL_DATASET_NAME = "flywheel-user-edits"
_FLYWHEEL_DATASET_VERSION = "v1.0"
_SAFE_TOKEN_MAX = 40
_SAFE_ENUM_TOKEN_RE = re.compile(r"^[a-z0-9_-]+$")

_KIND_PREFIX: dict[str, str] = {
    "category_drift": "CAT",
    "layer_drift": "LAY",
    "category_feedback": "FB",
    "scene_role_drift": "SR",
}

_ACTION_LABELS_ZH: dict[str, str] = {
    "edited": "被高频修改",
    "rejected": "被高频驳回",
    "revoked": "被高频撤销",
}


def _clean_enum_token(raw: Any) -> str:
    txt = str(raw or "").strip().lower()
    if not txt:
        return "none"
    if not _SAFE_ENUM_TOKEN_RE.fullmatch(txt):
        return "unknown"
    return txt[:_SAFE_TOKEN_MAX]


def _parse_transition_pair(raw: str) -> tuple[str, str] | None:
    if "->" not in raw:
        return None
    left, right = raw.split("->", 1)
    src = _clean_enum_token(left)
    dst = _clean_enum_token(right)
    if not src or not dst or src == dst:
        return None
    return src, dst


def _normalize_negative_action(raw: str) -> str | None:
    low = raw.strip().lower()
    for canonical in ("edited", "rejected", "revoked"):
        if low in _EDIT_COUNT_ALIASES[canonical]:
            return canonical
    return None


def extract_user_edit_signals(user_edits: dict[str, Any] | None) -> list[dict[str, Any]]:
    """从单条 `extraction_logs.user_edits` 提取严格零隐私的枚举纠偏信号。"""
    if not isinstance(user_edits, dict):
        return []
    signals: list[dict[str, Any]] = []

    # 1) 分类迁移 category_diffs
    cat_counter: Counter[str] = Counter()
    _accumulate_diff_entries(user_edits.get("category_diffs"), cat_counter)
    for pair, cnt in cat_counter.items():
        parsed = _parse_transition_pair(pair)
        if parsed and cnt > 0:
            src, dst = parsed
            signals.append(
                {
                    "kind": "category_drift",
                    "pattern_key": f"category:{src}->{dst}",
                    "from_value": src,
                    "to_value": dst,
                    "count": int(cnt),
                }
            )

    # 2) 层级迁移 layer_diffs
    layer_counter: Counter[str] = Counter()
    _accumulate_diff_entries(user_edits.get("layer_diffs"), layer_counter)
    for pair, cnt in layer_counter.items():
        parsed = _parse_transition_pair(pair)
        if parsed and cnt > 0:
            src, dst = parsed
            signals.append(
                {
                    "kind": "layer_drift",
                    "pattern_key": f"layer:{src}->{dst}",
                    "from_value": src,
                    "to_value": dst,
                    "count": int(cnt),
                }
            )

    # 3) 按类别的负向处置（edit / reject / revoke）
    by_cat = user_edits.get("by_category")
    if isinstance(by_cat, dict):
        for raw_cat, bucket in by_cat.items():
            if not isinstance(bucket, dict):
                continue
            cat = _clean_enum_token(raw_cat)
            merged_actions: Counter[str] = Counter()
            for raw_act, raw_cnt in bucket.items():
                norm_act = _normalize_negative_action(str(raw_act))
                if (
                    norm_act
                    and isinstance(raw_cnt, int | float)
                    and not isinstance(raw_cnt, bool)
                    and raw_cnt > 0
                ):
                    merged_actions[norm_act] += int(raw_cnt)
            for act, cnt in merged_actions.items():
                signals.append(
                    {
                        "kind": "category_feedback",
                        "pattern_key": f"feedback:{cat}:{act}",
                        "from_value": cat,
                        "to_value": act,
                        "count": int(cnt),
                    }
                )

    # 4) events 中的 scene_role 迁移（仅白名单枚举字段，绝不读自由文本）
    events = user_edits.get("events")
    if isinstance(events, list):
        sr_counter: Counter[tuple[str, str]] = Counter()
        for ev in events:
            if not isinstance(ev, dict):
                continue
            before = ev.get("before") if isinstance(ev.get("before"), dict) else None
            after = ev.get("after") if isinstance(ev.get("after"), dict) else None
            if before and after and ("scene_role" in before or "scene_role" in after):
                src = _clean_enum_token(before.get("scene_role"))
                dst = _clean_enum_token(after.get("scene_role"))
                if src != dst:
                    sr_counter[(src, dst)] += 1
        for (src, dst), cnt in sr_counter.items():
            signals.append(
                {
                    "kind": "scene_role_drift",
                    "pattern_key": f"scene_role:{src}->{dst}",
                    "from_value": src,
                    "to_value": dst,
                    "count": int(cnt),
                }
            )

    return signals


def build_candidate_key(kind: str, pattern_key: str) -> str:
    """为高频纠偏聚类生成确定性 `case_code` 级候选键。"""
    prefix = _KIND_PREFIX.get(kind, "PAT")
    digest = hashlib.sha256(f"{kind}|{pattern_key}".encode()).hexdigest()[:10]
    return f"FLY-{prefix}-{digest}"


def _candidate_title(kind: str, from_value: str, to_value: str) -> str:
    if kind == "category_drift":
        return f"分类误判聚类：{from_value} → {to_value}"
    if kind == "layer_drift":
        return f"层级误判聚类：{from_value} → {to_value}"
    if kind == "scene_role_drift":
        return f"感知角色纠偏：{from_value} → {to_value}"
    act_zh = _ACTION_LABELS_ZH.get(to_value, to_value)
    return f"类别负反馈聚类：{from_value} {act_zh}"


async def cluster_eval_candidates(
    *,
    days: int = 30,
    min_count: int = 2,
    limit: int = 30,
    include_promoted: bool = True,
    raw_session: AsyncSession | None = None,
) -> dict[str, Any]:
    """跨租户聚类高频 `user_edits` 纠偏为 `pending_eval_candidates`（零原文、零 RLS 旁路）。"""
    safe_days = max(1, min(90, int(days)))
    safe_min = max(1, min(100, int(min_count)))
    safe_limit = max(1, min(100, int(limit)))

    end_date = local_today()
    start_date = end_date - timedelta(days=safe_days - 1)
    start_utc, _ = _day_bounds_utc(start_date)
    _, end_utc = _day_bounds_utc(end_date)

    async with SessionLocal() as probe:
        user_ids = list((await probe.execute(select(User.id))).scalars().all())

    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    total_logs_scanned = 0

    for uid in user_ids:
        async with scoped_session(uid) as session:
            rows = (
                await session.execute(
                    select(
                        ExtractionLog.user_edits,
                        ExtractionLog.prompt_version,
                        ExtractionLog.model_name,
                        ExtractionLog.created_at,
                    ).where(
                        ExtractionLog.created_at >= start_utc,
                        ExtractionLog.created_at < end_utc,
                        ExtractionLog.user_edits.is_not(None),
                    )
                )
            ).all()
            for user_edits, prompt_version, model_name, created_at in rows:
                total_logs_scanned += 1
                for sig in extract_user_edit_signals(user_edits):
                    bkey = (sig["kind"], sig["pattern_key"])
                    bucket = buckets.setdefault(
                        bkey,
                        {
                            "kind": sig["kind"],
                            "pattern_key": sig["pattern_key"],
                            "from_value": sig["from_value"],
                            "to_value": sig["to_value"],
                            "occurrence_count": 0,
                            "tenants": set(),
                            "prompt_versions": set(),
                            "models": set(),
                            "last_seen_at": None,
                        },
                    )
                    bucket["occurrence_count"] += sig["count"]
                    bucket["tenants"].add(uid)
                    if prompt_version:
                        bucket["prompt_versions"].add(str(prompt_version)[:32])
                    if model_name:
                        bucket["models"].add(str(model_name)[:64])
                    if created_at is not None and (
                        bucket["last_seen_at"] is None or created_at > bucket["last_seen_at"]
                    ):
                        bucket["last_seen_at"] = created_at

    # 查询全局 eval_cases 判断哪些聚类已升格
    candidate_keys = [build_candidate_key(k, p) for (k, p) in buckets]
    promoted_map: dict[str, int] = {}
    if candidate_keys:
        if raw_session is not None:
            rows = (
                await raw_session.execute(
                    select(EvalCase.case_code, EvalCase.id).where(
                        EvalCase.case_code.in_(candidate_keys)
                    )
                )
            ).all()
        else:
            async with SessionLocal() as probe:
                rows = (
                    await probe.execute(
                        select(EvalCase.case_code, EvalCase.id).where(
                            EvalCase.case_code.in_(candidate_keys)
                        )
                    )
                ).all()
        for code, cid in rows:
            if code and cid is not None:
                promoted_map[str(code)] = int(cid)

    candidates: list[dict[str, Any]] = []
    for bucket in buckets.values():
        if bucket["occurrence_count"] < safe_min:
            continue
        ckey = build_candidate_key(bucket["kind"], bucket["pattern_key"])
        promoted_case_id = promoted_map.get(ckey)
        status_val = "promoted" if promoted_case_id is not None else "pending"
        if not include_promoted and status_val == "promoted":
            continue
        last_seen = bucket["last_seen_at"]
        candidates.append(
            {
                "candidate_key": ckey,
                "kind": bucket["kind"],
                "pattern_key": bucket["pattern_key"],
                "title": _candidate_title(
                    bucket["kind"], bucket["from_value"], bucket["to_value"]
                ),
                "from_value": bucket["from_value"],
                "to_value": bucket["to_value"],
                "occurrence_count": bucket["occurrence_count"],
                "affected_tenants": len(bucket["tenants"]),
                "prompt_versions": sorted(bucket["prompt_versions"]),
                "models": sorted(bucket["models"]),
                "last_seen_at": last_seen.isoformat() if last_seen else None,
                "suggested_suite": "extract",
                "suggested_case_code": ckey,
                "suggested_tags": [
                    "flywheel",
                    "user_edits",
                    bucket["kind"],
                    bucket["from_value"],
                ],
                "status": status_val,
                "promoted_case_id": promoted_case_id,
            }
        )

    candidates.sort(
        key=lambda item: (
            0 if item["status"] == "pending" else 1,
            -item["occurrence_count"],
            -item["affected_tenants"],
            item["pattern_key"],
        )
    )
    sliced = candidates[:safe_limit]
    return {
        "window_days": safe_days,
        "min_count": safe_min,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "total_logs_scanned": total_logs_scanned,
        "pending_eval_candidates": sliced,
        "pending_count": sum(1 for c in sliced if c["status"] == "pending"),
        "promoted_count": sum(1 for c in sliced if c["status"] == "promoted"),
    }


async def promote_eval_candidate(
    session: AsyncSession,
    *,
    candidate_key: str,
    pattern_key: str,
    kind: str,
    from_value: str | None = None,
    to_value: str | None = None,
    occurrence_count: int = 1,
    prompt_versions: list[str] | None = None,
    suite: str = "extract",
    dataset_id: int | None = None,
    case_code: str | None = None,
    title: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """将高频 `user_edits` 聚类候选幂等升格为黄金回归用例 `eval_cases`。"""
    if suite not in _FLYWHEEL_VALID_SUITES:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的评测套件：{suite}", status_code=400)

    clean_kind = (kind or "").strip()
    clean_pattern = (pattern_key or "").strip()
    if clean_kind not in _KIND_PREFIX:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, f"不支持的候选类型：{clean_kind}", status_code=400
        )
    if not clean_pattern:
        raise AppError(ErrorCode.VALIDATION_ERROR, "pattern_key 不能为空", status_code=400)

    expected_key = build_candidate_key(clean_kind, clean_pattern)
    provided_key = (candidate_key or "").strip()
    if provided_key and provided_key != expected_key:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "candidate_key 与 kind/pattern_key 不匹配",
            status_code=400,
        )
    if case_code is not None and case_code.strip() and case_code.strip() != expected_key:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "case_code 必须与服务端派生的 candidate_key 一致",
            status_code=400,
        )
    resolved_code = expected_key

    if dataset_id is not None:
        ds = await session.get(EvalDataset, dataset_id)
        if ds is None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到目标评测数据集", status_code=404)
    else:
        ds = (
            await session.execute(
                select(EvalDataset).where(
                    EvalDataset.suite == suite,
                    EvalDataset.name == _FLYWHEEL_DATASET_NAME,
                    EvalDataset.version == _FLYWHEEL_DATASET_VERSION,
                )
            )
        ).scalar_one_or_none()
        if ds is None:
            try:
                async with session.begin_nested():
                    ds = EvalDataset(
                        suite=suite,
                        name=_FLYWHEEL_DATASET_NAME,
                        version=_FLYWHEEL_DATASET_VERSION,
                        kind="regression",
                        description="线上 user_edits 高频纠偏聚类自动升格回归集（零原文隐私）",
                    )
                    session.add(ds)
                    await session.flush()
            except IntegrityError:
                ds = (
                    await session.execute(
                        select(EvalDataset).where(
                            EvalDataset.suite == suite,
                            EvalDataset.name == _FLYWHEEL_DATASET_NAME,
                            EvalDataset.version == _FLYWHEEL_DATASET_VERSION,
                        )
                    )
                ).scalar_one()

    existing = (
        await session.execute(
            select(EvalCase).where(
                EvalCase.dataset_id == ds.id,
                EvalCase.case_code == resolved_code,
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        return {
            "promoted": True,
            "created": False,
            "dataset_id": ds.id,
            "case_id": existing.id,
            "case_code": existing.case_code,
            "candidate_key": resolved_code,
            "status": "promoted",
        }

    safe_from = _clean_enum_token(from_value) if from_value else "unknown"
    safe_to = _clean_enum_token(to_value) if to_value else "unknown"
    resolved_title = (title or _candidate_title(clean_kind, safe_from, safe_to)).strip()[:120]
    resolved_tags = list(
        dict.fromkeys(
            str(t).strip()[:32]
            for t in (tags or ["flywheel", "user_edits", clean_kind, safe_from])
            if str(t).strip()
        )
    )
    assertions: dict[str, Any] = {
        "flywheel_source": "user_edits",
        "kind": clean_kind,
        "pattern_key": clean_pattern[:80],
    }
    if clean_kind == "category_drift":
        assertions["expected_category"] = safe_to
        assertions["avoid_category"] = safe_from
    elif clean_kind == "layer_drift":
        assertions["expected_layer"] = safe_to
        assertions["avoid_layer"] = safe_from
    elif clean_kind == "scene_role_drift":
        assertions["expected_scene_role"] = safe_to
    else:
        assertions["flagged_category"] = safe_from
        assertions["negative_action"] = safe_to

    case = EvalCase(
        dataset_id=ds.id or 0,
        case_code=resolved_code,
        title=resolved_title,
        tags=resolved_tags,
        fixture_seed={},
        input_payload={
            "source": "user_edits_flywheel",
            "candidate_key": resolved_code,
            "kind": clean_kind,
            "pattern_key": clean_pattern[:80],
            "from_value": safe_from,
            "to_value": safe_to,
            "occurrence_count": max(1, int(occurrence_count)),
            "prompt_versions": [str(v)[:32] for v in (prompt_versions or [])[:10]],
        },
        assertions=assertions,
        judge_rubric="验证高频纠偏模式不再复现，输出类别与分层符合预期规范。",
        is_active=True,
    )
    try:
        async with session.begin_nested():
            session.add(case)
            await session.flush()
    except IntegrityError:
        existing_race = (
            await session.execute(
                select(EvalCase).where(
                    EvalCase.dataset_id == ds.id,
                    EvalCase.case_code == resolved_code,
                )
            )
        ).scalar_one_or_none()
        if existing_race is None:
            raise
        return {
            "promoted": True,
            "created": False,
            "dataset_id": ds.id,
            "case_id": existing_race.id,
            "case_code": existing_race.case_code,
            "candidate_key": resolved_code,
            "status": "promoted",
        }

    await session.commit()
    await session.refresh(case)
    logger.info(
        "eval_flywheel_promoted case_id=%s suite=%s kind=%s",
        case.id,
        ds.suite,
        clean_kind,
    )
    return {
        "promoted": True,
        "created": True,
        "dataset_id": ds.id,
        "case_id": case.id,
        "case_code": case.case_code,
        "candidate_key": resolved_code,
        "status": "promoted",
    }
