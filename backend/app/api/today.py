"""今日页路由：一次请求拿全。

对应文档：specs/11-today.md
"""

from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session
from app.services import today as today_service
from app.services.today import TodayView

router = APIRouter(prefix="/today", tags=["today"])


class TaskItemOut(BaseModel):
    type: str
    title: str
    subtitle: str = ""
    person_id: int | None = None
    source_id: int | None = None
    due: date | None = None
    priority: int = 5
    # 提醒没推出去（没配通道 / 通道失败）时 true，界面标「未发送」并给原因
    unsent: bool = False
    unsent_reason: str | None = None
    detail: str | None = None
    remind_policy: str | None = None
    remind_offsets: list[int] | None = None
    rrule: str | None = None
    lunar: bool = False
    recur_end_on: date | None = None
    parent_todo_id: int | None = None
    due_time: str | None = None


class PendingPreviewOut(BaseModel):
    fact_id: int
    nickname: str
    content: str


class RecentOut(BaseModel):
    kind: str
    person_id: int
    nickname: str
    content: str
    at: datetime


class OnboardingOut(BaseModel):
    show: bool = False
    confirmed_persons: int = 0
    confirmed_facts: int = 0
    has_channel: bool = False


class TodayOut(BaseModel):
    date: date
    tasks: list[TaskItemOut]
    tasks_more: int
    pending_count: int
    pending_preview: PendingPreviewOut | None = None
    recent: list[RecentOut]
    onboarding: OnboardingOut = OnboardingOut()
    degraded: bool = False


def _today_out(view: TodayView) -> TodayOut:
    """把 service 的视图映射成 HTTP 响应模型。"""
    preview = view.pending_preview
    return TodayOut(
        date=view.date,
        tasks=[
            TaskItemOut(
                type=item.type,
                title=item.title,
                subtitle=item.subtitle,
                person_id=item.person_id,
                source_id=item.source_id,
                due=item.due,
                priority=item.priority,
                unsent=item.unsent,
                unsent_reason=item.unsent_reason,
                detail=item.detail,
                remind_policy=item.remind_policy,
                remind_offsets=item.remind_offsets,
                rrule=item.rrule,
                lunar=item.lunar,
                recur_end_on=item.recur_end_on,
                parent_todo_id=item.parent_todo_id,
                due_time=item.due_time,
            )
            for item in view.tasks
        ],
        tasks_more=view.tasks_more,
        pending_count=view.pending_count,
        pending_preview=PendingPreviewOut(**preview) if preview else None,
        recent=[RecentOut(**item) for item in view.recent],
        onboarding=OnboardingOut(
            show=view.onboarding.show,
            confirmed_persons=view.onboarding.confirmed_persons,
            confirmed_facts=view.onboarding.confirmed_facts,
            has_channel=view.onboarding.has_channel,
        ),
        degraded=view.degraded,
    )


@router.get("", response_model=DataResponse[TodayOut], summary="今日页")
async def get_today(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """一次请求返回今日页全部数据：任务、待确认数量、最近动态。"""
    return ok(_today_out(await today_service.get_today(session, user.id)))
