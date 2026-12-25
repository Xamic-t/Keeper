"""实时计量与租户配额治理 API 路由（v1.2.0）。

纯技术运维计量与限流阈值接口（零商业定价/套餐推销）；
全部业务逻辑位于 `app.services.metering`，路由函数严格 <= 30 行。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf, require_owner
from app.services import metering as metering_service

router = APIRouter(tags=["metering"])


class TenantQuotaPatchIn(BaseModel):
    """Owner 热更新租户软预警与硬熔断阈值入参。"""

    daily_token_limit: int | None = Field(default=None, ge=0, description="24h Token 上限")
    monthly_token_limit: int | None = Field(default=None, ge=0, description="30d Token 上限")
    daily_vision_limit: int | None = Field(default=None, ge=0, description="24h 多模态识图上限")
    monthly_asr_seconds_limit: int | None = Field(
        default=None, ge=0, description="30d 语音转写秒数上限"
    )
    kb_max_bytes: int | None = Field(default=None, ge=0, description="私有知识库最大字节数")
    soft_warn_ratio: float | None = Field(
        default=None, ge=0.05, le=1.0, description="软预警触发占比（0.05–1.00）"
    )
    hard_stop_enabled: bool | None = Field(default=None, description="是否开启 100% 硬熔断")


@router.get(
    "/metering/me",
    response_model=DataResponse[dict[str, Any]],
    summary="当前用户滑动窗实时用量与配额占比",
)
async def get_my_metering(
    window_hours: int = Query(default=24, ge=1, le=168),
    month_days: int = Query(default=30, ge=1, le=90),
    user: Annotated[CurrentUser, Depends(get_current_user)] = None,  # type: ignore[assignment]
    session: Annotated[AsyncSession, Depends(get_session)] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """返回当前登录账号在 24h/30d 滑动窗内的用量、软预警与缓存命中率。"""
    data = await metering_service.get_window_usage(
        session,
        user_id=user.id,
        window_hours=window_hours,
        month_days=month_days,
    )
    return ok(data)


@router.get(
    "/admin/metering/overview",
    response_model=DataResponse[dict[str, Any]],
    summary="Owner 跨租户实时计量、缓存命中率与单位成本总览",
)
async def get_admin_metering_overview(
    days: int = Query(default=30, ge=1, le=90),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """逐租户 RLS 隔离汇总全站用量分布、Prompt Cache 命中率与单位算力成本。"""
    return ok(await metering_service.get_admin_metering_overview(days=days))


@router.patch(
    "/admin/metering/quotas/{target_user_id}",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="Owner 热更新指定租户软预警/硬熔断阈值",
)
async def patch_admin_tenant_quota(
    payload: TenantQuotaPatchIn,
    target_user_id: int = Path(ge=1),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """在目标租户 RLS 上下文内即时生效新配额阈值，无需重启服务。"""
    updated = await metering_service.update_tenant_quota(
        target_user_id,
        daily_token_limit=payload.daily_token_limit,
        monthly_token_limit=payload.monthly_token_limit,
        daily_vision_limit=payload.daily_vision_limit,
        monthly_asr_seconds_limit=payload.monthly_asr_seconds_limit,
        kb_max_bytes=payload.kb_max_bytes,
        soft_warn_ratio=payload.soft_warn_ratio,
        hard_stop_enabled=payload.hard_stop_enabled,
    )
    return ok(updated)
