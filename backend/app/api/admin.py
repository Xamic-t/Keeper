"""管理接口：账号列表 / 建号 / 禁用或重置密码 / 后台概览（仅 owner）。

2026-11-03：管理后台从"藏在设置里的账号列表"改成独立页面（`/admin`），
所以这里多了一个 `/api/admin/overview`——给后台首页提供"每个账号的行为量"。

对应文档：docs/07-后端设计.md 5.1（管理）

规则：
  · 不能删自己
  · 不能禁用最后一个 owner
  · 建号必须由调用方指定初始密码（仓库里不留任何默认口令）

业务规则在 `services/admin.py`；本文件只做参数与响应映射。
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, PageResponse, ok, page_meta
from app.deps import CurrentUser, Pagination, get_session, require_csrf, require_owner
from app.models.user import User
from app.services import admin as admin_service
from app.services import invite as invite_service
from app.services import job_queue

router = APIRouter(prefix="/admin/users", tags=["admin"])


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str | None = None
    role: str
    is_active: bool
    last_login_at: datetime | None = None
    created_at: datetime


class UserCreateIn(BaseModel):
    username: str = Field(min_length=1, max_length=100, description="用户名 / 手机号 / 邮箱")
    display_name: str | None = Field(default=None, max_length=100)
    role: Literal["owner", "member"] = "member"
    # 以前这里有个写死的默认口令，而仓库是公开的 —— 等于公开了建号口令（评审 P2-1）。
    # 现在必须显式传，没有默认值。
    password: str = Field(min_length=8, max_length=128, description="初始密码，必须由调用方指定")


class UserUpdateIn(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    is_active: bool | None = None
    role: Literal["owner", "member"] | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)


class UserQuotaUpdateIn(BaseModel):
    plan_tier: Literal["trial", "standard", "pro", "unlimited"] | None = None
    daily_extract_limit: int | None = Field(default=None, ge=0, le=1000000)
    monthly_extract_limit: int | None = Field(default=None, ge=0, le=10000000)
    daily_chat_limit: int | None = Field(default=None, ge=0, le=1000000)
    monthly_chat_limit: int | None = Field(default=None, ge=0, le=10000000)
    daily_asr_limit: int | None = Field(default=None, ge=0, le=100000)
    monthly_asr_limit: int | None = Field(default=None, ge=0, le=1000000)
    monthly_asr_minutes_limit: int | None = Field(default=None, ge=0, le=1000000)


class UserQuotaOut(BaseModel):
    user_id: int
    plan_tier: str
    daily_extract_limit: int
    monthly_extract_limit: int
    daily_chat_limit: int
    monthly_chat_limit: int
    daily_asr_limit: int
    monthly_asr_limit: int
    monthly_asr_minutes_limit: int


def _user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id or 0,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        is_active=user.is_active,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


@router.get("", response_model=DataResponse[list[UserOut]], summary="账号列表")
async def list_users(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """列出全部账号（只有 owner 能看）。"""
    return ok([_user_out(user) for user in await admin_service.list_users(session)])


@router.post(
    "",
    response_model=DataResponse[UserOut],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
    summary="建号",
)
async def create_user(
    payload: UserCreateIn,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """新建账号。用户名重复返回 409。"""
    user = await admin_service.create_user(
        session,
        actor_id=actor.id,
        username=payload.username,
        display_name=payload.display_name,
        role=payload.role,
        password=payload.password,
    )
    return ok(_user_out(user))


@router.patch(
    "/{user_id}",
    response_model=DataResponse[UserOut],
    dependencies=[Depends(require_csrf)],
    summary="禁用 / 重置密码",
)
async def update_user(
    user_id: int,
    payload: UserUpdateIn,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """改账号状态或重置密码。"""
    user = await admin_service.update_user(
        session,
        user_id,
        actor_id=actor.id,
        display_name=payload.display_name,
        is_active=payload.is_active,
        role=payload.role,
        password=payload.password,
    )
    return ok(_user_out(user))


@router.patch(
    "/{user_id}/quota",
    response_model=DataResponse[UserQuotaOut],
    dependencies=[Depends(require_csrf)],
    summary="调整指定用户的套餐档位与 AI 配额（仅 owner）",
)
async def update_user_quota(
    user_id: int,
    payload: UserQuotaUpdateIn,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """调整租户套餐档位与日/月额度上限并记审计日志。"""
    tq = await admin_service.update_user_quota(
        session, user_id, actor_id=actor.id, **payload.model_dump()
    )
    return ok(
        UserQuotaOut(
            user_id=tq.user_id,
            plan_tier=tq.plan_tier,
            daily_extract_limit=tq.daily_extract_limit,
            monthly_extract_limit=tq.monthly_extract_limit,
            daily_chat_limit=tq.daily_chat_limit,
            monthly_chat_limit=tq.monthly_chat_limit,
            daily_asr_limit=tq.daily_asr_limit,
            monthly_asr_limit=tq.monthly_asr_limit,
            monthly_asr_minutes_limit=tq.monthly_asr_minutes_limit,
        )
    )


class AuditLogOut(BaseModel):
    id: int
    actor_id: int
    action: str
    target_id: int | None = None
    detail: dict[str, Any]
    created_at: datetime


# ── 后台概览 ─────────────────────────────────────────────
# 单独一个 router（前缀 /admin，而不是 /admin/users）：概览不是"用户资源"的一部分。
overview_router = APIRouter(prefix="/admin", tags=["admin"])


class AccountStatsOut(BaseModel):
    total: int
    owners: int
    active: int
    disabled: int


class TotalsOut(BaseModel):
    persons: int
    facts: int
    pending_confirmations: int
    todos_open: int
    ledger: int
    reminders_sent: int
    raw_inputs: int
    chat_messages: int


class UserStatsOut(TotalsOut):
    id: int | None
    username: str
    display_name: str | None = None
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None
    last_active_at: datetime | None = None


class SystemOut(BaseModel):
    app_env: str
    app_version: str
    migration: str | None = None
    today: str


class OverviewOut(BaseModel):
    accounts: AccountStatsOut
    totals: TotalsOut
    users: list[UserStatsOut]
    system: SystemOut


class QueueHealthOut(BaseModel):
    pending: int
    running: int
    failed: int
    stale_running: int


class RagHealthOut(BaseModel):
    total_chunks: int
    embedded_chunks: int
    coverage_pct: float
    catalog_chunks: int


class RawInputsHealthOut(BaseModel):
    pending: int
    processing: int
    failed: int


class SystemHealthOut(BaseModel):
    jobs: QueueHealthOut
    rag: RagHealthOut
    raw_inputs: RawInputsHealthOut
    generated_at: str


class RetryJobsOut(BaseModel):
    requeued: int


class InviteCreateIn(BaseModel):
    count: int = Field(default=1, ge=1, le=20)
    plan_tier: Literal["trial", "standard", "pro"] = "standard"
    expires_in_days: int | None = Field(default=30, ge=1, le=365)
    note: str | None = Field(default=None, max_length=120)


class InviteCodeOut(BaseModel):
    id: int
    code: str
    plan_tier: str
    note: str | None = None
    status: str
    expires_at: datetime | None = None
    created_by_username: str | None = None
    used_by: int | None = None
    used_by_username: str | None = None
    used_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime


class CommercialTotalsOut(BaseModel):
    total_users: int
    active_users_7d: int
    active_users_30d: int
    total_extract_30d: int
    total_chat_30d: int
    total_asr_minutes_30d: int
    total_estimated_cost_cny: float
    avg_acceptance_rate_pct: float | None = None
    active_invites: int
    used_invites: int


class CommercialRuntimeOut(BaseModel):
    harness_runs: int
    native_runs: int
    degraded_runs: int
    failed_runs: int
    harness_ratio_pct: float
    extraction_total: int
    extraction_fallback: int
    extraction_failed: int
    fallback_rate_pct: float
    failure_rate_pct: float
    scheduler_status: str
    last_temperature_snapshot_day: str | None = None
    last_reminder_sent_at: str | None = None
    jobs_pending: int
    jobs_failed: int


class CommercialUserOut(BaseModel):
    id: int
    username: str
    display_name: str | None = None
    role: str
    is_active: bool
    plan_tier: str
    daily_extract_limit: int
    monthly_extract_limit: int
    daily_chat_limit: int
    monthly_chat_limit: int
    daily_asr_limit: int
    monthly_asr_limit: int
    monthly_asr_minutes_limit: int
    active_7d: bool
    active_30d: bool
    active_days_30d: int
    extract_30d: int
    chat_30d: int
    asr_30d: int
    asr_minutes_30d: int
    extraction_confirmed: int
    extraction_edited: int
    extraction_rejected: int
    acceptance_rate_pct: float | None = None
    estimated_cost_cny: float


class CommercialMetricsOut(BaseModel):
    totals: CommercialTotalsOut
    runtime: CommercialRuntimeOut
    users: list[CommercialUserOut]
    generated_at: str


@overview_router.get(
    "/audit-logs",
    response_model=PageResponse[AuditLogOut],
    summary="管理员操作审计（D-8）",
)
async def list_audit_logs(
    pagination: Annotated[Pagination, Depends()],
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """谁在什么时候对谁做了什么。只有 owner 能看；只出摘要，不出密码。"""
    rows, total = await admin_service.list_audit_logs(
        session, offset=pagination.offset, limit=pagination.size
    )
    items = [
        AuditLogOut(
            id=row.id or 0,
            actor_id=row.actor_id,
            action=row.action,
            target_id=row.target_id,
            detail=row.detail,
            created_at=row.created_at,
        )
        for row in rows
    ]
    return ok(items, page_meta(total, pagination.page, pagination.size))


@overview_router.get(
    "/overview",
    response_model=DataResponse[OverviewOut],
    summary="后台概览（账号状态 + 每个账号的行为量）",
)
async def get_overview(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """只有 owner 能看。返回的是**数量**，不返回任何人的内容。"""
    data = await admin_service.overview(session)
    return ok(OverviewOut(**data))


@overview_router.get(
    "/system-health",
    response_model=DataResponse[SystemHealthOut],
    summary="系统健康与持久化任务队列状态（仅 owner）",
)
async def get_system_health(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """返回后台队列积压、RAG 向量覆盖率与异常材料计数，不含任何隐私内容。"""
    return ok(SystemHealthOut(**(await admin_service.system_health(session))))


@overview_router.post(
    "/jobs/retry-failed",
    response_model=DataResponse[RetryJobsOut],
    dependencies=[Depends(require_csrf)],
    summary="一键重试所有失败的后台任务（仅 owner）",
)
async def retry_failed_jobs(
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """将失败的持久化后台任务重置为 pending 并立即触发一次调度巡检。"""
    requeued = await admin_service.retry_failed_jobs(session, actor_id=actor.id)
    if requeued > 0:
        await job_queue.run_worker_tick(max_per_user=10)
    return ok(RetryJobsOut(requeued=requeued))


@overview_router.get(
    "/invites",
    response_model=DataResponse[list[InviteCodeOut]],
    summary="一次性邀请码列表（仅 owner）",
)
async def list_invites(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """查看所有已发放邀请码及其核销/过期/作废状态。"""
    items = await invite_service.list_invites(session)
    return ok([InviteCodeOut(**item) for item in items])


def _invite_out(row: Any, *, created_by_username: str | None = None) -> InviteCodeOut:
    return InviteCodeOut(
        id=row.id or 0,
        code=row.code,
        plan_tier=row.plan_tier,
        note=row.note,
        status=invite_service.compute_invite_status(row),
        expires_at=row.expires_at,
        created_by_username=created_by_username,
        used_by=row.used_by,
        used_at=row.used_at,
        revoked_at=row.revoked_at,
        created_at=row.created_at,
    )


@overview_router.post(
    "/invites",
    response_model=DataResponse[list[InviteCodeOut]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
    summary="批量生成一次性邀请码（仅 owner）",
)
async def create_invites(
    payload: InviteCreateIn,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """生成 1-20 个一次性邀请码并绑定套餐档位与有效期。"""
    rows = await invite_service.create_invites(
        session,
        actor_id=actor.id,
        count=payload.count,
        plan_tier=payload.plan_tier,
        expires_in_days=payload.expires_in_days,
        note=payload.note,
    )
    return ok([_invite_out(row, created_by_username=actor.username) for row in rows])


@overview_router.post(
    "/invites/{invite_id}/revoke",
    response_model=DataResponse[InviteCodeOut],
    dependencies=[Depends(require_csrf)],
    summary="作废未使用的一次性邀请码（仅 owner）",
)
async def revoke_invite(
    invite_id: int,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """作废指定邀请码；已被使用的不可作废。"""
    row = await invite_service.revoke_invite(session, invite_id=invite_id, actor_id=actor.id)
    return ok(_invite_out(row))


@overview_router.get(
    "/commercial-metrics",
    response_model=DataResponse[CommercialMetricsOut],
    summary="商业运营与 AI 成本驾驶舱（仅 owner）",
)
async def get_commercial_metrics(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """返回脱敏商业运营聚合指标与 AI 成本估算，不含任何客户原文隐私。"""
    return ok(CommercialMetricsOut(**(await admin_service.commercial_metrics(session))))


@overview_router.get(
    "/commercial-metrics/export",
    summary="导出脱敏商业运营汇总 CSV（仅 owner）",
)
async def export_commercial_metrics_csv(
    session: Annotated[AsyncSession, Depends(get_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> Response:
    """导出防公式注入转义后的脱敏运营汇总 CSV。"""
    csv_text = await admin_service.export_commercial_csv(session)
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="keeper-commercial-metrics.csv"'},
    )
