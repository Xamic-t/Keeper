"""待办模板路由（v3.8，`docs/50` B2）。

对应文档：`docs/07` 「待办模板」、「docs/06」 §5.12.1

DELETE 是**停用**不是真删：真删会让「用户清空模板 → 下次打开今日页又被种回默认 3 条」。
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.todo_template import TodoTemplate
from app.services import todo_template as template_service

router = APIRouter(prefix="/todo-templates", tags=["todo-templates"])


class TemplateOut(BaseModel):
    id: int
    title: str
    detail: str | None = None
    position: int
    is_active: bool
    rrule: str = "FREQ=DAILY"
    person_id: int | None = None
    created_at: datetime


class TemplateCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    detail: str | None = Field(default=None, max_length=2000)
    position: int | None = Field(default=None, ge=0, le=20)
    rrule: str = Field(default="FREQ=DAILY", max_length=255)
    person_id: int | None = None


class TemplateUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    detail: str | None = Field(default=None, max_length=2000)
    position: int | None = Field(default=None, ge=0, le=20)
    is_active: bool | None = None
    rrule: str | None = Field(default=None, max_length=255)
    person_id: int | None = None


def _out(item: TodoTemplate) -> TemplateOut:
    return TemplateOut(
        id=item.id or 0,
        title=item.title,
        detail=item.detail,
        position=item.position,
        is_active=item.is_active,
        rrule=item.rrule,
        person_id=item.person_id,
        created_at=item.created_at,
    )


@router.get("", response_model=DataResponse[list[TemplateOut]], summary="模板列表")
async def list_templates(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """含停用的（带 `is_active`）。一条都没有时自动播种默认 3 条。"""
    items = await template_service.list_templates(session, user.id)
    return ok([_out(item) for item in items])


@router.post(
    "",
    response_model=DataResponse[TemplateOut],
    status_code=status.HTTP_201_CREATED,
    summary="新增模板",
    dependencies=[Depends(require_csrf)],
)
async def create_template(
    payload: TemplateCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    item = await template_service.create_template(
        session,
        user.id,
        title=payload.title,
        detail=payload.detail,
        position=payload.position,
        rrule=payload.rrule,
        person_id=payload.person_id,
    )
    return ok(_out(item))


@router.patch(
    "/{template_id}",
    response_model=DataResponse[TemplateOut],
    summary="改模板 / 启停",
    dependencies=[Depends(require_csrf)],
)
async def update_template(
    template_id: int,
    payload: TemplateUpdateIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    item = await template_service.update_template(
        session, template_id, payload.model_dump(exclude_unset=True)
    )
    return ok(_out(item))


@router.delete(
    "/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="停用模板（不是真删）",
    dependencies=[Depends(require_csrf)],
)
async def deactivate_template(
    template_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await template_service.deactivate_template(session, template_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
