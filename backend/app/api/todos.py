"""待办路由：列表 / 新增 / 改 / 删。

对应文档：specs/10-todos.md 5.6
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import todo as todo_service

router = APIRouter(prefix="/todos", tags=["todos"])


class TodoOut(BaseModel):
    id: int
    person_id: int | None = None
    title: str
    detail: str | None = None
    source: str
    source_id: int | None = None
    ai_reason: str | None = None
    due_date: date | None = None
    status: str
    done_at: datetime | None = None
    created_at: datetime
    # v3.8（docs/50 E2/E3）
    remind_policy: str = "once"
    remind_offsets: list[int] = Field(default_factory=lambda: [0])
    # v1.1.2（迁移 0035）
    rrule: str | None = None
    lunar: bool = False
    recur_end_on: date | None = None
    parent_todo_id: int | None = None
    due_time: str | None = None
    next_todo: TodoOut | None = None


TodoOut.model_rebuild()


class TodoCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    detail: str | None = Field(default=None, max_length=2000)
    due_date: date | None = None
    due_time: str | None = Field(default=None, max_length=5)
    person_id: int | None = None
    source: Literal["template", "ai", "reminder", "manual"] = "manual"
    ai_reason: str | None = Field(default=None, max_length=2000)
    remind_policy: Literal["none", "once", "daily", "weekly", "custom"] | None = None
    remind_offsets: list[int] | None = Field(default=None, max_length=5)
    rrule: str | None = Field(default=None, max_length=255)
    lunar: bool = False
    recur_end_on: date | None = None


class TodoUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    detail: str | None = Field(default=None, max_length=2000)
    due_date: date | None = None
    due_time: str | None = Field(default=None, max_length=5)
    person_id: int | None = None
    status: Literal["open", "done", "dropped"] | None = None
    ai_reason: str | None = Field(default=None, max_length=2000)
    remind_policy: Literal["none", "once", "daily", "weekly", "custom"] | None = None
    remind_offsets: list[int] | None = Field(default=None, max_length=5)
    rrule: str | None = Field(default=None, max_length=255)
    lunar: bool | None = None
    recur_end_on: date | None = None
    scope: Literal["single", "all"] = "single"


class TodoReminderOut(BaseModel):
    """一条提醒计划（v3.8）。`status` 只有 pending/sent/skipped。"""

    id: int
    remind_on: date
    offset_days: int
    status: str
    sent_at: datetime | None = None


def _reminder_out(item: Any) -> TodoReminderOut:
    return TodoReminderOut(
        id=item.id or 0,
        remind_on=item.remind_on,
        offset_days=item.offset_days,
        status=item.status,
        sent_at=item.sent_at,
    )


def _out(item: Any, *, next_todo: Any | None = None) -> TodoOut:
    return TodoOut(
        id=item.id or 0,
        person_id=item.person_id,
        title=item.title,
        detail=item.detail,
        source=item.source,
        source_id=item.source_id,
        ai_reason=item.ai_reason,
        due_date=item.due_date,
        due_time=getattr(item, "due_time", None),
        status=item.status,
        done_at=item.done_at,
        created_at=item.created_at,
        remind_policy=item.remind_policy,
        remind_offsets=list(item.remind_offsets or []),
        rrule=getattr(item, "rrule", None),
        lunar=bool(getattr(item, "lunar", False)),
        recur_end_on=getattr(item, "recur_end_on", None),
        parent_todo_id=getattr(item, "parent_todo_id", None),
        next_todo=_out(next_todo) if next_todo is not None else None,
    )


@router.get("", response_model=DataResponse[list[TodoOut]], summary="待办列表")
async def list_todos(
    session: Annotated[AsyncSession, Depends(get_session)],
    status_filter: Annotated[
        str | None, Query(alias="status", description="open / done / dropped / all")
    ] = "open",
    due_before: date | None = None,
    person_id: int | None = None,
) -> dict[str, Any]:
    """默认只返回未完成的，按截止日排序（空的排最后）。"""
    items = await todo_service.list_todos(
        session, status=status_filter, due_before=due_before, person_id=person_id
    )
    return ok([_out(item) for item in items])


@router.post(
    "",
    response_model=DataResponse[TodoOut],
    status_code=status.HTTP_201_CREATED,
    summary="新增待办",
    dependencies=[Depends(require_csrf)],
)
async def create_todo(
    payload: TodoCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """手动新增一条待办。"""
    item = await todo_service.create_todo(session, user.id, **payload.model_dump())
    return ok(_out(item))


@router.patch(
    "/{todo_id}",
    response_model=DataResponse[TodoOut],
    summary="改待办 / 勾选完成",
    dependencies=[Depends(require_csrf)],
)
async def update_todo(
    todo_id: int,
    payload: TodoUpdateIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """改待办或勾选完成；支持 scope='single'|'all'，完成重复待办返回 next_todo。"""
    if payload.title is None and "title" in payload.model_fields_set:
        raise AppError(ErrorCode.VALIDATION_ERROR, "标题不能为空", status_code=400)
    if payload.status is None and "status" in payload.model_fields_set:
        raise AppError(ErrorCode.VALIDATION_ERROR, "状态不能为空", status_code=400)

    changes = payload.model_dump(exclude_unset=True, exclude={"scope"})
    item, next_item = await todo_service.update_todo_with_next(
        session, todo_id, changes, scope=payload.scope
    )
    return ok(_out(item, next_todo=next_item))


@router.get(
    "/{todo_id}/reminders",
    response_model=DataResponse[list[TodoReminderOut]],
    summary="这条待办的提醒计划",
)
async def list_todo_reminders(
    todo_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """按日期升序。改策略 / 改截止日之后重算的结果也在这里看。"""
    items = await todo_service.list_reminders(session, todo_id)
    return ok([_reminder_out(item) for item in items])


@router.delete(
    "/{todo_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删待办",
    dependencies=[Depends(require_csrf)],
)
async def delete_todo(
    todo_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """删一条待办。"""
    await todo_service.delete_todo(session, todo_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
