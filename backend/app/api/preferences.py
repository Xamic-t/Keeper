"""偏好软建议路由（Phase B，docs/07 §5.1 / specs/12-rag.md）。

路由只接参数、调 service、包响应，不碰 session，每个函数不超过 30 行。
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.preference import InferredPreference
from app.services import preference_inference as pref_service

router = APIRouter(tags=["preferences"])


class InferredPreferenceOut(BaseModel):
    id: int
    person_id: int
    kind: str = "gift"
    product_id: int | None = None
    label: str
    price_label: str | None = None
    is_seasonal: bool = False
    reason: str
    cluster_summary: str | None = None
    evidence_fact_ids: list[int]
    catalog_code: str | None = None
    confidence: float
    status: str
    dismissed_at: datetime | None = None
    created_at: datetime


def _pref_out(row: InferredPreference) -> InferredPreferenceOut:
    return InferredPreferenceOut(
        id=row.id or 0,
        person_id=row.person_id,
        kind=row.kind,
        product_id=row.product_id,
        label=row.label,
        price_label=row.price_label,
        is_seasonal=row.is_seasonal,
        reason=row.reason,
        cluster_summary=row.cluster_summary,
        evidence_fact_ids=[int(x) for x in (row.evidence_fact_ids or [])],
        catalog_code=row.catalog_code,
        confidence=row.confidence,
        status=row.status,
        dismissed_at=row.dismissed_at,
        created_at=row.created_at,
    )


@router.get(
    "/persons/{person_id}/inferred-preferences",
    response_model=DataResponse[list[InferredPreferenceOut]],
    summary="某人的活跃偏好软建议",
)
async def list_inferred_preferences(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    _user: Annotated[CurrentUser, Depends(get_current_user)],
) -> dict[str, Any]:
    """只返回 `status='active'` 的软建议；越权或不存在返回 404。"""
    rows = await pref_service.list_active_preferences(session, person_id)
    return ok([_pref_out(row) for row in rows])


@router.post(
    "/persons/{person_id}/inferred-preferences/refresh",
    response_model=DataResponse[list[InferredPreferenceOut]],
    summary="手动触发偏好软建议重算",
    dependencies=[Depends(require_csrf)],
)
async def refresh_inferred_preferences(
    person_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    temporary: Annotated[bool, Query(description="泛客池单次按需临时匹配")] = False,
) -> dict[str, Any]:
    """按分簇质心重算某人的产品/偏好软建议（5 分钟冷却；temporary 供泛客池按需单次匹配）。"""
    rows = await pref_service.refresh_inferred_preferences(
        session, user.id, person_id, temporary=temporary
    )
    return ok([_pref_out(row) for row in rows])


@router.post(
    "/inferred-preferences/{pref_id}/dismiss",
    response_model=DataResponse[InferredPreferenceOut],
    summary="忽略一条偏好软建议",
    dependencies=[Depends(require_csrf)],
)
async def dismiss_inferred_preference(
    pref_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    _user: Annotated[CurrentUser, Depends(get_current_user)],
) -> dict[str, Any]:
    """忽略软建议并记录时间戳，后续推荐会对同义词做语义拦截。"""
    row = await pref_service.dismiss_preference(session, pref_id)
    return ok(_pref_out(row))
