"""SLO 与 PostgreSQL 索引/表健康观测服务（v1.1.8）。

红线：
  ① 严禁 import fastapi
  ② 跨租户业务表统计一律逐账号走 `db.scoped_session(user_id)`，零 RLS 旁路
  ③ PostgreSQL 统计查询只读 `pg_stat_*` 系统视图，不暴露任何 SQL 参数或用户 PII，
     权限不足或扩展未启用时优雅降级返回 fallback，绝不抛 500
"""

from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, scoped_session
from app.models.agent_run import AgentRun
from app.models.job import BackgroundJob
from app.models.log import ExtractionLog
from app.models.user import User

logger = logging.getLogger(__name__)

# SLO 参考阈值
SLO_TARGETS: dict[str, Any] = {
    "api_p95_ms": 500,
    "llm_p95_ms": 15000,
    "extraction_p95_ms": 20000,
    "error_rate_max": 0.05,
    "max_pending_jobs": 50,
    "max_stale_jobs": 0,
}

_STALE_LOCK_SECONDS = 300
_MAX_API_SAMPLES = 2000
# 跨租户 SLO 统计严守逐账号 scoped_session 隔离（零 RLS 旁路），设上限防止 N+1 拖慢后台面板
_MAX_SLO_USERS = 500


@dataclass(frozen=True, slots=True)
class ApiSample:
    """单条脱敏 API 延迟样本（仅保留路径模板、状态码、耗时与时间戳）。"""

    recorded_at: datetime
    status_code: int
    latency_ms: int


_API_SAMPLES: deque[ApiSample] = deque(maxlen=_MAX_API_SAMPLES)


def record_api_sample(
    status_code: int, latency_ms: int, *, recorded_at: datetime | None = None
) -> None:
    """写入一条内存滑动窗口 API 延迟样本。"""
    _API_SAMPLES.append(
        ApiSample(
            recorded_at=recorded_at or datetime.now(UTC),
            status_code=int(status_code),
            latency_ms=max(0, int(latency_ms)),
        )
    )


def clear_api_samples() -> None:
    """清空内存 API 样本窗口（测试夹具用）。"""
    _API_SAMPLES.clear()


def _percentile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1))
    return int(ordered[idx])


def _compute_api_slo(window_hours: int) -> dict[str, Any]:
    cutoff = datetime.now(UTC) - timedelta(hours=window_hours)
    samples = [item for item in _API_SAMPLES if item.recorded_at >= cutoff]
    if not samples:
        return {
            "sample_count": 0,
            "error_count": 0,
            "error_rate": 0.0,
            "p50_ms": None,
            "p95_ms": None,
            "status": "no_data",
        }

    latencies = [item.latency_ms for item in samples]
    errors = sum(1 for item in samples if item.status_code >= 500)
    error_rate = round(errors / len(samples), 4)
    p50 = _percentile(latencies, 0.50)
    p95 = _percentile(latencies, 0.95)

    status = "healthy"
    if error_rate > SLO_TARGETS["error_rate_max"] * 2 or (
        p95 is not None and p95 > SLO_TARGETS["api_p95_ms"] * 2
    ):
        status = "critical"
    elif error_rate > SLO_TARGETS["error_rate_max"] or (
        p95 is not None and p95 > SLO_TARGETS["api_p95_ms"]
    ):
        status = "degraded"

    return {
        "sample_count": len(samples),
        "error_count": errors,
        "error_rate": error_rate,
        "p50_ms": p50,
        "p95_ms": p95,
        "status": status,
    }


async def _collect_user_slo_metrics(
    user_id: int, cutoff: datetime, stale_cutoff: datetime
) -> dict[str, Any]:
    async with scoped_session(user_id) as scoped:
        run_rows = (
            await scoped.execute(
                select(AgentRun.latency_ms, AgentRun.status).where(
                    AgentRun.started_at >= cutoff
                )
            )
        ).all()

        ext_rows = (
            await scoped.execute(
                select(ExtractionLog.latency_ms, ExtractionLog.parsed_output).where(
                    ExtractionLog.created_at >= cutoff
                )
            )
        ).all()

        job_counts = (
            await scoped.execute(
                select(BackgroundJob.status, func.count())
                .where(BackgroundJob.status.in_(("pending", "running", "failed")))
                .group_by(BackgroundJob.status)
            )
        ).all()

        stale_running = int(
            (
                await scoped.execute(
                    select(func.count())
                    .select_from(BackgroundJob)
                    .where(
                        BackgroundJob.status == "running",
                        BackgroundJob.locked_at.is_not(None),
                        BackgroundJob.locked_at < stale_cutoff,
                    )
                )
            ).scalar_one()
            or 0
        )

        oldest_pending = (
            await scoped.execute(
                select(func.min(BackgroundJob.created_at)).where(
                    BackgroundJob.status == "pending"
                )
            )
        ).scalar_one_or_none()

    job_map = {str(st): int(cnt) for st, cnt in job_counts}
    return {
        "llm_latencies": [int(lat) for lat, _ in run_rows if lat is not None and lat >= 0],
        "llm_total": len(run_rows),
        "llm_failed": sum(1 for _, st in run_rows if st == "failed"),
        "llm_degraded": sum(1 for _, st in run_rows if st == "degraded"),
        "ext_latencies": [int(lat) for lat, _ in ext_rows if lat is not None and lat >= 0],
        "ext_total": len(ext_rows),
        "ext_failed": sum(1 for _, parsed in ext_rows if parsed is None),
        "jobs_pending": job_map.get("pending", 0),
        "jobs_running": job_map.get("running", 0),
        "jobs_failed": job_map.get("failed", 0),
        "jobs_stale_running": stale_running,
        "oldest_pending": oldest_pending,
    }


async def _collect_pg_health() -> dict[str, Any]:
    """只读采集 PostgreSQL 表扫描、索引使用、缓存命中与慢查询概览，失败自动降级。"""
    result: dict[str, Any] = {
        "available": False,
        "cache_hit_ratio": None,
        "tables": [],
        "unused_indexes": [],
        "slow_queries": {
            "source": "unavailable",
            "active_slow_count": 0,
            "top_mean_ms": [],
        },
        "warnings": [],
    }
    try:
        async with SessionLocal() as raw:
            warnings: list[str] = []

            # 1) 缓存命中率（pg_stat_database，当前库；子事务隔离避免单条权限报错污染整事务）
            try:
                async with raw.begin_nested():
                    hit_row = (
                        await raw.execute(
                            text(
                                """
                                SELECT
                                    CASE
                                        WHEN (blks_hit + blks_read) > 0
                                        THEN ROUND(
                                            (blks_hit::numeric / (blks_hit + blks_read)) * 100, 2
                                        )
                                        ELSE 100.0
                                    END AS hit_ratio
                                FROM pg_stat_database
                                WHERE datname = current_database()
                                """
                            )
                        )
                    ).first()
                    if hit_row is not None and hit_row[0] is not None:
                        result["cache_hit_ratio"] = float(hit_row[0])
            except Exception as exc:  # noqa: BLE001 - 权限受限时仅降级该项
                warnings.append(f"pg_stat_database_unavailable:{type(exc).__name__}")

            # 2) 用户表扫描与死元组健康（只看 public schema）
            tables: list[dict[str, Any]] = []
            try:
                async with raw.begin_nested():
                    table_rows = (
                        await raw.execute(
                            text(
                                """
                                SELECT
                                    relname,
                                    COALESCE(n_live_tup, 0) AS live_tuples,
                                    COALESCE(n_dead_tup, 0) AS dead_tuples,
                                    COALESCE(seq_scan, 0) AS seq_scan,
                                    COALESCE(idx_scan, 0) AS idx_scan
                                FROM pg_stat_user_tables
                                WHERE schemaname = 'public'
                                ORDER BY
                                    (COALESCE(n_live_tup, 0) + COALESCE(n_dead_tup, 0)) DESC,
                                    relname
                                LIMIT 20
                                """
                            )
                        )
                    ).mappings().all()
                    for row in table_rows:
                        live = int(row["live_tuples"])
                        dead = int(row["dead_tuples"])
                        seq_scan = int(row["seq_scan"])
                        idx_scan = int(row["idx_scan"])
                        total_scans = seq_scan + idx_scan
                        idx_usage = (
                            round((idx_scan / total_scans) * 100, 1) if total_scans > 0 else None
                        )
                        dead_ratio = (
                            round((dead / (live + dead)) * 100, 1) if (live + dead) > 0 else 0.0
                        )
                        seq_heavy = (
                            live >= 500 and seq_scan > idx_scan and (idx_usage or 0.0) < 50.0
                        )
                        bloat_warn = (live + dead) >= 1000 and dead_ratio >= 20.0
                        if seq_heavy:
                            warnings.append(f"table_seq_scan_heavy:{row['relname']}")
                        if bloat_warn:
                            warnings.append(f"table_dead_tuples_high:{row['relname']}")
                        tables.append(
                            {
                                "table": str(row["relname"]),
                                "live_tuples": live,
                                "dead_tuples": dead,
                                "dead_ratio_pct": dead_ratio,
                                "seq_scan": seq_scan,
                                "idx_scan": idx_scan,
                                "index_usage_pct": idx_usage,
                                "seq_scan_heavy": seq_heavy,
                                "bloat_warning": bloat_warn,
                            }
                        )
            except Exception as exc:  # noqa: BLE001 - 权限受限时仅降级该项
                warnings.append(f"pg_stat_user_tables_unavailable:{type(exc).__name__}")
            result["tables"] = tables

            # 3) 低频/未使用非主键非唯一索引
            try:
                async with raw.begin_nested():
                    unused_rows = (
                        await raw.execute(
                            text(
                                """
                                SELECT
                                    s.relname AS table_name,
                                    s.indexrelname AS index_name,
                                    COALESCE(s.idx_scan, 0) AS idx_scan,
                                    pg_relation_size(s.indexrelid) AS size_bytes
                                FROM pg_stat_user_indexes s
                                JOIN pg_index i ON i.indexrelid = s.indexrelid
                                WHERE s.schemaname = 'public'
                                  AND NOT i.indisprimary
                                  AND NOT i.indisunique
                                  AND COALESCE(s.idx_scan, 0) = 0
                                ORDER BY pg_relation_size(s.indexrelid) DESC, s.indexrelname
                                LIMIT 15
                                """
                            )
                        )
                    ).mappings().all()
                    result["unused_indexes"] = [
                        {
                            "table": str(r["table_name"]),
                            "index": str(r["index_name"]),
                            "idx_scan": int(r["idx_scan"]),
                            "size_bytes": int(r["size_bytes"] or 0),
                        }
                        for r in unused_rows
                    ]
            except Exception as exc:  # noqa: BLE001 - 权限受限时仅降级该项
                warnings.append(f"pg_stat_user_indexes_unavailable:{type(exc).__name__}")

            # 4) 当前慢查询数量（绝不返回 query 原文，防止泄漏客户信息；独立 savepoint）
            active_slow = 0
            slow_source = "pg_stat_activity"
            try:
                async with raw.begin_nested():
                    active_slow = int(
                        (
                            await raw.execute(
                                text(
                                    """
                                    SELECT count(*)
                                    FROM pg_stat_activity
                                    WHERE datname = current_database()
                                      AND state = 'active'
                                      AND pid <> pg_backend_pid()
                                      AND now() - query_start > interval '2 seconds'
                                    """
                                )
                            )
                        ).scalar_one()
                        or 0
                    )
            except Exception:  # noqa: BLE001 - 权限受限时降级为 0 且不中止事务
                active_slow = 0
                slow_source = "pg_stat_activity_unavailable"

            top_mean: list[dict[str, Any]] = []
            try:
                async with raw.begin_nested():
                    has_pgss = (
                        await raw.execute(
                            text(
                                "SELECT EXISTS(SELECT 1 FROM pg_extension "
                                "WHERE extname = 'pg_stat_statements')"
                            )
                        )
                    ).scalar_one()
                    if has_pgss:
                        pgss_rows = (
                            await raw.execute(
                                text(
                                    """
                                    SELECT
                                        queryid::text AS query_id,
                                        calls,
                                        ROUND(mean_exec_time::numeric, 2) AS mean_ms,
                                        ROUND(max_exec_time::numeric, 2) AS max_ms
                                    FROM pg_stat_statements
                                    WHERE dbid = (
                                        SELECT oid FROM pg_database
                                        WHERE datname = current_database()
                                    )
                                    ORDER BY mean_exec_time DESC
                                    LIMIT 5
                                    """
                                )
                            )
                        ).mappings().all()
                        slow_source = "pg_stat_statements"
                        top_mean = [
                            {
                                "query_id": str(r["query_id"]),
                                "calls": int(r["calls"]),
                                "mean_ms": float(r["mean_ms"]),
                                "max_ms": float(r["max_ms"]),
                            }
                            for r in pgss_rows
                        ]
            except Exception:  # noqa: BLE001 - 扩展未加载或无权限时静默降级且不中止事务
                slow_source = "pg_stat_activity_fallback"

            result["slow_queries"] = {
                "source": slow_source,
                "active_slow_count": active_slow,
                "top_mean_ms": top_mean,
            }
            if active_slow > 0:
                warnings.append(f"active_slow_queries:{active_slow}")
            result["warnings"] = warnings
            result["available"] = True
    except Exception as exc:  # noqa: BLE001 - 降级返回，不阻塞健康面板
        logger.warning("pg_health_query_degraded error=%s", type(exc).__name__)
        result["warnings"] = [f"pg_stat_unavailable:{type(exc).__name__}"]

    return result


async def get_slo_health(
    session: AsyncSession, *, window_hours: int = 24
) -> dict[str, Any]:
    """汇总 API/LLM 延迟与错误率、后台队列深度以及 PostgreSQL 索引与慢查询健康。"""
    hours = max(1, min(int(window_hours), 168))
    now = datetime.now(UTC)
    cutoff = now - timedelta(hours=hours)
    stale_cutoff = now - timedelta(seconds=_STALE_LOCK_SECONDS)

    user_ids = [
        int(uid)
        for uid in (
            await session.execute(
                select(User.id)
                .where(User.is_active.is_(True))
                .order_by(User.id.asc())
                .limit(_MAX_SLO_USERS)
            )
        )
        .scalars()
        .all()
        if uid is not None
    ]
    if len(user_ids) >= _MAX_SLO_USERS:
        logger.warning("slo_health user sampling capped limit=%s", _MAX_SLO_USERS)

    llm_latencies: list[int] = []
    llm_total = 0
    llm_failed = 0
    llm_degraded = 0
    ext_latencies: list[int] = []
    ext_total = 0
    ext_failed = 0
    jobs_pending = 0
    jobs_running = 0
    jobs_failed = 0
    jobs_stale = 0
    oldest_pending: datetime | None = None

    for uid in user_ids:
        part = await _collect_user_slo_metrics(uid, cutoff, stale_cutoff)
        llm_latencies.extend(part["llm_latencies"])
        llm_total += part["llm_total"]
        llm_failed += part["llm_failed"]
        llm_degraded += part["llm_degraded"]
        ext_latencies.extend(part["ext_latencies"])
        ext_total += part["ext_total"]
        ext_failed += part["ext_failed"]
        jobs_pending += part["jobs_pending"]
        jobs_running += part["jobs_running"]
        jobs_failed += part["jobs_failed"]
        jobs_stale += part["jobs_stale_running"]
        cand = part["oldest_pending"]
        if cand is not None and (oldest_pending is None or cand < oldest_pending):
            oldest_pending = cand

    api_slo = _compute_api_slo(hours)

    llm_error_rate = round(llm_failed / llm_total, 4) if llm_total > 0 else 0.0
    llm_p50 = _percentile(llm_latencies, 0.50)
    llm_p95 = _percentile(llm_latencies, 0.95)
    ext_p50 = _percentile(ext_latencies, 0.50)
    ext_p95 = _percentile(ext_latencies, 0.95)

    llm_status = "healthy" if llm_total > 0 else "no_data"
    if llm_total > 0:
        if llm_error_rate > SLO_TARGETS["error_rate_max"] * 2 or (
            llm_p95 is not None and llm_p95 > SLO_TARGETS["llm_p95_ms"] * 2
        ):
            llm_status = "critical"
        elif llm_error_rate > SLO_TARGETS["error_rate_max"] or (
            llm_p95 is not None and llm_p95 > SLO_TARGETS["llm_p95_ms"]
        ):
            llm_status = "degraded"

    oldest_pending_age_s = (
        max(0, int((now - oldest_pending).total_seconds()))
        if oldest_pending is not None
        else 0
    )
    queue_status = "healthy"
    if (
        jobs_stale > SLO_TARGETS["max_stale_jobs"]
        or jobs_pending > SLO_TARGETS["max_pending_jobs"] * 2
    ):
        queue_status = "critical"
    elif jobs_pending > SLO_TARGETS["max_pending_jobs"] or jobs_failed > 0:
        queue_status = "degraded"

    pg_health = await _collect_pg_health()

    statuses = [api_slo["status"], llm_status, queue_status]
    if "critical" in statuses:
        overall = "critical"
    elif "degraded" in statuses or bool(pg_health["warnings"]):
        overall = "degraded"
    else:
        overall = "healthy"

    return {
        "overall_status": overall,
        "window_hours": hours,
        "slo_targets": dict(SLO_TARGETS),
        "api": api_slo,
        "llm": {
            "total_runs": llm_total,
            "failed_runs": llm_failed,
            "degraded_runs": llm_degraded,
            "error_rate": llm_error_rate,
            "p50_ms": llm_p50,
            "p95_ms": llm_p95,
            "extraction_count": ext_total,
            "extraction_failed": ext_failed,
            "extraction_p50_ms": ext_p50,
            "extraction_p95_ms": ext_p95,
            "status": llm_status,
        },
        "job_queue": {
            "pending": jobs_pending,
            "running": jobs_running,
            "failed": jobs_failed,
            "stale_running": jobs_stale,
            "oldest_pending_age_s": oldest_pending_age_s,
            "status": queue_status,
        },
        "postgres": pg_health,
        "generated_at": now.isoformat(),
    }
