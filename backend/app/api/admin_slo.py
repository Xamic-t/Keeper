"""Owner 只读 SLO 与 PostgreSQL 索引健康路由（v1.1.8）。

单函数严格 ≤30 行，只做参数解析、鉴权与响应封装。
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_session, require_owner
from app.services import slo as slo_service

router = APIRouter(prefix="/admin/slo", tags=["admin"])


class ApiSloOut(BaseModel):
    sample_count: int
    error_count: int
    error_rate: float
    p50_ms: int | None = None
    p95_ms: int | None = None
    status: str


class LlmSloOut(BaseModel):
    total_runs: int
    failed_runs: int
    degraded_runs: int
    error_rate: float
    p50_ms: int | None = None
    p95_ms: int | None = None
    extraction_count: int
    extraction_failed: int
    extraction_p50_ms: int | None = None
    extraction_p95_ms: int | None = None
    status: str


class JobQueueSloOut(BaseModel):
    pending: int
    running: int
    failed: int
    stale_running: int
    oldest_pending_age_s: int
    status: str


class PgTableHealthOut(BaseModel):
    table: str
    live_tuples: int
    dead_tuples: int
    dead_ratio_pct: float
    seq_scan: int
    idx_scan: int
    index_usage_pct: float | None = None
    seq_scan_heavy: bool
    bloat_warning: bool


class PgUnusedIndexOut(BaseModel):
    table: str
    index: str
    idx_scan: int
    size_bytes: int


class PgSlowQueryItemOut(BaseModel):
    query_id: str
    calls: int
    mean_ms: float
    max_ms: float


class PgSlowQueriesOut(BaseModel):
    source: str
    active_slow_count: int
    top_mean_ms: list[PgSlowQueryItemOut]


class PgHealthOut(BaseModel):
    available: bool
    cache_hit_ratio: float | None = None
    tables: list[PgTableHealthOut]
    unused_indexes: list[PgUnusedIndexOut]
    slow_queries: PgSlowQueriesOut
    warnings: list[str]


class SloHealthOut(BaseModel):
    overall_status: str
    window_hours: int
    slo_targets: dict[str, Any]
    api: ApiSloOut
    llm: LlmSloOut
    job_queue: JobQueueSloOut
    postgres: PgHealthOut
    generated_at: str


@router.get(
    "/health",
    response_model=DataResponse[SloHealthOut],
    summary="SLO 与 PostgreSQL 索引健康面板（仅 owner）",
)
async def get_slo_health(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
    window_hours: int = Query(default=24, ge=1, le=168),
) -> dict[str, Any]:
    """返回 API/LLM 分位延迟、错误率、队列深度及 PG 表索引只读健康指标。"""
    data = await slo_service.get_slo_health(session, window_hours=window_hours)
    return ok(SloHealthOut(**data))
