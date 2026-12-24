"""需求感知路由（v1.1.0）：今日分档 / 确认卡响应 / 静默观察 / 全量重评。

对应文档：docs/产品设计/需求感知方案.md §8 / §12、specs/09-reminder.md
注意：路由函数严控 ≤ 30 行，严禁直接调 session.*；挂载由 router.py 集成步统一完成。
"""

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import perception as perception_service

router = APIRouter(prefix="/perception", tags=["perception"])


class PerceptionRespondIn(BaseModel):
    """主动确认卡或需求感知卡片反馈。"""

    answer: Literal["busy", "not_busy", "yes", "no", "done", "to_todo", "ignore"]
    day: date | None = None


@router.get("/today", response_model=DataResponse[dict[str, Any]], summary="今日需求感知分档")
async def get_today_perception(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    day: Annotated[date | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    """返回今日全量需求感知（T1 > T2 > T3）、静默观察人数与外推打包计划。"""
    data = await perception_service.list_today_perception(
        session, user_id=user.id, today=day, limit=limit
    )
    return ok(data)


@router.post(
    "/{person_id}/respond",
    response_model=DataResponse[dict[str, Any]],
    summary="响应需求感知卡片",
    dependencies=[Depends(require_csrf)],
)
async def respond_perception(
    person_id: int,
    payload: PerceptionRespondIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """处理「是（在忙）/ 不是（出 T3 关心）/ 已处理 / 转待办 / 忽略」。"""
    data = await perception_service.respond(
        session,
        user_id=user.id,
        person_id=person_id,
        answer=payload.answer,
        today=payload.day,
    )
    return ok(data)


@router.get(
    "/silent-watch",
    response_model=DataResponse[list[dict[str, Any]]],
    summary="静默观察队列",
)
async def get_silent_watch(
    session: Annotated[AsyncSession, Depends(get_session)],
    day: Annotated[date | None, Query()] = None,
) -> dict[str, Any]:
    """查看当前处于静默观察中的联系人及预期重评日。"""
    items = await perception_service.list_silent_watch(session, today=day)
    return ok(items)


@router.post(
    "/recompute",
    response_model=DataResponse[dict[str, int]],
    summary="重评需求感知状态",
    dependencies=[Depends(require_csrf)],
)
async def recompute_perception(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    day: Annotated[date | None, Query()] = None,
) -> dict[str, Any]:
    """手动触发全量核心圈重评（含静默观察到期自动重评与 60 天沉底归档）。"""
    stats = await perception_service.recompute_all(session, user_id=user.id, today=day)
    return ok(stats)
