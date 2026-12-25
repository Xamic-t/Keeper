"""联系人批量操作与无损去重合并路由（v1.1.8）。

路由层只做参数校验、调 service、包响应，单函数严格 ≤30 行。
挂载注意：在 router.py 中须挂在 `persons.router` 之前，避免 `/persons/duplicates`
撞上 `/persons/{person_id}`。
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import get_session, require_csrf
from app.services import person_batch as batch_service

router = APIRouter(prefix="/persons", tags=["persons"])

Circle = Literal["core", "pool"]


class BatchPersonUpdateIn(BaseModel):
    """批量修改联系人标签或圈层。"""

    person_ids: list[int] = Field(min_length=1, max_length=200)
    add_persona_tags: list[str] | None = Field(default=None, max_length=12)
    remove_persona_tags: list[str] | None = Field(default=None, max_length=12)
    circle: Circle | None = None


class BatchPersonUpdateOut(BaseModel):
    updated_count: int
    updated_ids: list[int]
    skipped_ids: list[int]
    circle: str | None = None
    added_tags: list[str]
    removed_tags: list[str]


class DuplicatePersonBrief(BaseModel):
    id: int
    nickname: str
    aliases: list[str]
    circle: str
    stage: str
    persona_tags: list[str]
    record_count: int


class DuplicateCandidateOut(BaseModel):
    primary: DuplicatePersonBrief
    duplicate: DuplicatePersonBrief
    reasons: list[str]
    score: float


class PersonMergeIn(BaseModel):
    """无损合并重复联系人请求体。"""

    primary_id: int = Field(ge=1)
    duplicate_id: int = Field(ge=1)


class PersonMergeOut(BaseModel):
    primary_id: int
    merged_from_id: int
    nickname: str
    aliases: list[str]
    persona_tags: list[str]
    dropped_persona_tags: list[str] = Field(default_factory=list)
    note_truncated: bool = False
    circle: str
    moved: dict[str, int]


@router.post(
    "/batch",
    response_model=DataResponse[BatchPersonUpdateOut],
    dependencies=[Depends(require_csrf)],
    summary="批量修改联系人标签或圈层",
)
async def batch_update_persons(
    payload: BatchPersonUpdateIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """批量增删身份小标签或切换圈层（严格遵循 RLS，越权 ID 自动忽略）。"""
    result = await batch_service.batch_update_persons(
        session,
        payload.person_ids,
        add_persona_tags=payload.add_persona_tags,
        remove_persona_tags=payload.remove_persona_tags,
        circle=payload.circle,
    )
    return ok(BatchPersonUpdateOut(**result))


@router.get(
    "/duplicates",
    response_model=DataResponse[list[DuplicateCandidateOut]],
    summary="发现疑似重复联系人",
)
async def list_duplicate_persons(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """扫描当前账号下疑似重复的已确认联系人对。"""
    rows = await batch_service.find_duplicate_persons(session)
    return ok([DuplicateCandidateOut(**item) for item in rows])


@router.post(
    "/merge",
    response_model=DataResponse[PersonMergeOut],
    dependencies=[Depends(require_csrf)],
    summary="无损合并重复联系人",
)
async def merge_persons(
    payload: PersonMergeIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """单事务无损合并两名已确认联系人，迁移全部关联记录并删除重复壳。"""
    result = await batch_service.merge_persons(
        session, payload.primary_id, payload.duplicate_id
    )
    return ok(PersonMergeOut(**result))
