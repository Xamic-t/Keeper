"""自定义字段定义的路由（`docs/29` D-29 A）。

api/ 只做参数与响应映射；上限与校验在 `services/profile_fields.py`。
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import profile_fields as service

router = APIRouter(prefix="/profile-fields", tags=["profile-fields"])

FieldType = Literal["text", "number", "date", "select", "multi_select", "bool"]
Layer = Literal["meta", "behavior", "attitude"]
SubjectType = Literal["personal", "company", "end_user", "decision_team"]


class FieldOut(BaseModel):
    id: int
    key: str
    label: str
    type: str
    options: list[Any]
    layer: str
    subject_type: str | None = None
    required: bool
    is_active: bool
    created_at: datetime


class FieldCreateIn(BaseModel):
    key: str = Field(min_length=1, max_length=50)
    label: str = Field(min_length=1, max_length=100)
    type: FieldType
    options: list[Any] = Field(default_factory=list)
    layer: Layer = "meta"
    subject_type: SubjectType | None = None
    required: bool = False


class FieldUpdateIn(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=100)
    options: list[Any] | None = None
    required: bool | None = None
    is_active: bool | None = None


def _out(field: Any) -> FieldOut:
    return FieldOut(
        id=field.id or 0,
        key=field.key,
        label=field.label,
        type=field.type,
        options=field.options,
        layer=field.layer,
        subject_type=field.subject_type,
        required=field.required,
        is_active=field.is_active,
        created_at=field.created_at,
    )


@router.get("", response_model=DataResponse[list[FieldOut]], summary="自定义字段列表")
async def list_fields(
    _: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    include_inactive: bool = False,
) -> dict[str, Any]:
    rows = await service.list_fields(session, include_inactive=include_inactive)
    return ok([_out(row) for row in rows])


@router.post(
    "",
    response_model=DataResponse[FieldOut],
    status_code=status.HTTP_201_CREATED,
    summary="新增自定义字段",
    dependencies=[Depends(require_csrf)],
)
async def create_field(
    payload: FieldCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    field = await service.create_field(
        session,
        user.id,
        key=payload.key,
        label=payload.label,
        type_=payload.type,
        options=payload.options,
        layer=payload.layer,
        subject_type=payload.subject_type,
        required=payload.required,
    )
    return ok(_out(field))


@router.patch(
    "/{field_id}",
    response_model=DataResponse[FieldOut],
    summary="改字段 / 停用字段",
    dependencies=[Depends(require_csrf)],
)
async def update_field(
    field_id: int,
    payload: FieldUpdateIn,
    _: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    field = await service.update_field(
        session,
        field_id,
        label=payload.label,
        options=payload.options,
        required=payload.required,
        is_active=payload.is_active,
    )
    return ok(_out(field))
